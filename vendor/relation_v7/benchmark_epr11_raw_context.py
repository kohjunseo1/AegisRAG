#!/usr/bin/env python3
"""EPR11: original-text frozen encoder probe, matched to EPR10.
Requires benchmark_epr10_frozen_fixed.py and its existing EPR3/4/5/6/9 dependencies.
Gold spans only. Raw inputs/embeddings are transient local memory; no saved model,
embedding cache, DB writes, external inference or Holdout2 access. Not actual NER
hidden-state handoff or production latency. Optional masked rerun for matched control.
"""
import argparse, os, sys, time
from pathlib import Path
import numpy as np
import benchmark_epr10_frozen_fixed as e
b,o,c,r,d9=e.b,e.o,e.c,e.r,e.d9

class Collector(e.Collector):
    def __init__(self, mode='raw'):
        super().__init__(); self.mode=mode
    def features(self,text,records,person,attr,role,strict,wide):
        if self.mode=='masked':return super().features(text,records,person,attr,role,strict,wide)
        f,g=c.old_features(text,records,person,attr,role,strict,wide)
        if self.last is None or self.last[0] is not records:
            sp={};cursor=0
            for x in sorted(records,key=lambda x:(x['start'],x['end'])):
                a,z=x['start'],x['end'];b.need(cursor<=a<z<=len(text),'RAW_SPAN');cursor=z
                sp[a,z,x['label']]=(a,z)
            key=(text,tuple(sp.values()))
            if key not in self.docs:self.docs[key]=len(self.items);self.items.append(key)
            self.last=(records,self.docs[key],sp)
        _,i,sp=self.last
        return f,dict(g,_doc=i,_p=sp[person['start'],person['end'],'person'],_v=sp[attr['start'],attr['end'],attr['label']])

