#!/usr/bin/env python3
"""EPR12: frozen V7, groupwise relation head with explicit NONE; surface stress.
Gold-span development experiment. No production writes or model persistence.
Requires EPR11, EPR10_fixed, EPR8 and their dependencies beside this script.
"""
import argparse, os, sys, time, random, hashlib
from pathlib import Path
from collections import Counter, defaultdict
import numpy as np
import torch
from torch import nn
import benchmark_epr11_raw_context as j
import benchmark_epr8_coreference as g8
b,o,c,r,d9,e=j.b,j.o,j.c,j.r,j.d9,j.e

class Collector(j.Collector):
    def __init__(self):
        super().__init__('raw'); self.spans={}
    def features(self,text,records,person,attr,role,strict,wide):
        f,g=super().features(text,records,person,attr,role,strict,wide)
        i=g['_doc']; self.spans[i]=tuple((x['start'],x['end'],x['label']) for x in records)
        g['_meta']=(g['_p'],g8.name_norm(text[slice(*g['_p'])]),role)
        g['_rrn']=attr['token'] if strict and attr['label']==b.RRN else None
        return f,g

def grouping(rows,suffix,mode):
    meta={};rr=defaultdict(lambda:defaultdict(set));out=[]
    for q in rows:
        fs=q['features']
        if not fs:continue
        doc=fs[0][1]['_doc']; ms=[g['_meta'] for _,g in fs]
        b.need(doc not in meta or meta[doc]==ms,'MENTION_ORDER');meta[doc]=ms
        for i,(_,g) in enumerate(fs):
            if g['_rrn'] is not None:rr[doc][i].add(g['_rrn'])
    cache={i:g8.groups(m,rr[i],mode,suffix) for i,m in meta.items()}
    for q in rows:
        fs=q['features'];out.append(cache[fs[0][1]['_doc']] if fs else [])
    return out

