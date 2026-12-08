#!/usr/bin/env python3
"""Frozen F2 CPU scoring + matched-subset identity refit. Development only.
No encoder training, no Holdout2, no DB. Synth2 RE-train predictions are in-sample.
"""
import argparse, copy, hashlib, json, math, os, secrets, sys, time
from collections import defaultdict
from pathlib import Path
import numpy as np
import benchmark_epr3_matching as E
import benchmark_epr18_registry as R
import benchmark_epr18b_diagnosis as D
import epr17_policy_audit as A
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

SHA='995f4d817dbe178399c06fe564f011c477956d8d38b8406421a9ff4e9d26e969'
CK='fc4a6800a5fe6003be7daac0409e2d8d42cc2142a33af01ce30cae155d29782b'
SCOPES=('synth2_train','synth2_validation','synth3_original')
COUNTS=(763,123,755)
GRID=(.3,.4,.5,.6,.65,.7,.75,.8,.85,.9,.95,.97,.98,.99,.995,1.000001)
need=R.need

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,x):
    p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix('.tmp');tmp.write_text(json.dumps(x,ensure_ascii=False,allow_nan=False));tmp.replace(p)
def emit(tag,**x):R.emit('EPR18C3_'+tag,**x)

def score_all(a,payload,modelmeta):
    """Cache per-scope CPU scores; use exact original scaler and checkpoint."""
    ck=a.checkpoint;need(sha(ck/'best.safetensors')==CK,'CHECKPOINT_HASH');cfg=json.loads((ck/'config.json').read_text());done=json.loads((ck/'complete.json').read_text())
    need(cfg['data_sha256']==SHA and cfg['mode']=='L3' and cfg['rank']==32 and cfg['head_precision']=='fp32' and cfg['max_length']==512 and done['base_frozen'],'CHECKPOINT_CONFIG')
    meta=dict(data_sha256=SHA,checkpoint_sha256=CK,precision='fp32_cpu',base_revision=payload['base_revision'],batch=a.batch)
    def check(k,d):
        need(d['meta']==meta and d['scope']==k,'SCORE_CACHE_MISMATCH')
        rr=sorted((q for doc in payload['sets'][k] for q in doc['rows']),key=lambda x:x['index']);need(len(rr)==len(d['probabilities']) and len(rr)==COUNTS[SCOPES.index(k)],'SCORE_ROWS')
        for q,z in zip(rr,d['probabilities']):need(len(z)==len(q['pairs']) and np.isfinite(z).all() and min(z)>=0 and max(z)<=1,'SCORE_VALUES')
        return d['probabilities']
    out={}
    for k in SCOPES:
        f=a.cache/(k+'.json')
        if f.exists():out[k]=check(k,json.loads(f.read_text()));emit('CACHE_HIT',scope=k,rows=len(out[k]))
    if len(out)==3:return out
    need(not a.eval_only,'MISSING_CACHE: run without --eval-only first')
    import torch
    from transformers import AutoModel,AutoTokenizer
    from safetensors.torch import load_file
    import train_epr16f as T
    need(cfg['revision']==T.REV==payload['base_revision'] and cfg['base']==T.BASE,'BASE_REV')
    torch.set_num_threads(a.threads);torch.set_float32_matmul_precision('highest')
    opts=dict(revision=T.REV,trust_remote_code=False,token=os.getenv('HF_TOKEN') or None,local_files_only=not a.allow_download)
    emit('MODEL_LOAD',device='cpu',torch=torch.__version__,offline=not a.allow_download)
    tok=AutoTokenizer.from_pretrained(T.BASE,use_fast=True,**opts)
    # Original train-only feature scaler exactly as EPR16F.
    scopes=tuple(dict.fromkeys(T.OLD_TRAIN+SCOPES));ds,rows,_,scaler=T.prepare({k:payload['sets'][k] for k in scopes},tok,512)
    saved=cfg['feature_schema'];need(saved['feature_names']==scaler['feature_names'] and saved['multiplier']==scaler['multiplier'] and all(np.allclose(saved[k],scaler[k],rtol=0,atol=1e-10) for k in ('mean','scale')),'SCALER_PARITY')
    model,info=AutoModel.from_pretrained(T.BASE,output_loading_info=True,attn_implementation='sdpa',**opts);need(not info.get('missing_keys') and not info.get('mismatched_keys'),'BASE_WEIGHTS');model.requires_grad_(False);need(T.inject(model,cfg['mode'],cfg['rank'])==done['adapter_targets'],'LORA_TARGETS');head=T.Head(5*model.config.hidden_size+len(saved['feature_names']));T.restore(model,head,load_file(str(ck/'best.safetensors')));model.float().eval().requires_grad_(False);head.float().eval().requires_grad_(False)
    for k in SCOPES:
        if k in out:continue
        probs=[[None]*len(q['gold']) for q in rows[k]];batches=T.batches(ds[k],a.batch,a.batch*512);st=time.perf_counter()
        with torch.inference_mode():
            for i,ix in enumerate(batches,1):
                b=T.collate(ds[k],ix,tok.pad_token_id,'cpu');z=head(T.features(model(input_ids=b[0],attention_mask=b[1]).last_hidden_state,b)).float().sigmoid().tolist()
                for (r,j),v in zip(b[-1],z):need(probs[r][j] is None,'DUP_SCORE');probs[r][j]=v
                if i==1 or i%10==0 or i==len(batches):emit('SCORE_PROGRESS',scope=k,batch=i,total_batches=len(batches),seconds=round(time.perf_counter()-st,2))
        record=dict(meta=meta,scope=k,probabilities=probs);out[k]=check(k,record);save(a.cache/(k+'.json'),record);emit('SCORE_SAVED',scope=k,rows=len(probs))
    return out

