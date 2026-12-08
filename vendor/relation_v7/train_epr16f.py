#!/usr/bin/env python3
"""EPR16-F: compound synthetic data, old-vs-new pair weighting, matched original checkpoint comparator. Development evaluation only, no final holdout."""
import argparse, hashlib, json, math, os, random, re, time, gc
from pathlib import Path
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from sklearn.feature_extraction import DictVectorizer
from sklearn.preprocessing import StandardScaler
from safetensors.torch import save_file,load_file
import benchmark_epr14_frozen_relations as ev
G=ev.g; B=ev.b
BASE='PII-detect/pii-v7-onepass';REV=ev.e.DEFAULT_REV
OLD_TRAIN=('synth2_train','name_aug','epr13_train'); TRAIN=OLD_TRAIN+('f16_train',); VAL=('synth2_validation','epr9_validation','epr13_validation','f16_validation'); TEST=('synth3_original','epr9_challenge','epr13_challenge','f16_probe'); STRESS=tuple(k+'_stress' for k in TEST[:3])

def emit(tag,**kw): B.emit('EPR16B_'+tag,**kw)
class LoRALinear(nn.Module):
    def __init__(self,base,r=8):
        super().__init__();self.base=base;self.base.requires_grad_(False);self.a=nn.Linear(base.in_features,r,bias=False);self.b=nn.Linear(r,base.out_features,bias=False);self.scale=2.;self.drop=nn.Dropout(.05);nn.init.kaiming_uniform_(self.a.weight,a=math.sqrt(5));nn.init.zeros_(self.b.weight)
    def forward(self,x):return self.base(x)+self.b(self.a(self.drop(x)))*self.scale

def inject(model,mode,rank):
    if mode=='L0':return []
    assert mode in ('L1','L2','L3') and rank>0
    n=model.config.num_hidden_layers
    selected=set(range(n-6,n)) if mode=='L1' else set(range(n))
    modules={'attn':{'Wqkv','Wo'}}
    if mode=='L3':modules['mlp']={'Wi','Wo'}
    expected={(i,kind,leaf) for i in selected for kind,leaves in modules.items() for leaf in leaves}
    targets={}
    for name,m in list(model.named_modules()):
        match=re.search(r'(?:^|\.)layers\.(\d+)\.(attn|mlp)\.(Wqkv|Wi|Wo)$',name)
        if not match:continue
        key=(int(match.group(1)),match.group(2),match.group(3))
        if key not in expected:continue
        assert isinstance(m,nn.Linear) and key not in targets, f'Invalid LoRA target: {name}'
        targets[key]=(name,m)
    assert set(targets)==expected, f'Missing LoRA modules: {sorted(expected-set(targets))}'
    for name,m in targets.values():
        parent,leaf=name.rsplit('.',1);setattr(model.get_submodule(parent),leaf,LoRALinear(m,rank))
    return [name for name,_ in targets.values()]

class Head(nn.Module):
    def __init__(self,dim):super().__init__();self.net=nn.Sequential(nn.Linear(dim,64),nn.ReLU(),nn.Linear(64,1))
    def forward(self,x):return self.net(x).squeeze(-1)

