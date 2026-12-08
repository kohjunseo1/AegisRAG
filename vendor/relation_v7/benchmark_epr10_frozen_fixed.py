#!/usr/bin/env python3
"""EPR10: frozen local encoder, one contextual pass per masked document.
Same EPR9 split, no fine-tuning, no model persistence, no external inference.
Requires EPR3/4/5/6/9 beside this script and a cached HF encoder or --model local path.
"""
import argparse, os, sys, time, re, warnings
from pathlib import Path
import numpy as np
import benchmark_epr3_matching as b
import benchmark_epr4_ownership as o
import benchmark_epr5_context as c
import benchmark_epr6_ranking as r
import benchmark_epr9_data as d9

DEFAULT_MODEL='PII-detect/pii-v7-onepass'
DEFAULT_REV='8ff10e86137c4abb2f402a0fd91264b7c02f6404'
LABELS={'person':'인물','phone_number':'전화번호','email':'이메일','address':'주소','account_number':'계좌번호','card_number':'카드번호','resident_registration_number':'주민등록번호'}

def masked_doc(text, records):
    parts=[];spans={};cursor=0;size=0
    for e in sorted(records,key=lambda e:(e['start'],e['end'])):
        a,z=e['start'],e['end'];b.need(cursor<=a<z<=len(text),'MASK_SPAN')
        s=re.sub(r'\d+', '0', text[cursor:a]);parts.append(s);size+=len(s)
        marker='['+LABELS.get(e['label'],'정보')+']';k=(a,z,e['label']);spans[k]=(size,size+len(marker));parts.append(marker);size+=len(marker);cursor=z
    parts.append(re.sub(r'\d+','0',text[cursor:]));return ''.join(parts),spans

class Collector:
    def __init__(self): self.docs={};self.items=[];self.last=None
    def features(self,text,records,person,attr,role,strict,wide):
        f,g=c.old_features(text,records,person,attr,role,strict,wide)
        # Cache by current records object, not by raw person ID or label truth.
        if self.last is None or self.last[0] is not records:
            s,sp=masked_doc(text,records);key=(s,tuple(sp.values()))
            if key not in self.docs:self.docs[key]=len(self.items);self.items.append(key)
            self.last=(records,self.docs[key],sp)
        _,i,sp=self.last
        p=sp[person['start'],person['end'],'person'];v=sp[attr['start'],attr['end'],attr['label']]
        return f,dict(g,_doc=i,_p=p,_v=v)

def unit(x):
    return x/max(float(np.linalg.norm(x)),1e-8)

def pool(hidden, offsets, span):
    # Only actual tokens overlapping a masked entity, never special/pad tokens.
    ix=(offsets[:,1]>offsets[:,0])&(offsets[:,0]<span[1])&(offsets[:,1]>span[0])
    # Require both boundaries covered (no silently truncated target).
    if not ix.any() or offsets[ix,0].min()>span[0] or offsets[ix,1].max()<span[1]:return None
    return unit(hidden[ix].mean(0))