def join_scope(docs,orig,old,probs,token,modelmeta):
    """Strict join via pinned raw text, entity span and candidate order."""
    bytext={d['text']:d for d in orig};need(len(bytext)==len(orig),'DUP_TEXT')
    d=dict(nodes={},truth={},attrs={},owner={},queries={},local={},inputs={},model=modelmeta);seen=set();conf=defaultdict(dict)
    for doc in docs:
        text=doc['text'];need(text in bytext,'DOC_JOIN');raw=bytext[text];did=str(raw['id']);need(did not in seen and did in old['inputs'],'DOC_NOT_CLEAN_OR_DUP');seen.add(did);d['inputs'][did]={'id':did,'text':text}
        mentions={};attrs={}
        for e in raw['entities']:
            lab,a,b=e['label'],e['start'],e['end'];need(text[a:b]==e['text'],'SPAN_TEXT')
            if lab=='person':
                m=(did,a,b);need(old['truth'].get(m)==e['person_id'],'PERSON_GOLD');mentions[a,b]=m;d['truth'][m]=e['person_id'];d['nodes'][m]=R.norm_name(text[a:b])
            else:
                v=(did,lab,a,b);attrs[lab,a,b]=v;d['attrs'][v]=(lab,token(None,lab,text[a:b])[0]);d['owner'][v]=e['person_id']
        canon=None;used=set()
        for q in doc['rows']:
            i=q['index'];need(i not in d['queries'],'ROW_DUP');ms=[mentions[tuple(p['p'])] for p in q['pairs']];need(len(set(ms))==len(ms) and set(ms)==set(mentions.values()),'MENTION_SET');need(len({tuple(p['v']) for p in q['pairs']})==1,'ATTR_SPAN');v=attrs[q['label'],*q['pairs'][0]['v']];need(v not in used,'ATTR_DUP');used.add(v);need([d['truth'][m]==d['owner'][v] for m in ms]==q['gold'],'OWNER_PARITY')
            gs=tuple(sorted(tuple(sorted(ms[j] for j in g)) for g in q['groups']));need(canon is None or gs==canon,'GROUP_PARITY');canon=gs
            j,s,gap=A.candidate(q,np.asarray([max(probs[i][k] for k in g) for g in q['groups']]));sel=tuple(ms[k] for k in q['groups'][j]) if j>=0 else ();d['queries'][i]=dict(v=v,selected=sel,score=s,gap=gap)
        need(used==set(attrs.values()) and canon is not None,'ATTR_COVERAGE');d['local'].update({min(g):set(g) for g in canon})
    need(set(d['queries'])==set(range(len(probs))) and set(R.index_groups(d['local']))==set(d['truth']),'COVERAGE')
    nodes={m:copy.deepcopy(old['nodes'][m]) for m in d['truth']}
    return d,{'nodes':nodes,'truth':d['truth']}