def substitute(text,spans,seed):
    # Deterministic document-local one-to-one character permutations; preserve lengths,
    # punctuation, repeated strings and Hangul final-consonant class. Not natural new PII.
    rng=random.Random(seed); maps={}
    for chars in ('0123456789','abcdefghijklmnopqrstuvwxyz','ABCDEFGHIJKLMNOPQRSTUVWXYZ'):
        k=rng.randrange(1,len(chars));maps.update(zip(chars,chars[k:]+chars[:k]))
    k=rng.randrange(1,399); out=list(text)
    for a,z,_ in spans:
        for i in range(a,z):
            ch=text[i];u=ord(ch)-0xac00
            if 0<=u<11172:out[i]=chr(0xac00+((u//28+k)%399)*28+u%28)
            elif ch in maps:out[i]=maps[ch]
    return ''.join(out)

def stress_col(col,seed):
    from types import SimpleNamespace
    items=[]
    for i,(text,sp) in enumerate(col.items):
        local=int.from_bytes(hashlib.sha256((str(seed)+text).encode()).digest()[:8],'big')
        s=substitute(text,col.spans[i],local);b.need(len(s)==len(text),'STRESS_OFFSET');items.append((s,sp))
    return SimpleNamespace(items=items,mode='surface_stress')

class Features:
    def __init__(self,rows):
        from sklearn.feature_extraction import DictVectorizer
        from sklearn.preprocessing import StandardScaler
        self.vec=DictVectorizer(sparse=False); self.scaler=StandardScaler()
        self.scaler.fit(self.vec.fit_transform([f for q in rows for f,_ in q['features']]))
    def transform(self,rows,emb):
        out=[]
        for q,ee in zip(rows,emb):
            b.need(len(q['features'])==len(ee),'ALIGN')
            if not ee or any(x is None for x in ee):out.append(None);continue
            s=self.scaler.transform(self.vec.transform([f for f,_ in q['features']]))*.2
            out.append(np.concatenate((np.stack(ee),s),axis=1).astype(np.float32))
        return out

class Head(nn.Module):
    def __init__(self,dim):
        super().__init__();self.hidden=nn.Sequential(nn.Linear(dim,64),nn.GELU(),nn.Dropout(.1));self.link=nn.Linear(64,1);self.none=nn.Sequential(nn.Linear(128,32),nn.GELU(),nn.Linear(32,1))
    def forward(self,x,mask,membership):
        h=self.hidden(x); logits=self.link(h).squeeze(-1)
        # Group max prevents duplicate mentions from inflating group probability.
        gl=logits[:,None,:].masked_fill(~membership,-1e9).amax(-1)
        mean=(h*mask[:,:,None]).sum(1)/mask.sum(1,keepdim=True).clamp_min(1)
        mx=h.masked_fill(~mask[:,:,None],-1e9).amax(1)
        nl=self.none(torch.cat([mean,mx],dim=-1))
        return torch.cat([gl,nl],dim=1)

def pack(xs,groups,rows,ix,training=False):
    n=max(len(xs[i]) for i in ix);k=max(len(groups[i]) for i in ix);dim=xs[ix[0]].shape[1]
    x=torch.zeros(len(ix),n,dim); mask=torch.zeros(len(ix),n,dtype=torch.bool);mem=torch.zeros(len(ix),k,n,dtype=torch.bool);target=torch.zeros(len(ix),k+1,dtype=torch.bool)
    for z,i in enumerate(ix):
        x[z,:len(xs[i])]=torch.from_numpy(xs[i]);mask[z,:len(xs[i])]=True
        for a,group in enumerate(groups[i]):
            mem[z,a,group]=True
            if training:target[z,a]=all(rows[i]['gold'][t] for t in group)
        if training:target[z,-1]=not any(rows[i]['gold'])
    return x,mask,mem,target

def loss_fn(logits,target):
    return (torch.logsumexp(logits,1)-torch.logsumexp(logits.masked_fill(~target,-1e9),1)).mean()

def fit_group(xs,groups,rows,epochs,seed):
    torch.manual_seed(seed);rng=np.random.default_rng(seed)
    valid=[i for i,x in enumerate(xs) if x is not None and groups[i] and (not any(rows[i]['gold']) or any(all(rows[i]['gold'][k] for k in a) for a in groups[i]))]
    b.need(bool(valid),'EMPTY_TRAIN');m=Head(xs[valid[0]].shape[1]);opt=torch.optim.AdamW(m.parameters(),lr=.001,weight_decay=.01);t=time.perf_counter()
    for ep in range(epochs):
        m.train();order=rng.permutation(valid).tolist();total=0.
        for start in range(0,len(order),32):
            ix=order[start:start+32];x,mask,mem,y=pack(xs,groups,rows,ix,True);opt.zero_grad();loss=loss_fn(m(x,mask,mem),y);b.need(bool(torch.isfinite(loss)),'NONFINITE_LOSS');loss.backward();torch.nn.utils.clip_grad_norm_(m.parameters(),1.);opt.step();total+=loss.item()*len(ix)
        if ep==0 or (ep+1)%10==0 or ep+1==epochs:b.emit('EPR12_TRAIN',epoch=ep+1,epochs=epochs,loss=total/len(valid))
    b.emit('EPR12_FIT',seconds=time.perf_counter()-t,train=len(valid),skipped=len(rows)-len(valid),negative=sum(not any(rows[i]['gold']) for i in valid),parameters=sum(p.numel() for p in m.parameters()),seed=seed)
    return m.eval()

def group_scores(m,xs,groups,rows):
    out=[None]*len(rows);ix=[i for i,x in enumerate(xs) if x is not None and groups[i]]
    with torch.inference_mode():
        for start in range(0,len(ix),64):
            ii=ix[start:start+64];x,mask,mem,_=pack(xs,groups,rows,ii);p=m(x,mask,mem).softmax(-1).numpy()
            for z,i in enumerate(ii):out[i]=[float(v) for v in p[z,:len(groups[i])]]+[float(p[z,-1])]
    return out

def pick(scores,groups,t,margin,rank):
    out=[]
    for s,gs in zip(scores,groups):
        if s is None or not gs or any(v is None for v in s):out.append(None);continue
        vals=s if rank else [max(s[i] for i in a) for a in gs]
        k=r.rank_pick(vals,t,margin) if rank else r.binary_pick(vals,t,margin)
        out.append(None if k is None else tuple(gs[k]))
    return out

def measure(rows,pred):
    # A mixed-person group is an error even if its representative is right.
    tp=fp=pos=neg=tn=0;states=defaultdict(Counter);mixed=0
    for q,p in zip(rows,pred):
        positive=any(q['gold']);good=p is not None and all(q['gold'][i] for i in p);bad=p is not None and not good
        tp+=int(good);fp+=int(bad);pos+=int(positive);neg+=int(not positive);tn+=int(not positive and p is None)
        mixed+=int(p is not None and any(q['gold'][i] for i in p) and not good)
        z=states[q.get('state','VISIBLE' if positive else 'OWNER_ABSENT')];z['total']+=1;z['correct_link']+=int(good);z['wrong_link']+=int(bad);z['abstain']+=int(p is None)
    return dict(tp=tp,fp=fp,positive=pos,negative=neg,negative_false_link=neg-tn,negative_correct_abstain=tn,precision=tp/(tp+fp) if tp+fp else None,recall_visible=tp/pos if pos else None,f1_visible=2*tp/(pos+tp+fp) if pos+tp+fp else None,recall_all=tp/len(rows),f1_all=2*tp/(len(rows)+tp+fp),abstain=len(rows)-tp-fp,mixed_selected=mixed,by_state={k:dict(v) for k,v in states.items()})

def tune(rows,scores,groups,rank):
    opts=[(t,m,measure(rows,pick(scores,groups,t,m,rank))) for t in r.GRID for m in r.MARGINS]
    best=max(opts,key=lambda x:(x[2]['f1_visible'] or 0,-x[2]['negative_false_link'],x[2]['precision'] or 0,x[0],x[1]));safe=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2]['negative_false_link']==0 and x[2]['tp']>0]
    return [('best_f1',best),('p99_zero_negative',max(safe,key=lambda x:(x[2]['recall_visible'],x[2]['precision'],x[0],x[1])) if safe else None)]

def diagnostics(rows,ss,gs,rank):
    visible=correct=none_top=negative=ties=missing=0
    for q,s,g in zip(rows,ss,gs):
        pos=any(q['gold']);visible+=int(pos);negative+=int(not pos)
        if not g or s is None or any(v is None for v in s):missing+=1;continue
        vals=s if rank else [max(s[i] for i in a) for a in g]
        if rank and not pos:none_top+=int(vals[-1]>max(vals[:-1]))
        if not pos:continue
        v=vals[:-1] if rank else vals;ix=[i for i,x in enumerate(v) if x==max(v)]
        ties+=int(len(ix)!=1)
        correct+=int(len(ix)==1 and all(q['gold'][i] for i in g[ix[0]]))
    return dict(visible=visible,person_top1=correct,person_top1_accuracy=correct/visible if visible else None,negative=negative,none_top_negative=none_top if rank else None,ties=ties,missing=missing)

def stability(rows,raw,stress,gs,rank,policies,**kw):
    for policy,opt in policies:
        if opt is None:continue
        t,m=opt[:2];a=pick(raw,gs,t,m,rank);z=pick(stress,gs,t,m,rank)
        # Exact group agreement, not a gold PID-based identity shortcut.
        b.emit('EPR12_STABILITY',policy=policy,total=len(rows),same_selection=sum(i==k for i,k in zip(a,z)),raw_link_to_abstain=sum(i is not None and k is None for i,k in zip(a,z)),raw_abstain_to_link=sum(i is None and k is not None for i,k in zip(a,z)),changed_link=sum(i is not None and k is not None and i!=k for i,k in zip(a,z)),**kw)

def report(rows,ss,gs,rank,policies,**kw):
    b.emit('EPR12_TOP1',**diagnostics(rows,ss,gs,rank),**kw)
    for policy,opt in policies:
        if opt is None:continue
        t,m=opt[:2];pred=pick(ss,gs,t,m,rank);b.emit('EPR12_RESULT',policy=policy,threshold=t,margin=m,metrics=measure(rows,pred),**kw)

def selftest():
    x=np.array([[1.,0.],[0.,1.]],dtype=np.float32);rows=[dict(gold=[True,False]),dict(gold=[False,False]),dict(gold=[True,True])]*4;xs=[x]*len(rows);gs=[[[0],[1]],[[0],[1]],[[0,1]]]*4
    m=fit_group(xs,gs,rows,2,9123);s=group_scores(m,xs,gs,rows);assert all(abs(sum(v)-1)<1e-5 for v in s)
    assert pick([[.1,.2,.7]],[[[0],[1]]],.3,0,True)==[None]
    assert measure([dict(gold=[True,False])],[(0,1)])['fp']==1
    assert measure([dict(gold=[True,False])],[(0,1)])['positive']==1
    # Nonexistent padded group receives zero probability; multiple positive mentions accepted.
    xx,mm,mem,y=pack(xs,gs,rows,[0,2],True);p=m(xx,mm,mem).softmax(-1);assert p[1,1]==0 and y[1,0]
    text='김민수 민수 010-1234-5678';z=substitute(text,[(0,3,'person'),(4,6,'person'),(7,len(text),'phone_number')],123);assert len(z)==len(text) and z[1:3]==z[4:6] and z!=text and z[10]=='-'
    pol=tune(rows,s,gs,True);report(rows,s,gs,True,pol,scope='selftest');stability(rows,s,s,gs,True,pol,scope='selftest')
    b.emit('EPR12_SELF_TEST',passed=True,group_padding=True,none=True,mixed_error=True,surface_offsets=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',default=e.DEFAULT_MODEL);p.add_argument('--revision');p.add_argument('--batch',type=int,default=8);p.add_argument('--max-length',type=int,default=512);p.add_argument('--threads',type=int,default=4);p.add_argument('--epochs',type=int,default=35);p.add_argument('--seed',type=int,default=9123);p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();torch.set_num_threads(a.threads);selftest()
    if a.self_test:return
    b.need(min(a.batch,a.max_length,a.threads,a.epochs)>0,'POSITIVE_ARGS');os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    from transformers import AutoModel,AutoTokenizer
    from threadpoolctl import threadpool_limits
    t=time.perf_counter();rev=a.revision or (e.DEFAULT_REV if a.model==e.DEFAULT_MODEL else None);opts=dict(local_files_only=True,trust_remote_code=False,**({'revision':rev} if rev else {}));tok=AutoTokenizer.from_pretrained(a.model,use_fast=True,**opts);b.need(tok.is_fast,'FAST_TOKENIZER_REQUIRED');model,info=AutoModel.from_pretrained(a.model,output_loading_info=True,**opts);b.need(not info.get('missing_keys') and not info.get('mismatched_keys'),'ENCODER_WEIGHTS_INCOMPLETE');model.requires_grad_(False).eval().to(a.device)
    b.emit('EPR12_MODEL',revision=rev,device=a.device,parameters=sum(x.numel() for x in model.parameters()))
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4);root=a.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=a.threads):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        col=Collector();o.features=col.features;c.lexical_features=col.features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True);train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val);b.need(not tp&vp and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        new={k:d9.prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in d9.generate().items()};sets={'synth2_train':rtr,'new_train':new['train'],'synth2_validation':rva,'new_validation':new['validation'],'new_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        gs={mode:{k:grouping(rows,suffix,mode) for k,rows in sets.items()} for mode in ('singleton','unique_alias')}
        es={k:j.encode(col,rows,model,tok,a.device,a.batch,a.max_length,k) for k,rows in sets.items()}
        testscopes=('synth2_validation','new_validation','new_challenge','synth3_original');stress=stress_col(col,a.seed+1);se={k:j.encode(stress,sets[k],model,tok,a.device,a.batch,a.max_length,k) for k in ('new_challenge','synth3_original')};del model,tok,col,stress
        for aug in (False,True):
            trkeys=['synth2_train']+(['new_train'] if aug else []);vkeys=['synth2_validation','new_validation'];tag='synth2_plus_new' if aug else 'synth2_only';train=[q for k in trkeys for q in sets[k]];valid=[q for k in vkeys for q in sets[k]];et=[x for k in trkeys for x in es[k]];ev=[x for k in vkeys for x in es[k]]
            # Binary MLP control uses exact EPR11 features and fixed EPR10 thresholds.
            control=e.fit(train,et,'semantic_structure_mlp');f=Features(train);xs={k:f.transform(sets[k],es[k]) for k in sets};sx={k:f.transform(sets[k],se[k]) for k in se}
            cs={k:e.scores(sets[k],es[k],control) for k in testscopes};css={k:e.scores(sets[k],se[k],control) for k in se}
            for mode in ('singleton','unique_alias'):
                groups=gs[mode];vg=[x for k in vkeys for x in groups[k]];tg=[x for k in trkeys for x in groups[k]]
                pol=tune(valid,[x for k in vkeys for x in cs[k]],vg,False)+[('epr10_fixed_best',j.FIXED[tag,'semantic_structure_mlp'][0])]
                b.emit('EPR12_SELECTED',training=tag,head='binary_mlp',group=mode,policies=pol)
                for k in testscopes:report(sets[k],cs[k],groups[k],False,pol,training=tag,head='binary_mlp',group=mode,scope=k,input='raw')
                for k in se:
                    report(sets[k],css[k],groups[k],False,pol,training=tag,head='binary_mlp',group=mode,scope=k,input='surface_stress')
                    stability(sets[k],cs[k],css[k],groups[k],False,pol,training=tag,head='binary_mlp',group=mode,scope=k)
                # No synthetic candidate dropout: genuine negatives only. S2-only is a diagnostic control.
                b.emit('EPR12_START_FIT',training=tag,head='groupwise',group=mode)
                m=fit_group([x for k in trkeys for x in xs[k]],tg,train,a.epochs,a.seed)
                vs=group_scores(m,[x for k in vkeys for x in xs[k]],vg,valid);pol=tune(valid,vs,vg,True);b.emit('EPR12_SELECTED',training=tag,head='groupwise',group=mode,policies=pol)
                raw_scores={}
                for k in testscopes:
                    st=time.perf_counter();ss=group_scores(m,xs[k],groups[k],sets[k]);raw_scores[k]=ss;report(sets[k],ss,groups[k],True,pol,training=tag,head='groupwise',group=mode,scope=k,input='raw',head_seconds=time.perf_counter()-st)
                for k in se:
                    ss=group_scores(m,sx[k],groups[k],sets[k]);report(sets[k],ss,groups[k],True,pol,training=tag,head='groupwise',group=mode,scope=k,input='surface_stress')
                    stability(sets[k],raw_scores[k],ss,groups[k],True,pol,training=tag,head='groupwise',group=mode,scope=k)
    b.emit('EPR12_COMPLETE',seconds=time.perf_counter()-t,encoder_frozen=True,db_writes=False,model_saved=False,embedding_saved=False,external_model_calls=False,holdout2_accessed=False,detector_inference=False)
if __name__=='__main__':main()