def encode(collector,rows,model,tok,device,batch,maxlen,scope):
    import torch
    ids=sorted({g['_doc'] for q in rows for _,g in q['features']});vectors={};t=time.perf_counter();truncated=0
    for start in range(0,len(ids),batch):
        ii=ids[start:start+batch];texts=[collector.items[i][0] for i in ii]
        inputs=tok(texts,padding=True,truncation=True,max_length=maxlen,return_tensors='pt',return_offsets_mapping=True,return_token_type_ids=False)
        offsets=inputs.pop('offset_mapping').cpu().numpy();mask=inputs['attention_mask'].cpu().numpy()
        # ModernBERT has no token_type_ids argument; pass only supported inputs.
        with torch.inference_mode():
            h=model(input_ids=inputs['input_ids'].to(device),attention_mask=inputs['attention_mask'].to(device)).last_hidden_state.float().cpu().numpy()
        for j,i in enumerate(ii):
            off=offsets[j];valid=(off[:,1]>off[:,0])&(mask[j]>0)
            if not valid.any():raise RuntimeError('EMPTY_ENCODER_INPUT')
            s,spans=collector.items[i];truncated+=int(off[valid,1].max()<len(s.rstrip()))
            vectors[i]=(unit(h[j,valid].mean(0)),{span:pool(h[j],off,span) for span in spans})
        if start==0 or (start//batch+1)%20==0 or start+batch>=len(ids):b.emit('EPR10_ENCODE_PROGRESS',scope=scope,done=min(start+batch,len(ids)),total=len(ids))
    out=[];missing=0
    for q in rows:
        xx=[]
        for f,g in q['features']:
            doc,pools=vectors[g['_doc']];p,v=pools[g['_p']],pools[g['_v']]
            if p is None or v is None:xx.append(None);missing+=1
            else:xx.append(np.concatenate((p,v,np.abs(p-v),p*v,doc)).astype(np.float32))
        out.append(xx)
    b.emit('EPR10_ENCODE',scope=scope,unique_masked_docs=len(ids),attrs=len(rows),missing_pairs=missing,truncated_docs=truncated,seconds=time.perf_counter()-t,note='deduplicated batch throughput, not request latency')
    return out

def unpack(rows,emb,structure):
    fs=[];ys=[];indices=[]
    for i,(q,ee) in enumerate(zip(rows,emb)):
        b.need(len(ee)==len(q['gold']),'EMBED_ALIGNMENT')
        for j,(x,y) in enumerate(zip(ee,q['gold'])):
            if x is None:continue
            fs.append((x,q['features'][j][0] if structure else {}));ys.append(int(y));indices.append((i,j))
    return fs,np.asarray(ys,dtype=int),indices

def fit(rows,emb,mode):
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    from sklearn.neural_network import MLPClassifier
    fs,y,_=unpack(rows,emb,mode!='semantic_lr');b.need(set(y)=={0,1},'TRAIN_CLASSES')
    vec=DictVectorizer(sparse=False);s=vec.fit_transform([f for _,f in fs]);scaler=StandardScaler();s=scaler.fit_transform(s) if s.shape[1] else s
    X=np.concatenate((np.stack([x for x,_ in fs]),s*.2),axis=1)
    clf=MLPClassifier(hidden_layer_sizes=(64,),alpha=.01,max_iter=300,random_state=9123,early_stopping=False) if mode=='semantic_structure_mlp' else LogisticRegression(C=1,max_iter=1500,random_state=9123)
    t=time.perf_counter();clf.fit(X,y);b.emit('EPR10_FIT',mode=mode,pairs=len(y),positive=int(y.sum()),dimensions=X.shape[1],iterations=int(np.max(clf.n_iter_)),seconds=time.perf_counter()-t)
    return mode,vec,scaler,clf

def scores(rows,emb,model):
    mode,vec,scaler,clf=model;fs,_,ix=unpack(rows,emb,mode!='semantic_lr');out=[[None]*len(q['gold']) for q in rows]
    if fs:
        s=vec.transform([f for _,f in fs]);s=scaler.transform(s) if s.shape[1] else s
        X=np.concatenate((np.stack([x for x,_ in fs]),s*.2),axis=1)
        for (i,j),z in zip(ix,clf.predict_proba(X)[:,1]):out[i][j]=float(z)
    return out

def select(ss,t,m):
    # If any candidate was truncated, do not decide among an incomplete set.
    return [None if not s or any(z is None for z in s) else r.binary_pick(s,t,m) for s in ss]

def tune(rows,ss):
    opts=[(t,m,d9.measure(rows,select(ss,t,m))) for t in r.GRID for m in r.MARGINS]
    best=max(opts,key=lambda x:(x[2]['f1_visible'] or 0,-x[2]['negative_false_link'],x[2]['precision'] or 0,x[0],x[1]))
    ok=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2]['negative_false_link']==0 and x[2]['tp']>0]
    return best,max(ok,key=lambda x:(x[2]['recall_visible'],x[2]['precision'],x[0],x[1])) if ok else None

def encoder_regression_test():
    # Exercise the real encode() path with a strict ModernBERT-like signature.
    # Deliberately return token_type_ids even though the tokenizer was asked not to.
    import torch
    from types import SimpleNamespace
    class MockTokenizer:
        def __call__(self, texts, **kw):
            assert kw['return_token_type_ids'] is False
            n=max(map(len,texts))
            offsets=[[(i,i+1) for i in range(len(s))]+[(0,0)]*(n-len(s)) for s in texts]
            mask=torch.tensor([[1]*len(s)+[0]*(n-len(s)) for s in texts])
            return dict(input_ids=mask.clone(),attention_mask=mask,token_type_ids=torch.zeros_like(mask),offset_mapping=torch.tensor(offsets))
    class StrictEncoder(torch.nn.Module):
        def forward(self,input_ids,attention_mask):
            return SimpleNamespace(last_hidden_state=torch.stack((input_ids.float(),attention_mask.float(),torch.ones_like(input_ids).float()),dim=-1))
    col=SimpleNamespace(items=[('[인물] [전화번호]',((0,4),(5,11)))])
    rows=[dict(features=[({},dict(_doc=0,_p=(0,4),_v=(5,11)))])]
    result=encode(col,rows,StrictEncoder(),MockTokenizer(),'cpu',1,512,'selftest_strict_encoder')
    assert result[0][0] is not None and result[0][0].shape==(15,)