def relation_conf(d,links):
    c=defaultdict(dict)
    for q in d['queries'].values():
        v=q['v'];val=d['attrs'][v]
        for m in links.get(v,()):
            # Multiple mentions of same value: keep largest observed probability.
            z=(q['score'],q['gap']);c[m][val]=max(c[m].get(val,(-1.,-1.)),z)
    return c

def confidence_features(c,a,b):
    x,y=c.get(a,{}),c.get(b,{});f={}
    for i,fn in enumerate((min,max)):
        f['re_count_'+str(i)]=fn(len(x),len(y));f['re_score_'+str(i)]=fn(max((z[0] for z in x.values()),default=0.),max((z[0] for z in y.values()),default=0.))
    for lab in E.LABELS:
        same=[v for v in x.keys()&y.keys() if v[0]==lab];f['re_shared_score_'+lab]=max((min(x[v][0],y[v][0]) for v in same),default=0.);f['re_shared_gap_'+lab]=max((min(x[v][1],y[v][1]) for v in same),default=0.)
    return f

def design(d,old,suffix,mode):
    if mode=='legacy':
        n=copy.deepcopy(old['nodes']);E.local_features(n,suffix);pairs=sorted(E.candidates(n,suffix)[2]);fs=E.features(n,pairs,suffix)
    else:n,pairs,fs=D.modified_nodes(old,d,R.proposals(d,'p95'),R.proposals(d,'best_f1'),suffix,'replace')
    features=[dict(f[2]) for f in fs]
    if mode=='confidence':
        c=relation_conf(d,R.proposals(d,'best_f1'))
        for (a,b),f in zip(pairs,features):f.update(confidence_features(c,a,b))
    return n,pairs,features

def fit_model(features,y,kind):
    need(set(y)=={0,1},'BOTH_TRAIN_CLASSES_REQUIRED');vec=DictVectorizer(sparse=False);X=vec.fit_transform(features)
    clf=LogisticRegression(C=1,max_iter=2000,random_state=9123) if kind=='LR' else HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=15,min_samples_leaf=20,l2_regularization=2,early_stopping=False,random_state=9123)
    clf.fit(X,y);return vec,clf

def scores_for(model,design):
    _,p,f=design;v,m=model;return dict(zip(p,map(float,m.predict_proba(v.transform(f))[:,1])))

def eval_at(d,n,sc,t):
    g=E.cluster(n,sc,t,True);r=R.registry_metrics(d,g,R.proposals(d,'best_f1'));r['threshold']=t;r['pair_only']=E.pair_score(d['truth'],{p for p,z in sc.items() if z>=t})['cross_doc'];return r

def select(d,n,sc):
    trials=[]
    for t in GRID:
        g=E.cluster(n,sc,t,True);m=E.pair_score(d['truth'],E.pairs_for(g))['cross_doc'];trials.append(dict(threshold=t,**m))
    opts={'best_f1':max(trials,key=lambda m:(m['f1'] or 0,m['precision'] or 0,m['threshold']))}
    for target in (.95,.99):
        valid=[m for m in trials if m['precision'] is not None and m['precision']>=target and m['tp']>0];opts['p'+str(round(target*100))]=max(valid,key=lambda m:(m['recall'],m['precision'],m['threshold'])) if valid else None
    return opts,trials

def self_test():
    D.self_test();f=[{'a':float(i%2),'b':1.} for i in range(100)];y=[i%2 for i in range(100)]
    for k in ('LR','GB'):
        v,m=fit_model(f,y,k);need(m.predict_proba(v.transform(f)).shape==(100,2),'FIT_TEST')
    a=('a',0,1);b=('b',0,1);x=('phone_number','opaque');z=confidence_features({a:{x:(.9,.4)},b:{x:(.8,.2)}},a,b);need(z['re_shared_score_phone_number']==.8 and z['re_shared_gap_phone_number']==.2,'CONF_TEST');emit('SELF_TEST',passed=True)