def prepare(data,tok,maxlen):
    vec=DictVectorizer(sparse=False);scaler=StandardScaler();scaler.fit(vec.fit_transform([p['f'] for k in OLD_TRAIN for d in data[k] for q in d['rows'] for p in q['pairs']]))
    sets={};rows={};groups={};total=0
    for k,docs in data.items():
        out=[];rr={};gg={}
        for doc in docs:
            for q in doc['rows']:rr[q['index']]=q;gg[q['index']]=q['groups']
        assert sorted(rr)==list(range(len(rr))), 'row index parity';rows[k]=[rr[i] for i in range(len(rr))];groups[k]=[gg[i] for i in range(len(rr))]
        for start in range(0,len(docs),256):
            chunk=docs[start:start+256];enc=tok([d['text'] for d in chunk],truncation=True,max_length=maxlen,return_offsets_mapping=True,return_token_type_ids=False)
            for d,ids,offs in zip(chunk,enc['input_ids'],enc['offset_mapping']):
                off=np.asarray(offs);valid=off[:,1]>off[:,0];assert valid.any() and off[valid,1].max()>=len(d['text'].rstrip()),'truncated document: increase max-length'
                def span(ab):
                    ix=np.flatnonzero(valid&(off[:,0]<ab[1])&(off[:,1]>ab[0]));assert len(ix) and off[ix,0].min()<=ab[0] and off[ix,1].max()>=ab[1] and len(ix)==ix[-1]-ix[0]+1,'span coverage';return [int(ix[0]),int(ix[-1]+1)]
                pp=[];vv=[];ys=[];ix=[];fs=[]
                for q in d['rows']:
                    assert len(q['pairs'])==len(q['gold'])
                    for j,(p,y) in enumerate(zip(q['pairs'],q['gold'])):pp.append(span(p['p']));vv.append(span(p['v']));ys.append(float(y));ix.append((q['index'],j));fs.append(p['f'])
                out.append(dict(ids=ids,valid=valid.tolist(),p=pp,v=vv,y=ys,ix=ix,structure=(scaler.transform(vec.transform(fs))*.2).astype(np.float32)))
        sets[k]=out;total+=len(out);emit('TOKENIZED',scope=k,docs=len(out),attrs=len(rr))
    return sets,rows,groups,dict(feature_names=vec.get_feature_names_out().tolist(),mean=scaler.mean_.tolist(),scale=scaler.scale_.tolist(),multiplier=.2)