# Same pooling and head features as EPR10. Do not print texts or embeddings.
def encode(col,rows,model,tok,device,batch,maxlen,scope):
    import torch
    ids=sorted({g['_doc'] for q in rows for _,g in q['features']});vectors={};t=time.perf_counter();truncated=0
    for start in range(0,len(ids),batch):
        ii=ids[start:start+batch];texts=[col.items[i][0] for i in ii]
        x=tok(texts,padding=True,truncation=True,max_length=maxlen,return_tensors='pt',return_offsets_mapping=True,return_token_type_ids=False)
        off=x.pop('offset_mapping').cpu().numpy();mask=x['attention_mask'].cpu().numpy()
        with torch.inference_mode():
            h=model(input_ids=x['input_ids'].to(device),attention_mask=x['attention_mask'].to(device)).last_hidden_state.float().cpu().numpy()
        for j,i in enumerate(ii):
            valid=(off[j,:,1]>off[j,:,0])&(mask[j]>0);b.need(bool(valid.any()),'EMPTY_INPUT')
            s,sp=col.items[i];truncated+=int(off[j,valid,1].max()<len(s.rstrip()))
            vectors[i]=(e.unit(h[j,valid].mean(0)),{span:e.pool(h[j],off[j],span) for span in sp})
        if start==0 or (start//batch+1)%20==0 or start+batch>=len(ids):
            b.emit('EPR11_ENCODE_PROGRESS',input_mode=col.mode,scope=scope,done=min(start+batch,len(ids)),total=len(ids))
    out=[];missing=0
    for q in rows:
        xx=[]
        for _,g in q['features']:
            doc,pools=vectors[g['_doc']];p,v=pools[g['_p']],pools[g['_v']]
            if p is None or v is None:xx.append(None);missing+=1
            else:xx.append(np.concatenate((p,v,np.abs(p-v),p*v,doc)).astype(np.float32))
        out.append(xx)
    b.emit('EPR11_ENCODE',input_mode=col.mode,scope=scope,unique_encoded_docs=len(ids),attrs=len(rows),missing_pairs=missing,truncated_docs=truncated,seconds=time.perf_counter()-t,note='batch throughput, not request latency')
    return out

# Fixed policies from the completed EPR10 run, plus validation-only retuning.
FIXED={
 ('synth2_only','semantic_lr'):((.3,0),(.85,0)),
 ('synth2_only','semantic_structure_lr'):((.65,0),(.85,.15)),
 ('synth2_only','semantic_structure_mlp'):((.65,0),None),
 ('synth2_plus_new','semantic_lr'):((.5,0),(.85,0)),
 ('synth2_plus_new','semantic_structure_lr'):((.5,0),(.85,0)),
 ('synth2_plus_new','semantic_structure_mlp'):((.75,0),(.85,0)),
}

def top1(rows,ss):
    visible=correct=ties=missing=0
    for q,s in zip(rows,ss):
        if not any(q['gold']):continue
        visible+=1
        if not s or any(z is None for z in s):missing+=1;continue
        ix=[i for i,z in enumerate(s) if z==max(s)]
        if len(ix)!=1:ties+=1;continue
        correct+=int(q['gold'][ix[0]])
    return dict(visible=visible,correct=correct,ties=ties,missing=missing,accuracy=correct/visible if visible else None)

def selftest():
    import torch
    from types import SimpleNamespace
    class Tok:
        def __call__(self,texts,**kw):
            assert kw['return_token_type_ids'] is False
            n=max(map(len,texts));mask=torch.tensor([[1]*len(s)+[0]*(n-len(s)) for s in texts]);off=torch.tensor([[(i,i+1) for i in range(len(s))]+[(0,0)]*(n-len(s)) for s in texts])
            return dict(input_ids=mask,attention_mask=mask,offset_mapping=off,token_type_ids=mask)
    class Model(torch.nn.Module):
        def forward(self,input_ids,attention_mask):return SimpleNamespace(last_hidden_state=torch.stack((input_ids.float(),attention_mask.float(),torch.ones_like(input_ids).float()),dim=-1))
    text='김민수 전화번호 010-0000-0000';p=dict(label='person',start=0,end=3);v=dict(label='phone_number',start=text.index('010'),end=len(text));rec=[p,v]
    for mode in ('raw','masked'):
        col=Collector(mode);f,g=col.features(text,rec,p,v,'',False,False)
        assert col.items[0][0]==text if mode=='raw' else '김민수' not in col.items[0][0]
        assert col.items[0][0][slice(*g['_p'])]==('김민수' if mode=='raw' else '[인물]')
        rows=[dict(gold=[True],features=[(f,g)])]
        z=encode(col,rows,Model(),Tok(),'cpu',1,512,'selftest');assert z[0][0].shape==(15,)
        assert top1(rows,[[.8]])['correct']==1
    assert top1([dict(gold=[True,False])],[[.8,.8]])['ties']==1
    assert e.select([[.8,None]],.5,0)==[None]
    b.emit('EPR11_SELF_TEST',passed=True,raw_offsets=True,masked_control=True,strict_encoder_signature=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',default=e.DEFAULT_MODEL);p.add_argument('--revision');p.add_argument('--batch',type=int,default=8);p.add_argument('--max-length',type=int,default=512);p.add_argument('--threads',type=int,default=4);p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--input-mode',choices=['raw','masked'],default='raw');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    b.need(a.batch>0 and a.max_length>0 and a.threads>0,'POSITIVE_ARGS')
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    from transformers import AutoTokenizer,AutoModel
    from threadpoolctl import threadpool_limits
    torch.set_num_threads(a.threads);rev=a.revision or (e.DEFAULT_REV if a.model==e.DEFAULT_MODEL else None);opts=dict(local_files_only=True,trust_remote_code=False,**({'revision':rev} if rev else {}));t=time.perf_counter()
    tok=AutoTokenizer.from_pretrained(a.model,use_fast=True,**opts);b.need(tok.is_fast,'FAST_TOKENIZER_REQUIRED')
    model,info=AutoModel.from_pretrained(a.model,output_loading_info=True,**opts);b.need(not info.get('missing_keys') and not info.get('mismatched_keys'),'ENCODER_WEIGHTS_INCOMPLETE');model.requires_grad_(False);model.eval().to(a.device)
    b.emit('EPR11_MODEL',input_mode=a.input_mode,model_type=model.config.model_type,revision=rev,device=a.device,parameters=sum(x.numel() for x in model.parameters()),load_seconds=time.perf_counter()-t,raw_logs=False)
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4);root=a.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=a.threads):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        col=Collector(a.input_mode);o.features=col.features;c.lexical_features=col.features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val);b.need(not tp&vp and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        new={k:d9.prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in d9.generate().items()}
        sets={'synth2_train':rtr,'new_train':new['train'],'synth2_validation':rva,'new_validation':new['validation'],'new_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        es={k:encode(col,rows,model,tok,a.device,a.batch,a.max_length,k) for k,rows in sets.items()};valid=rva+new['validation'];ev=es['synth2_validation']+es['new_validation']
        del col,ds,model,tok
        # Frozen embeddings reused by all six fits. Do not write weights or vectors.
        for aug in (False,True):
            train=rtr+(new['train'] if aug else []);et=es['synth2_train']+(es['new_train'] if aug else []);tag='synth2_plus_new' if aug else 'synth2_only'
            for mode in ('semantic_lr','semantic_structure_lr','semantic_structure_mlp'):
                m=e.fit(train,et,mode);best,safe=e.tune(valid,e.scores(valid,ev,m));b.emit('EPR11_SELECTED',input_mode=a.input_mode,training=tag,mode=mode,best_f1=best,p99_zero_negative=safe)
                fx,fs=FIXED[tag,mode]
                policies=[('best_f1',best[:2]),('p99_zero_negative',safe[:2] if safe else None),('epr10_fixed_best',fx),('epr10_fixed_p99',fs)]
                for scope in ('synth2_validation','new_validation','new_challenge','synth3_original'):
                    rows=sets[scope];st=time.perf_counter();ss=e.scores(rows,es[scope],m);elapsed=time.perf_counter()-st
                    b.emit('EPR11_TOP1',input_mode=a.input_mode,training=tag,mode=mode,scope=scope,**top1(rows,ss))
                    for policy,opt in policies:
                        if opt is None:continue
                        th,ma=opt;pred=e.select(ss,th,ma);b.emit('EPR11_RESULT',input_mode=a.input_mode,training=tag,mode=mode,scope=scope,policy=policy,threshold=th,margin=ma,metrics=d9.measure(rows,pred),legacy=o.metric(rows,pred)[0] if scope.startswith('synth') else None,head_seconds=elapsed)
    b.emit('EPR11_COMPLETE',input_mode=a.input_mode,seconds=time.perf_counter()-t,db_writes=False,external_model_calls=False,holdout2_accessed=False,detector_inference=False,encoder_inference=True,model_saved=False,embedding_saved=False)
if __name__=='__main__':main()