def main(a):
    self_test()
    if a.self_test:return
    start=time.perf_counter();need(sha(a.data)==SHA,'DATA_HASH');p=json.loads(a.data.read_text());need(p['source_revision']==E.REV,'SOURCE_REV');man,rows,models=A.load(a.scores);model=models[R.MODEL];need(man['data_sha256']==SHA and model['checkpoint_sha256']==CK,'EPR17_PARITY')
    for k,c in zip(SCOPES,COUNTS):need(sum(len(d['rows']) for d in p['sets'][k])==c,'ROW_COUNT')
    # Preflight pinned source before expensive scoring.
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    old={s:E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,s=='synth2') for s in ('synth2','synth3')};orig={s:E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]) for s in old};emit('SOURCE_OK')
    probs=score_all(a,p,model);data={};base={};splits={};drift={}
    for k in SCOPES:
        s='synth3' if k=='synth3_original' else 'synth2';data[k],base[k]=join_scope(p['sets'][k],orig[s],old[s],probs[k],token,model);d=data[k]
        splits[k]=dict(docs=len(d['inputs']),mentions=len(d['truth']),persons=len(set(d['truth'].values())),attributes=len(d['attrs']),ownership=R.own_score(d,R.proposals(d,'best_f1')));emit('SCOPE',scope=k,**splits[k])
        if k in model['scopes']:
            gpu=model['scopes'][k]['probabilities'];errs=[abs(x-y) for r,s in zip(probs[k],gpu) for x,y in zip(r,s)];drift[k]=dict(max_abs=max(errs),mean_abs=float(np.mean(errs)))
    tr,va,te=SCOPES;need(not(set(data[tr]['inputs'])&set(data[va]['inputs'])),'DOC_SPLIT_LEAK');need(not((set(data[tr]['truth'].values())|set(data[tr]['owner'].values()))&(set(data[va]['truth'].values())|set(data[va]['owner'].values()))),'PID_SPLIT_LEAK');emit('SPLIT_OK',cpu_gpu_drift=drift)
    if a.score_only:return
    result=dict(development_only=True,gold_spans=True,checkpoint_sha256=CK,data_sha256=SHA,split=splits,cpu_gpu_score_drift=drift,training_relation_scores_in_sample=True,results={})
    for mode in ('legacy','replace','confidence'):
        designs={k:design(data[k],base[k],suffix,mode) for k in SCOPES};y=[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]]
        for kind in (('LR',) if mode=='legacy' else ('LR','GB')):
            name=mode+'_'+kind;fit=fit_model(designs[tr][2],y,kind);vs=scores_for(fit,designs[va]);opts,trials=select(data[va],designs[va][0],vs);ts=scores_for(fit,designs[te]);r=dict(train_pairs=len(y),train_positive=sum(y),features=len(fit[0].feature_names_),validation_grid=trials,selected=opts,candidate_coverage=E.pair_score(data[te]['truth'],set(designs[te][1]))['cross_doc'],evaluation={})
            for policy,t in [('fixed_05',.5)]+[(key,v['threshold']) for key,v in opts.items() if v is not None]:
                metric=eval_at(data[te],designs[te][0],ts,t);r['evaluation'][policy]=metric;emit('RESULT',model=name,policy=policy,identity=metric['identity']['cross_doc'],dictionary=metric['dictionary'],propagation=metric['cross_doc_new_attribute'],mixed_clusters=metric['clusters']['mixed_clusters'])
            result['results'][name]=r
    result.update(seconds=time.perf_counter()-start,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False);save(a.out,result);emit('COMPLETE',output=str(a.out),seconds=result['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data',type=Path);p.add_argument('--scores',type=Path);p.add_argument('--checkpoint',type=Path);p.add_argument('--cache',type=Path);p.add_argument('--out',type=Path);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--allow-download',action='store_true');p.add_argument('--score-only',action='store_true');p.add_argument('--eval-only',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