def batches(ds,batch,budget,seed=None):
    order=list(range(len(ds)));rng=random.Random(seed)
    if seed is not None:rng.shuffle(order)
    chunks=[]
    for j in range(0,len(order),batch*16):
        block=sorted(order[j:j+batch*16],key=lambda i:len(ds[i]['ids']));cur=[];mx=0
        for i in block:
            ln=((len(ds[i]['ids'])+7)//8)*8
            if cur and (len(cur)>=batch or max(mx,ln)*(len(cur)+1)>budget):chunks.append(cur);cur=[];mx=0
            cur.append(i);mx=max(mx,ln)
        if cur:chunks.append(cur)
    if seed is not None:rng.shuffle(chunks)
    return chunks

def collate(ds,ix,pad,device):
    dd=[ds[i] for i in ix];n=((max(len(d['ids']) for d in dd)+7)//8)*8
    ids=[];mask=[];valid=[];p=[];v=[];di=[];y=[];s=[];refs=[]
    for j,d in enumerate(dd):
        m=len(d['ids']);ids.append(d['ids']+[pad]*(n-m));mask.append([1]*m+[0]*(n-m));valid.append(d['valid']+[False]*(n-m));p.extend(d['p']);v.extend(d['v']);di.extend([j]*len(d['p']));y.extend(d['y']);s.append(d['structure']);refs.extend(d['ix'])
    def t(x,dtype):return torch.as_tensor(x,dtype=dtype,device=device)
    return (t(ids,torch.long),t(mask,torch.long),t(valid,torch.bool),t(p,torch.long),t(v,torch.long),t(di,torch.long),t(np.concatenate(s),torch.float32),t(y,torch.float32),refs)

def features(h,batch):
    _,_,valid,p,v,di,s,_,_=batch;h=h.float();pref=F.pad(h.cumsum(1),(0,0,1,0))
    def pool(span):return F.normalize((pref[di,span[:,1]]-pref[di,span[:,0]])/(span[:,1]-span[:,0]).unsqueeze(1),dim=-1,eps=1e-8)
    a,z=pool(p),pool(v);doc=F.normalize((h*valid[:,:,None]).sum(1)/valid.sum(1,keepdim=True).clamp_min(1),dim=-1,eps=1e-8)[di]
    return torch.cat([a,z,(a-z).abs(),a*z,doc,s],-1)

VARIANTS = {
    'B0': (None, 0.0),
    'B1': (0.50, 0.0),
    'B2': (0.65, 0.0),
    'B3': (0.50, 0.5),
}

def domain_weights(train, mass):
    counts=[sum(len(d['y']) for d in train if d['domain']==i) for i in (0,1)]
    assert min(counts)>0
    w=[1.,1.] if mass is None else [mass*sum(counts)/counts[0],(1-mass)*sum(counts)/counts[1]]
    return w,counts

def batch_plan(train, ix, weights, device, ranking):
    # Group candidates by local document + attribute. Row indices alone
    # are NOT globally unique across source datasets.
    pw=[]; groups=[]; domains=[]; off=0
    for i in ix:
        d=train[i]; n=len(d['y']); pw.extend([weights[d['domain']]]*n)
        if ranking:
            local={}
            for j,(r,_) in enumerate(d['ix']):
                local.setdefault(r,[]).append(off+j)
            for js in local.values():
                if any(d['y'][j-off]>0 for j in js):
                    groups.append(js);domains.append(d['domain'])
        off+=n
    wt=torch.as_tensor(pw,dtype=torch.float32,device=device)
    if not groups:return wt,None
    n=max(map(len,groups))
    ixarr=np.full((len(groups),n),-1,dtype=np.int64)
    for i,js in enumerate(groups):ixarr[i,:len(js)]=js
    return wt,(torch.as_tensor(ixarr,device=device),torch.as_tensor([weights[i] for i in domains],device=device))

def relation_loss(logits,y,plan,lam):
    w,r=plan
    bce=(F.binary_cross_entropy_with_logits(logits.float(),y,reduction='none')*w).mean()
    if not lam or r is None:return bce
    ids,rw=r;valid=ids>=0;safe=ids.clamp_min(0)
    z=logits.float()[safe];positive=valid & (y[safe]>0)
    all_lse=torch.logsumexp(z.masked_fill(~valid,-torch.inf),dim=1)
    pos_lse=torch.logsumexp(z.masked_fill(~positive,-torch.inf),dim=1)
    # Positives may contain multiple gold aliases. No ranking loss for NONE.
    return bce+lam*((all_lse-pos_lse)*rw).mean()

def score(model,head,ds,rr,batch,budget,pad,device,cache=None):
    head.eval();model.eval();out=[[None]*len(q['gold']) for q in rr];st=time.perf_counter()
    with torch.no_grad():
        for ix in batches(ds,batch,budget):
            if cache is None:
                bb=collate(ds,ix,pad,device)
                with torch.autocast('cuda',dtype=torch.bfloat16,enabled=device=='cuda'):
                    x=features(model(input_ids=bb[0],attention_mask=bb[1]).last_hidden_state,bb)
                with torch.autocast('cuda',enabled=False):logit=head(x.float())
                refs=bb[-1]
            else:
                refs=[r for i in ix for r in ds[i]['ix']];x=torch.cat([cache[i] for i in ix]).to(device)
                with torch.autocast('cuda',enabled=False):logit=head(x.float())
            for (r,j),p in zip(refs,logit.float().sigmoid().cpu().tolist()):out[r][j]=p
    assert all(all(x is not None and math.isfinite(x) for x in r) for r in out),'incomplete scores';return out,time.perf_counter()-st

def cache_features(model,ds,batch,budget,pad,device):
    out={};model.eval()
    with torch.no_grad():
        for ix in batches(ds,batch,budget):
            bb=collate(ds,ix,pad,device)
            with torch.autocast('cuda',dtype=torch.bfloat16,enabled=device=='cuda'):x=features(model(input_ids=bb[0],attention_mask=bb[1]).last_hidden_state,bb)
            chunks=x.cpu().split([len(ds[i]['y']) for i in ix]);out.update(zip(ix,chunks))
    return out

def state(model,head):return {**{'head.'+k:v.detach().cpu().contiguous().clone() for k,v in head.state_dict().items()},**{'encoder.'+k:v.detach().cpu().contiguous().clone() for k,v in model.named_parameters() if v.requires_grad}}
def restore(model,head,sd):
    head.load_state_dict({k[5:]:v for k,v in sd.items() if k.startswith('head.')});mp=dict(model.named_parameters());expected={'encoder.'+k for k,v in mp.items() if v.requires_grad};assert expected=={k for k in sd if k.startswith('encoder.')}
    with torch.no_grad():
        for k in expected:mp[k[8:]].copy_(sd[k])

def validate(rows,groups,scores):
    rr=[q for k in VAL for q in rows[k]];ss=[s for k in VAL for s in scores[k]];gg=[a for k in VAL for a in groups[k]]
    pol=ev.select_policies(rr,ss,gg);th,ma=pol[0][1][:2];met={k:G.measure(rows[k],G.pick(scores[k],groups[k],th,ma,False)) for k in VAL};macro=float(np.mean([v['f1_visible'] for v in met.values()]));return macro,pol,met

def report_eval(rows,gs,scores,stress,tag,locked=None):
    for group in ('unique_alias','singleton'):
        pol=ev.select_policies([q for k in VAL for q in rows[k]],[s for k in VAL for s in scores[k]],[a for k in VAL for a in gs[group][k]])
        if locked is not None:
            pol += [('original_'+p,opt) for p,opt in locked[group] if p in ('best_f1','p99','p99_zero_negative')]
        B.emit('EPR16F_SELECTED',model=tag,group=group,policies=pol)
        for k in VAL+TEST:
            for inp,ss in [('raw',scores[k])]+([('surface_stress',stress[k])] if k in stress else []):
                rr=rows[k];gg=gs[group][k];B.emit('EPR16F_TOP1',model=tag,scope=k,input=inp,group=group,**G.diagnostics(rr,ss,gg,False))
                for p,opt in pol:
                    if opt is None:continue
                    th,ma=opt[:2];pred=G.pick(ss,gg,th,ma,False);met=G.measure(rr,pred)
                    B.emit('EPR16F_RESULT',model=tag,scope=k,input=inp,group=group,policy=p,threshold=th,margin=ma,metrics=met,coverage=(met['tp']+met['fp'])/len(rr),contrast=ev.d13.contrast_metrics(rr,pred))

def baseline(args,opts,ds,rows,groups,scaler,batch,budget,pad,device):
    from transformers import AutoModel
    cfg=json.loads((args.baseline/'config.json').read_text());done=json.loads((args.baseline/'complete.json').read_text())
    assert cfg['data_sha256']=='f6be36e9c0be7f3a23d9403f65c132fb17e04462bc9f0b4c6b6c7b4e43aff063' and cfg['revision']==REV and cfg['rank']==args.rank and cfg['seed']==9123 and cfg['mode']==('L3' if args.target=='attention_ffn' else 'L2')
    saved=cfg['feature_schema'];assert saved['feature_names']==scaler['feature_names'] and saved['multiplier']==scaler['multiplier'] and np.allclose(saved['mean'],scaler['mean'],rtol=0,atol=1e-10) and np.allclose(saved['scale'],scaler['scale'],rtol=0,atol=1e-10),'old feature scaler mismatch'
    model,info=AutoModel.from_pretrained(BASE,output_loading_info=True,attn_implementation='sdpa',**opts);assert not info.get('missing_keys') and not info.get('mismatched_keys');model.requires_grad_(False);targets=inject(model,cfg['mode'],args.rank);assert targets==done['adapter_targets'];model.to(device).eval();head=Head(5*model.config.hidden_size+len(scaler['feature_names'])).to(device);restore(model,head,load_file(str(args.baseline/'best.safetensors')))
    scores={};stress={}
    for k in VAL+TEST+STRESS:
        ss,secs=score(model,head,ds[k],rows[k],batch,budget,pad,device)
        if k.endswith('_stress'):stress[k[:-7]]=ss
        else:scores[k]=ss
    gs={'singleton':{k:[[[j] for j in range(len(q['gold']))] for q in rows[k]] for k in scores},'unique_alias':{k:groups[k] for k in scores}}
    report_eval(rows,gs,scores,stress,'original',json.loads((args.baseline/'policies.json').read_text()))
    del model,head;gc.collect();torch.cuda.empty_cache()

def run(args):
    from transformers import AutoTokenizer,AutoModel
    assert args.out.name!='epr15_pilot_v1', 'use separate EPR16B output directory'
    raw=args.data.read_bytes();digest=hashlib.sha256(raw).hexdigest();data=json.loads(raw);assert data['schema']==1 and data['base_revision']==REV and data['source_revision']==B.REV
    assert data['augmentation']=='EPR16F_v1' and data['parent_sha256']=='f6be36e9c0be7f3a23d9403f65c132fb17e04462bc9f0b4c6b6c7b4e43aff063'
    parent=args.original.read_bytes();assert hashlib.sha256(parent).hexdigest()==data['parent_sha256'];original=json.loads(parent);assert all(data['sets'][k]==v for k,v in original['sets'].items()), 'original data modified';del original,parent
    assert {k:sum(len(d['rows']) for d in data['sets'][k]) for k in ('f16_train','f16_validation','f16_probe')}=={'f16_train':3500,'f16_validation':420,'f16_probe':560}
    assert torch.cuda.is_available() and torch.cuda.is_bf16_supported(),'BF16 CUDA GPU required';device='cuda';torch.set_float32_matmul_precision('highest');torch.backends.cuda.matmul.allow_tf32=False;torch.set_num_threads(4)
    gpu=torch.cuda.get_device_properties(0);gb=gpu.total_memory/2**30;batch=args.batch or (96 if gb>=100 else 64 if gb>=70 else 32 if gb>=35 else 16);budget=args.token_budget or batch*256
    opts=dict(revision=REV,trust_remote_code=False,token=os.environ.get('HF_TOKEN') or None)
    emit('RUNTIME',gpu=gpu.name,vram_gib=gb,torch=torch.__version__,batch=batch,token_budget=budget,seed=args.seed,data_sha256=digest,base_revision=REV)
    tok=AutoTokenizer.from_pretrained(BASE,use_fast=True,**opts);assert tok.is_fast and tok.pad_token_id is not None
    ds,rows,groups,scaler=prepare({k:data['sets'][k] for k in TRAIN+VAL+TEST+STRESS},tok,args.max_length);del data,raw;pad=tok.pad_token_id
    if args.baseline is not None:baseline(args,opts,ds,rows,groups,scaler,batch,budget,pad,device)
    train=[dict(d,domain=int(k=='f16_train')) for k in TRAIN for d in ds[k]];args.out.mkdir(parents=True,exist_ok=True)
    for variant in args.variants:
        mode='L3' if args.target=='attention_ffn' else 'L2';mass,lam=VARIANTS[variant];weights,counts=domain_weights(train,mass)
        out=args.out/f'{variant}_seed{args.seed}';out.mkdir(exist_ok=True);config=dict(validation_only=False,experiment="EPR16F_v1",scaler_fitted_on="old_train_only",domain_definition="old_vs_new",mode=mode,target=args.target,variant=variant,source_mass=mass,source_pair_counts=counts,source_weights=weights,ranking_lambda=lam,head_precision='fp32',seed=args.seed,rank=args.rank,epochs=args.epochs,data_sha256=digest,base=BASE,revision=REV,head_lr=args.head_lr,adapter_lr=args.adapter_lr,max_length=args.max_length,batch=batch,token_budget=budget,feature_schema=scaler,head='ReLU64_binary',loss='weighted_pair_BCE_plus_marginal_rank',patience=args.patience)
        if (out/'complete.json').exists():
            assert json.loads((out/'config.json').read_text())==config,'completed config mismatch';emit('SKIP_COMPLETE',model=variant,path=str(out));continue
        if (out/'config.json').exists():assert json.loads((out/'config.json').read_text())==config,'existing config mismatch; use new output directory'
        (out/'config.json').write_text(json.dumps(config,ensure_ascii=False,indent=2));random.seed(args.seed);np.random.seed(args.seed);torch.manual_seed(args.seed)
        model,info=AutoModel.from_pretrained(BASE,output_loading_info=True,attn_implementation='sdpa',**opts);assert not info.get('missing_keys') and not info.get('mismatched_keys'),'incomplete encoder weights';model.requires_grad_(False);targets=inject(model,mode,args.rank);model.to(device);model.eval()
        torch.manual_seed(args.seed);head=Head(5*model.config.hidden_size+len(scaler['feature_names'])).to(device)
        ap=[p for p in model.parameters() if p.requires_grad];opt=torch.optim.AdamW([{'params':head.parameters(),'lr':args.head_lr}]+([{'params':ap,'lr':args.adapter_lr}] if ap else []),weight_decay=.01,fused=True)
        emit('MODEL',model=variant,targets=targets,adapter_parameters=sum(p.numel() for p in ap),head_parameters=sum(p.numel() for p in head.parameters()),base_frozen=True,source_pair_counts=counts,source_weights=weights,ranking_lambda=lam)
        cache={};tc=None
        if mode=='L0':
            st=time.perf_counter();tc=cache_features(model,train,batch,budget,pad,device)
            for k in VAL+TEST+STRESS:cache[k]=cache_features(model,ds[k],batch,budget,pad,device)
            emit('FROZEN_CACHE',seconds=time.perf_counter()-st,storage='CPU RAM only')
        best=-1.;bad=0;best_ep=0;step=0;start_ep=1
        resume=out/'resume.pt'
        if resume.exists():
            # Only read own locally generated checkpoint; contains optimizer tensors.
            ck=torch.load(resume,map_location='cpu',weights_only=True);restore(model,head,ck['weights']);opt.load_state_dict(ck['optimizer']);best=ck['best'];bad=ck['bad'];best_ep=ck['best_ep'];step=ck['step'];start_ep=ck['epoch']+1;del ck;emit('RESUME',model=variant,next_epoch=start_ep)
        for ep in range(start_ep,args.epochs+1):
            if bad>=args.patience:break
            torch.manual_seed(args.seed+ep);head.train();model.eval() # base dropout disabled; enable only adapters
            for m in model.modules():
                if isinstance(m,LoRALinear):m.drop.train()
            order=batches(train,batch,budget,args.seed+ep);st=time.perf_counter();losses=[];pairs=0;torch.cuda.reset_peak_memory_stats()
            for ix in order:
                opt.zero_grad(set_to_none=True)
                with torch.autocast('cuda',dtype=torch.bfloat16):
                    if tc is None:
                        bb=collate(train,ix,pad,device);x=features(model(input_ids=bb[0],attention_mask=bb[1]).last_hidden_state,bb);y=bb[-2]
                    else:x=torch.cat([tc[i] for i in ix]).to(device);y=torch.tensor([y for i in ix for y in train[i]['y']],device=device)
                with torch.autocast('cuda',enabled=False):
                    logits=head(x.float());plan=batch_plan(train,ix,weights,device,lam>0);loss=relation_loss(logits,y,plan,lam)
                assert torch.isfinite(loss).item(),'NONFINITE_LOSS';loss.backward();torch.nn.utils.clip_grad_norm_(list(head.parameters())+ap,1.0);opt.step();step+=1;pairs+=len(y);losses.append(loss.item()*len(y))
                if step==1 or step%25==0:emit('STEP',model=variant,epoch=ep,step=step,loss=loss.item(),epoch_steps=len(order),peak_vram_gib=torch.cuda.max_memory_allocated()/2**30)
            vs={k:score(model,head,ds[k],rows[k],batch,budget,pad,device,cache.get(k))[0] for k in VAL};macro,pol,met=validate(rows,groups,vs);emit('EPOCH',model=variant,epoch=ep,loss=sum(losses)/pairs,seconds=time.perf_counter()-st,validation_macro_f1=macro,validation=met,peak_vram_gib=torch.cuda.max_memory_allocated()/2**30)
            sd=state(model,head)
            if macro>best+1e-6:
                best=macro;best_ep=ep;bad=0;tmp=out/'best.tmp';save_file(sd,str(tmp));os.replace(tmp,out/'best.safetensors')
            else:bad+=1
            tmp=out/'resume.tmp';torch.save(dict(weights=sd,optimizer=opt.state_dict(),best=best,bad=bad,best_ep=best_ep,step=step,epoch=ep),tmp);os.replace(tmp,resume)
        restore(model,head,load_file(str(out/'best.safetensors')));emit('BEST',model=variant,epoch=best_ep,validation_macro_f1=best)
        scores={};stress={}
        for k in VAL+TEST+STRESS:
            ss,secs=score(model,head,ds[k],rows[k],batch,budget,pad,device,cache.get(k));emit('SCORE_TIME',model=variant,scope=k,seconds=secs,docs=len(ds[k]),cached=(k in cache));
            if k.endswith('_stress'):stress[k[:-7]]=ss
            else:scores[k]=ss
        gs={'singleton':{k:[[[j] for j in range(len(q['gold']))] for q in rows[k]] for k in scores},'unique_alias':{k:groups[k] for k in scores}}
        # same EPR14 evaluation grid and raw/stress policies, log prefixes EPR14_RESULT for parity.
        report_eval(rows,gs,scores,stress,variant)
        policies={g:ev.select_policies([q for k in VAL for q in rows[k]],[s for k in VAL for s in scores[k]],[a for k in VAL for a in gs[g][k]]) for g in gs};(out/'policies.json').write_text(json.dumps(policies,ensure_ascii=False,indent=2))
        (out/'complete.json').write_text(json.dumps(dict(best_epoch=best_ep,best_validation_macro_f1=best,adapter_targets=targets,base_frozen=True,ner_regression_tested=False)));resume.unlink(missing_ok=True)
        del model,head,opt,ap,cache,tc;gc.collect();torch.cuda.empty_cache()
    emit('COMPLETE',development_only=True,models=args.variants,base_frozen=True,ner_regression_tested=False,holdout2_accessed=False,db_writes=False,external_inference=False)

def selftest():
    from types import SimpleNamespace
    class Att(nn.Module):
        def __init__(self):super().__init__();self.Wqkv=nn.Linear(4,12);self.Wo=nn.Linear(4,4)
    class Layer(nn.Module):
        def __init__(self):
            super().__init__();self.attn=Att();self.mlp=nn.Module();self.mlp.Wi=nn.Linear(4,8);self.mlp.Wo=nn.Linear(8,4)
    class Dummy(nn.Module):
        def __init__(self):super().__init__();self.layers=nn.ModuleList([Layer() for _ in range(8)]);self.config=SimpleNamespace(num_hidden_layers=8)
    m=Dummy();m.requires_grad_(False);x=torch.randn(2,4);before=m.layers[-1].attn.Wo(x).detach();assert len(inject(m,'L1',2))==12;assert isinstance(m.layers[-1].mlp.Wo,nn.Linear);m2=Dummy();m2.requires_grad_(False);assert len(inject(m2,'L2',2))==16;assert all(isinstance(l.mlp.Wo,nn.Linear) for l in m2.layers);assert torch.equal(before,m.layers[-1].attn.Wo(x));m.layers[-1].attn.Wo(x).sum().backward();assert m.layers[-1].attn.Wo.b.weight.grad is not None and m.layers[-1].attn.Wo.base.weight.grad is None
    m3=Dummy();m3.requires_grad_(False);before=m3.layers[0].mlp.Wi(x).detach();targets=inject(m3,'L3',2);assert len(targets)==32 and sum('.mlp.' in t for t in targets)==16;assert torch.equal(before,m3.layers[0].mlp.Wi(x));m3.layers[0].mlp.Wi(x).sum().backward();assert m3.layers[0].mlp.Wi.b.weight.grad is not None and m3.layers[0].mlp.Wi.base.weight.grad is None;assert all(not m.base.weight.requires_grad for m in m3.modules() if isinstance(m,LoRALinear));emit('FFN_SELFTEST',passed=True,targets=len(targets))
    d=dict(ids=[1,2,3],valid=[True]*3,p=[[0,1]],v=[[2,3]],y=[1.],ix=[(0,0)],structure=np.zeros((1,2),np.float32));bb=collate([d],[0],0,'cpu');h=torch.randn(1,8,4,requires_grad=True);z=features(h,bb);assert z.shape==(1,22);head=Head(22);F.binary_cross_entropy_with_logits(head(z),bb[-2]).backward();assert h.grad is not None;sd=state(m,head);restore(m,head,sd);assert batches([d]*5,2,16)==[[0,1],[2,3],[4]];emit('SELFTEST',passed=True)
    ds=[dict(y=[1.,0.,0.,0.],ix=[(0,0),(0,1),(1,0),(1,1)],domain=0),dict(y=[0.,1.],ix=[(0,0),(0,1)],domain=1)]
    w,c=domain_weights(ds,.5);assert c==[4,2] and abs(w[0]*4-w[1]*2)<1e-8
    z=torch.tensor([2.,-1.,0.,0.,-1.,2.],requires_grad=True);y=torch.tensor([1.,0.,0.,0.,0.,1.])
    plan=batch_plan(ds,[0,1],w,'cpu',True);assert plan[1][0].tolist()==[[0,1],[4,5]]
    l=relation_loss(z,y,plan,.5);l.backward();assert torch.isfinite(l) and torch.isfinite(z.grad).all()
    good=relation_loss(z.detach(),y,plan,.5);bad=relation_loss(-z.detach(),y,plan,.5);assert good<bad
    assert torch.allclose(relation_loss(z.detach(),y,batch_plan(ds,[0,1],[1.,1.],'cpu',False),0.),F.binary_cross_entropy_with_logits(z.detach(),y))
    emit('LOSS_SELFTEST',passed=True,source_balance=True,attribute_grouping=True,none_excluded_from_ranking=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path);p.add_argument('--original',type=Path);p.add_argument('--baseline',type=Path);p.add_argument('--out',type=Path);p.add_argument('--variants',nargs='+',choices=list(VARIANTS),default=list(VARIANTS));p.add_argument('--seed',type=int,default=9123);p.add_argument('--epochs',type=int,default=16);p.add_argument('--patience',type=int,default=4);p.add_argument('--rank',type=int,default=8);p.add_argument('--target',choices=['attention','attention_ffn'],default='attention');p.add_argument('--head-lr',type=float,default=.001);p.add_argument('--adapter-lr',type=float,default=.0001);p.add_argument('--batch',type=int,default=0);p.add_argument('--token-budget',type=int,default=0);p.add_argument('--max-length',type=int,default=512);p.add_argument('--self-test',action='store_true');a=p.parse_args();os.umask(0o077);selftest();
    if not a.self_test:assert a.data and a.original and a.out;run(a)
