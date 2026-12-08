#!/usr/bin/env python3
"""EPR14 frozen layer/context/conditional linkability ablation. Gold spans only.
Requires EPR13 and previous scripts next to this file. Same full EPR13 dataset.
No external inference, production DB, saved weights/embeddings or Holdout2.
"""
import argparse, os, sys, time, gc
from pathlib import Path
from collections import defaultdict
import numpy as np
import benchmark_epr13_data as d13
import benchmark_epr12_groupwise as g
j,b,o,c,e,d9=g.j,g.b,g.o,g.c,g.e,g.d9
MODES=('last','middle','last4','fusion','fusion_context')

def contextual(h,off,valid,p,v,span_pool,doc):
    pp,vv=span_pool[p],span_pool[v]
    if pp is None or vv is None:return None,None
    base=np.concatenate((pp,vv,np.abs(pp-vv),pp*vv,doc)).astype(np.float32)
    def mean(ix):
        return e.unit(h[ix].mean(0)) if ix.any() else np.zeros(h.shape[-1],np.float32)
    lo,hi=sorted((p,v));between=valid&(off[:,0]>=lo[1])&(off[:,1]<=hi[0])
    def near(span):
        return valid&(off[:,1]>span[0]-24)&(off[:,0]<span[1]+24)&~((off[:,0]<span[1])&(off[:,1]>span[0]))
    extra=np.concatenate((mean(between),mean(near(p)),mean(near(v))))
    return base,np.concatenate((base,extra)).astype(np.float32)