def selftest():
    text='김민수의 연락처는 010-0000-0000';rec=[dict(start=0,end=3,label='person'),dict(start=10,end=len(text),label='phone_number')]
    # Use actual offset rather than an assumed literal position.
    rec[1]['start']=text.index('010');s,sp=masked_doc(text,rec);assert '김민수' not in s and '010' not in s
    assert s[slice(*sp[0,3,'person'])]=='[인물]'
    h=np.eye(4,dtype=np.float32);off=np.array([[0,0],[0,1],[1,3],[3,4]]);assert pool(h,off,(0,3)) is not None and pool(h,off,(2,5)) is None
    rows=[dict(gold=[True,False],features=[({'person_before':1},{}),({'person_before':0},{})]),dict(gold=[False,True],features=[({'person_before':0},{}),({'person_before':1},{})]),dict(gold=[False,False],features=[({'person_before':0},{}),({'person_before':0},{})])]*8
    em=[[np.array([1.,0.]),np.array([0.,1.])],[np.array([0.,1.]),np.array([1.,0.])],[np.array([0.,1.]),np.array([0.,1.])]]*8
    for mode in ('semantic_lr','semantic_structure_lr','semantic_structure_mlp'):
        m=fit(rows,em,mode);ss=scores(rows,em,m);assert ss[0][0]>ss[0][1] and tune(rows,ss)[0][2]['tp']>0
    assert select([[.9,None],[.9,.2]],.5,0)==[None,0];encoder_regression_test();b.emit('EPR10_SELF_TEST',passed=True,token_type_ids_regression=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',default=DEFAULT_MODEL);p.add_argument('--revision');p.add_argument('--batch',type=int,default=8);p.add_argument('--max-length',type=int,default=512);p.add_argument('--threads',type=int,default=4);p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    from transformers import AutoTokenizer, AutoModel
    from threadpoolctl import threadpool_limits
    torch.set_num_threads(a.threads);rev=a.revision or (DEFAULT_REV if a.model==DEFAULT_MODEL else None)
    opts=dict(local_files_only=True,trust_remote_code=False,**({'revision':rev} if rev else {}))
    t=time.perf_counter();tok=AutoTokenizer.from_pretrained(a.model,use_fast=True,**opts);b.need(tok.is_fast,'FAST_TOKENIZER_REQUIRED')
    model,info=AutoModel.from_pretrained(a.model,output_loading_info=True,**opts);b.need(not info.get('missing_keys') and not info.get('mismatched_keys'),'ENCODER_WEIGHTS_INCOMPLETE')
    model.requires_grad_(False);model.eval().to(a.device);b.emit('EPR10_MODEL',model_type=model.config.model_type,revision=rev,device=a.device,parameters=sum(x.numel() for x in model.parameters()),load_seconds=time.perf_counter()-t)
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4);root=a.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=a.threads):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        col=Collector();o.features=col.features;c.lexical_features=col.features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val);b.need((len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        new={k:d9.prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in d9.generate().items()}
        sets={'synth2_train':rtr,'new_train':new['train'],'synth2_validation':rva,'new_validation':new['validation'],'new_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        es={k:encode(col,rows,model,tok,a.device,a.batch,a.max_length,k) for k,rows in sets.items()};valid=rva+new['validation'];ev=es['synth2_validation']+es['new_validation']
        for aug in (False,True):
            train=rtr+(new['train'] if aug else []);et=es['synth2_train']+(es['new_train'] if aug else []);tag='synth2_plus_new' if aug else 'synth2_only'
            for mode in ('semantic_lr','semantic_structure_lr','semantic_structure_mlp'):
                m=fit(train,et,mode);best,safe=tune(valid,scores(valid,ev,m));b.emit('EPR10_SELECTED',training=tag,mode=mode,best_f1=best,p99_zero_negative=safe)
                for scope in ('synth2_validation','new_validation','new_challenge','synth3_original'):
                    rows=sets[scope];st=time.perf_counter();ss=scores(rows,es[scope],m);elapsed=time.perf_counter()-st
                    for policy,opt in [('best_f1',best),('p99_zero_negative',safe)]:
                        if opt is None:continue
                        th,ma,_=opt;pred=select(ss,th,ma);b.emit('EPR10_RESULT',training=tag,mode=mode,scope=scope,policy=policy,threshold=th,margin=ma,metrics=d9.measure(rows,pred),legacy=o.metric(rows,pred)[0] if scope.startswith('synth') else None,head_seconds=elapsed)
    b.emit('EPR10_COMPLETE',seconds=time.perf_counter()-t,db_writes=False,external_model_calls=False,holdout2_accessed=False,detector_inference=False,encoder_inference=True)
if __name__=='__main__':main()