def encode(col,rows,model,tok,device,batch,maxlen,scope):
    import torch
    ids=sorted({m['_doc'] for q in rows for _,m in q['features']});lookup=defaultdict(list)
    out={k:[[None]*len(q['features']) for q in rows] for k in MODES};start=time.perf_counter();enc=pool=0.;trunc=0;missing=0
    for i,q in enumerate(rows):
        for k,(_,m) in enumerate(q['features']):lookup[m['_doc']].append((i,k,m['_p'],m['_v']))
    for a in range(0,len(ids),batch):
        ii=ids[a:a+batch];texts=[col.items[i][0] for i in ii];t=time.perf_counter()
        x=tok(texts,padding=True,truncation=True,max_length=maxlen,return_tensors='pt',return_offsets_mapping=True,return_token_type_ids=False)
        off=x['offset_mapping'].cpu().numpy();mask=x['attention_mask'].cpu().numpy()
        with torch.inference_mode():
            y=model(input_ids=x['input_ids'].to(device),attention_mask=x['attention_mask'].to(device),output_hidden_states=True,return_dict=True)
            hs=y.hidden_states; b.need(hs is not None and len(hs)>=5,'HIDDEN_STATES_REQUIRED')
            # HF hidden_states[0] is embedding; final output can have final norm.
            last=y.last_hidden_state.float();mid=hs[(len(hs)-1)//2].float();tail=torch.stack([z.float() for z in hs[-4:]]).mean(0)
            fusion=(mid+tail)/2
            arrays={k:z.cpu().numpy() for k,z in [('last',last),('middle',mid),('last4',tail),('fusion',fusion)]}
            del y,hs,last,mid,tail,fusion
        if device=='cuda':torch.cuda.synchronize()
        enc+=time.perf_counter()-t;t=time.perf_counter()
        for z,i in enumerate(ii):
            valid=(off[z,:,1]>off[z,:,0])&(mask[z]>0);b.need(bool(valid.any()),'EMPTY_INPUT');text,spans=col.items[i]
            trunc+=int(off[z,valid,1].max()<len(text.rstrip()))
            for mode,h0 in arrays.items():
                h=h0[z];doc=e.unit(h[valid].mean(0));pools={sp:e.pool(h,off[z],sp) for sp in spans}
                for ri,ci,p,v in lookup[i]:
                    pp,vv=pools[p],pools[v]
                    if pp is None or vv is None:
                        if mode=='last':missing+=1
                        continue
                    if mode=='fusion':base,extra=contextual(h,off[z],valid,p,v,pools,doc);out['fusion_context'][ri][ci]=extra
                    else:base=np.concatenate((pp,vv,np.abs(pp-vv),pp*vv,doc)).astype(np.float32)
                    out[mode][ri][ci]=base
        pool+=time.perf_counter()-t
        if a==0 or (a//batch+1)%20==0 or a+batch>=len(ids):b.emit('EPR14_ENCODE_PROGRESS',scope=scope,input=col.mode,done=min(a+batch,len(ids)),total=len(ids))
    b.emit('EPR14_ENCODE',scope=scope,input=col.mode,docs=len(ids),attrs=len(rows),missing_pairs=missing,truncated_docs=trunc,encoder_seconds=enc,pooling_seconds=pool,seconds=time.perf_counter()-start,note='batch throughput; multi-layer materialization, not production latency')
    return out

def gate_matrix(rows,emb):
    ix=[];xs=[]
    for i,(q,ee) in enumerate(zip(rows,emb)):
        if not ee or any(x is None for x in ee):continue
        z=np.stack(ee);xs.append(np.concatenate([z.mean(0),z.max(0),[np.log1p(len(z))]]).astype(np.float32));ix.append(i)
    return ix,np.stack(xs) if xs else None

def fit_gate(rows,emb):
    from sklearn.linear_model import LogisticRegression
    ix,x=gate_matrix(rows,emb);y=[int(any(rows[i]['gold'])) for i in ix];b.need(set(y)=={0,1},'GATE_CLASSES');m=LogisticRegression(C=1,max_iter=1000,random_state=9123);m.fit(x,y);return m

def gate_scores(rows,emb,m):
    ix,x=gate_matrix(rows,emb);out=[None]*len(rows)
    if x is not None:
        for i,p in zip(ix,m.predict_proba(x)[:,1]):out[i]=float(p)
    return out

def combine(ss,pp,hard=False):
    return [[None]*len(s) if p is None or any(x is None for x in s) or (hard and p<.5) else [x if hard else x*p for x in s] for s,p in zip(ss,pp)]

def select_policies(rows,ss,gs):
    # Same grid as EPR13; choose on validation only. No claim of calibrated probability.
    opts=[(t,m,g.measure(rows,g.pick(ss,gs,t,m,False))) for t in g.r.GRID for m in g.r.MARGINS]
    best=max(opts,key=lambda x:(x[2]['f1_visible'] or 0,-x[2]['negative_false_link'],x[2]['precision'] or 0,x[0],x[1]))
    ret=[('best_f1',best),('fixed_065',(.65,0))]
    for p in (.95,.99):
        ok=[x for x in opts if (x[2]['precision'] or 0)>=p and x[2]['tp']>0]
        ret.append((f'p{int(p*100)}',max(ok,key=lambda x:(x[2]['recall_visible'],-x[2]['negative_false_link'],x[2]['precision'])) if ok else None))
    ok=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2]['negative_false_link']==0 and x[2]['tp']>0]
    ret.append(('p99_zero_negative',max(ok,key=lambda x:(x[2]['recall_visible'],x[2]['precision'])) if ok else None));return ret

def evaluate(sets,gs,scores,stress,tag):
    vkeys=('synth2_validation','epr9_validation','epr13_validation');valid=[q for k in vkeys for q in sets[k]]
    for group in ('singleton','unique_alias'):
        pol=select_policies(valid,[s for k in vkeys for s in scores[k]],[a for k in vkeys for a in gs[group][k]])
        b.emit('EPR14_SELECTED',model=tag,group=group,policies=pol)
        for scope in scores:
            for inp,ss in [('raw',scores[scope])]+([('surface_stress',stress[scope])] if scope in stress else []):
                rows=sets[scope];gr=gs[group][scope];diag=g.diagnostics(rows,ss,gr,False);b.emit('EPR14_TOP1',model=tag,group=group,scope=scope,input=inp,**diag)
                forced=g.pick(ss,gr,0,0,False)
                for p,opt in pol:
                    if opt is None:continue
                    th,ma=opt[:2];pred=g.pick(ss,gr,th,ma,False);met=g.measure(rows,pred)
                    # Rejections relative to the same model's unthresholded decisions; not human reviews.
                    errs=[i for i,(q,z) in enumerate(zip(rows,forced)) if z is not None and not all(q['gold'][k] for k in z)]
                    b.emit('EPR14_RESULT',model=tag,scope=scope,group=group,input=inp,policy=p,threshold=th,margin=ma,metrics=met,coverage=(met['tp']+met['fp'])/len(rows),unthresholded_errors=len(errs),rejected_errors=sum(pred[i] is None for i in errs),contrast=d13.contrast_metrics(rows,pred))
            if scope in stress:g.stability(sets[scope],scores[scope],stress[scope],gs[group][scope],False,pol,model=tag,group=group,scope=scope)

def benchmark(data,args):
    import torch
    from transformers import AutoTokenizer,AutoModel
    from threadpoolctl import threadpool_limits
    torch.set_num_threads(args.threads);t=time.perf_counter();rev=args.revision or (e.DEFAULT_REV if args.model==e.DEFAULT_MODEL else None);opts=dict(local_files_only=True,trust_remote_code=False,**({'revision':rev} if rev else {}));tok=AutoTokenizer.from_pretrained(args.model,use_fast=True,**opts);b.need(tok.is_fast,'FAST_TOKENIZER_REQUIRED');model,info=AutoModel.from_pretrained(args.model,output_loading_info=True,**opts);b.need(not info.get('missing_keys') and not info.get('mismatched_keys'),'ENCODER_WEIGHTS_INCOMPLETE');model.requires_grad_(False).eval().to(args.device)
    b.emit('EPR14_MODEL',revision=rev,device=args.device,parameters=sum(x.numel() for x in model.parameters()),layers=model.config.num_hidden_layers)
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(args.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,args.fetch_team4);root=args.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=args.threads):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        col=g.Collector();o.features=col.features;c.lexical_features=col.features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True);train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val);b.need(not tp&vp and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        old={k:d9.prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in d9.generate().items()};new={k:d13.prepare_new(v,own,make_hmac_token,refine,col,b) for k,v in data.items()}
        sets={'synth2_train':rtr,'epr13_train':new['train'],'synth2_validation':rva,'epr9_validation':old['validation'],'epr13_validation':new['validation'],'epr9_challenge':old['challenge'],'epr13_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        aug,ix,n,total=d13.augment_col(col,rtr,13011);sets['name_aug']=[rtr[i] for i in ix];b.need(bool(ix),'NO_NAME_AUG');b.emit('EPR14_AUGMENT',attrs=len(ix),docs_changed=n,docs_eligible=total)
        gs={m:{k:g.grouping(v,suffix,m) for k,v in sets.items()} for m in ('singleton','unique_alias')};tests=('synth2_validation','epr9_validation','epr13_validation','epr9_challenge','epr13_challenge','synth3_original');stress=g.stress_col(col,9124)
        es={k:encode(aug if k=='name_aug' else col,rows,model,tok,args.device,args.batch,args.max_length,k) for k,rows in sets.items()};se={k:encode(stress,sets[k],model,tok,args.device,args.batch,args.max_length,k) for k in ('synth3_original','epr9_challenge','epr13_challenge')};del model,tok,col,stress,aug;gc.collect()
        configs=[('last_baseline','last',['synth2_train']),('last_name_aug','last',['synth2_train','name_aug'])]+[(m+'_both',m,['synth2_train','name_aug','epr13_train']) for m in MODES]
        for tag,mode,keys in configs:
            rows=[q for k in keys for q in sets[k]];emb=[x for k in keys for x in es[k][mode]];b.emit('EPR14_START_FIT',model=tag,attrs=len(rows));m=e.fit(rows,emb,'semantic_structure_mlp');tt=time.perf_counter();scores={k:e.scores(sets[k],es[k][mode],m) for k in tests};ss={k:e.scores(sets[k],se[k][mode],m) for k in se};b.emit('EPR14_HEAD_TIME',model=tag,seconds=time.perf_counter()-tt,attrs=sum(len(sets[k]) for k in tests)+sum(len(sets[k]) for k in se));evaluate(sets,gs,scores,ss,tag);del m,scores,ss;gc.collect()
        # Conditional ranker trained only on linkable examples; independent gate trained on all.
        mode='fusion_context';keys=['synth2_train','name_aug','epr13_train'];rows=[q for k in keys for q in sets[k]];emb=[x for k in keys for x in es[k][mode]];ix=[i for i,q in enumerate(rows) if any(q['gold'])];b.emit('EPR14_START_FIT',model='hierarchical',attrs=len(rows),positive=len(ix));rank=e.fit([rows[i] for i in ix],[emb[i] for i in ix],'semantic_structure_mlp');gate=fit_gate(rows,emb)
        raw={k:e.scores(sets[k],es[k][mode],rank) for k in tests};st={k:e.scores(sets[k],se[k][mode],rank) for k in se};p={k:gate_scores(sets[k],es[k][mode],gate) for k in tests};ps={k:gate_scores(sets[k],se[k][mode],gate) for k in se}
        for k in tests:
            pos=[i for i,q in enumerate(sets[k]) if any(q['gold'])];neg=[i for i,q in enumerate(sets[k]) if not any(q['gold'])];b.emit('EPR14_GATE',scope=k,positive=len(pos),negative=len(neg),positive_rejected=sum(p[k][i] is None or p[k][i]<.5 for i in pos),negative_passed=sum(p[k][i] is not None and p[k][i]>=.5 for i in neg))
        for hard in (False,True):evaluate(sets,gs,{k:combine(raw[k],p[k],hard) for k in tests},{k:combine(st[k],ps[k],hard) for k in se},'hierarchical_hard' if hard else 'hierarchical_soft')
    b.emit('EPR14_COMPLETE',seconds=time.perf_counter()-t,encoder_frozen=True,db_writes=False,model_saved=False,embedding_saved=False,external_model_calls=False,holdout2_accessed=False,detector_inference=False)

def selftest():
    import torch
    from types import SimpleNamespace
    class Tok:
        def __call__(self,texts,**kw):
            n=max(map(len,texts));mask=torch.tensor([[1]*len(s)+[0]*(n-len(s)) for s in texts]);off=torch.tensor([[(i,i+1) for i in range(len(s))]+[(0,0)]*(n-len(s)) for s in texts]);return dict(input_ids=mask,attention_mask=mask,offset_mapping=off,token_type_ids=mask)
    class Model(torch.nn.Module):
        calls=0
        def forward(self,input_ids,attention_mask,output_hidden_states,return_dict):
            self.calls+=1;h=torch.stack((input_ids.float(),attention_mask.float(),torch.arange(input_ids.shape[1]).expand_as(input_ids).float()+1),dim=-1);return SimpleNamespace(last_hidden_state=h,hidden_states=tuple(h+i for i in range(7)))
    text='김민수 에게 010-0000-0000';p=(0,3);v=(text.index('010'),len(text));col=SimpleNamespace(items=[(text,(p,v))],mode='raw');rows=[dict(gold=[True],features=[({},dict(_doc=0,_p=p,_v=v))])];m=Model();z=encode(col,rows,m,Tok(),'cpu',8,512,'selftest');assert m.calls==1 and z['last'][0][0].shape==(15,) and z['fusion_context'][0][0].shape==(24,)
    neg=dict(gold=[False],features=rows[0]['features']);rr=rows+[neg];ee=[[np.ones(24,np.float32)],[np.zeros(24,np.float32)]];gm=fit_gate(rr,ee);pp=gate_scores(rr,ee,gm);assert pp[0]>pp[1];assert combine([[.8],[.8]],[.9,.1],True)==[[.8],[None]];assert abs(combine([[.8]],[.5])[0][0]-.4)<1e-8
    b.emit('EPR14_SELF_TEST',passed=True,single_forward=True,context_pooling=True,gate=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',default=e.DEFAULT_MODEL);p.add_argument('--revision');p.add_argument('--batch',type=int,default=8);p.add_argument('--max-length',type=int,default=512);p.add_argument('--threads',type=int,default=4);p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();os.umask(0o077);os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1';selftest()
    if a.self_test:return
    b.need(min(a.batch,a.max_length,a.threads)>0,'POSITIVE_ARGS');data=d13.generate();d13.validate(data);b.emit('EPR14_DATASET',counts={k:len(v) for k,v in data.items()});benchmark(data,a)
if __name__=='__main__':main()
