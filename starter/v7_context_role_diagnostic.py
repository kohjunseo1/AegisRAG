"""Diagnose hidden-role signal, compare target-direction features, and calibrate
abstention on document-disjoint Synth2 only. Synth3/A187 never tune thresholds.
All role labels are weak observations, not verified role truth. No serving change.
"""
import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
import hashlib
import time
import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.metrics import balanced_accuracy_score, f1_score, roc_auc_score
from sklearn.model_selection import GroupShuffleSplit
from .v7_context_role_eval import read,examples,prediction,ROLES

def inputs(rows,mode):
    if mode=='whole':return [r[1] for r in rows]
    sides=[r[1].split(' [TARGET] ',1) for r in rows]
    return np.asarray([[x,y,x[-48:],y[:48]] for x,y in sides],dtype=object)

def model_for(mode):
    def tf():return TfidfVectorizer(analyzer='char',ngram_range=(2,5),min_df=2,sublinear_tf=True)
    vec=tf() if mode=='whole' else ColumnTransformer([(k,tf(),i) for i,k in enumerate(('left','right','near_left','near_right'))])
    return make_pipeline(vec,LogisticRegression(C=1.,max_iter=1000,class_weight='balanced',random_state=9123))

def lower(k,n):
    if not n:return 0.
    p=k/n;z=1.96
    return (p+z*z/(2*n)-z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/(1+z*z/n)

def thresholds(rows,pred):
    out={}
    for role in ROLES:
        pairs=sorted(((p,y==role) for (_,_,y),(r,p) in zip(rows,pred) if y in ROLES and r==role),reverse=True)
        best=None;k=0
        for i,(p,ok) in enumerate(pairs,1):
            k+=ok
            if i<len(pairs) and pairs[i][0]==p:continue
            if i>=35 and lower(k,i)>=.90:best=p
        out[role]=best
    return out

def accepted(role,p,limits):
    t=limits[role];return t is not None and p>=t

def raw_metrics(rows,pred):
    ys=[];rs=[];ps=[]
    for (_,_,y),(r,p) in zip(rows,pred):
        if y not in ROLES:continue
        ys.append(y);rs.append(r);ps.append(p if r=='staff' else 1-p)
    return dict(n=len(ys),balanced_accuracy=float(balanced_accuracy_score(ys,rs)),macro_f1=float(f1_score(ys,rs,labels=list(ROLES),average='macro',zero_division=0)),auc=float(roc_auc_score([y=='staff' for y in ys],ps)) if len(set(ys))==2 else None,max_probability=max((p for r,p in pred),default=None),probability_quantiles=np.quantile([p for r,p in pred],[0,.25,.5,.75,.9,1]).tolist())

def selective(rows,pred,limits):
    c=Counter();by={r:Counter() for r in ROLES};unknown=Counter()
    for (_,_,y),(r,p) in zip(rows,pred):
        chosen=r if accepted(r,p,limits) else None
        if y not in ROLES:
            if chosen:unknown[chosen]+=1
            continue
        c['labelled']+=1;c['accepted']+=chosen is not None
        c['correct']+=chosen==y;c['wrong']+=chosen is not None and chosen!=y
        for role in ROLES:
            by[role]['tp']+=chosen==role and y==role
            by[role]['fp']+=chosen==role and y!=role
            by[role]['fn']+=chosen!=role and y==role
    def scores(v):
        tp,fp,fn=(v[k] for k in ('tp','fp','fn'))
        return dict(v,precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None,
                    f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)
    return dict(c,coverage=c['accepted']/c['labelled'] if c['labelled'] else None,
                accepted_accuracy=c['correct']/c['accepted'] if c['accepted'] else None,
                per_role={k:scores(v) for k,v in by.items()},unknown_predictions=dict(unknown))

def keep_doc(mentions,desired,limits):
    # Only change a cached candidate if all target mentions support exclusion,
    # with at least one formerly unobserved mention supplying the ML signal.
    opp='staff' if desired=='customer' else 'customer'
    if not mentions or not any(obs is None for obs,r,p in mentions):return True
    return not all(obs==opp or (obs is None and r==opp and accepted(r,p,limits)) for obs,r,p in mentions)

def self_test():
    rows=[((str(i),0,1),('신청 요청 [TARGET] 접수' if i%2==0 else '승인 검토 [TARGET] 처리'),ROLES[i%2]) for i in range(100)]
    for mode in ('whole','directional'):
        m=model_for(mode);m.fit(inputs(rows,mode),[r[2] for r in rows]);pred=prediction(m,inputs(rows,mode))
        assert raw_metrics(rows,pred)['macro_f1']==1
    assert thresholds(rows,[(r[2],.8) for r in rows])==dict(customer=.8,staff=.8)
    assert thresholds(rows,[(ROLES[0],.8) for r in rows])==dict(customer=None,staff=None)
    assert not accepted('staff',.99,{'staff':None})
    lim=dict(customer=.8,staff=.8)
    assert not keep_doc([(None,'staff',.9)],'customer',lim)
    assert keep_doc([('customer','staff',.99),(None,'staff',.99)],'customer',lim)
    assert keep_doc([(None,'staff',.7)],'customer',lim)
    assert selective(rows,[(r[2],.8) for r in rows],lim)['accepted_accuracy']==1
    print('V7_CONTEXT_ROLE_DIAGNOSTIC_SELF_TEST_PASS',flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    root=Path.home()/'aegis_private_audit/external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47'
    p.add_argument('--synth2',type=Path,default=root/'synth2/synth2_labeled.jsonl')
    p.add_argument('--synth3',type=Path,default=root/'synth3/synth3_labeled.jsonl')
    p.add_argument('--report',type=Path,default=Path.home()/'aegis_private_audit/e2e_runtime/role_rank_1796207875161615000.json')
    p.add_argument('--synthetic-only',action='store_true')
    p.add_argument('--self-test',action='store_true')
    a=p.parse_args();self_test()
    if a.self_test:return
    start=time.perf_counter()
    if hashlib.sha256(a.synth2.read_bytes()).hexdigest()!='f10155ee51be45fbba63de6e0f22c3b00d2b06b6371f1de0f5308bd44fe5c14d' or hashlib.sha256(a.synth3.read_bytes()).hexdigest()!='0c24c9b9af0e712508b2121ca5174f12676f054dbd04e6e2181c6d595e8bc3e2':
        raise RuntimeError('SYNTH_SOURCE_HASH')
    tr=[r for r in examples(read(a.synth2)) if r[2] in ROLES];te=list(examples(read(a.synth3)))
    test_contexts={r[1] for r in te}
    tr=[r for r in tr if r[1] not in test_contexts]
    it,iv=next(GroupShuffleSplit(n_splits=1,test_size=.25,random_state=9123).split(tr,groups=[r[0][0] for r in tr]))
    val=[tr[i] for i in iv];vc={r[1] for r in val}
    train=[tr[i] for i in it if tr[i][1] not in vc]
    assert not {r[0][0] for r in train}&{r[0][0] for r in val}
    assert set(r[2] for r in train)==set(r[2] for r in val)==set(ROLES)
    results={};models={}
    # Original full-training model is diagnostic only; never tune on test.
    m=model_for('whole');m.fit(inputs(tr,'whole'),[r[2] for r in tr])
    pred=prediction(m,inputs(te,'whole'))
    results['original_full_train']=dict(synth3_raw=raw_metrics(te,pred),
                synth3_fixed_09=selective(te,pred,dict.fromkeys(ROLES,.9)))
    for mode in ('whole','directional'):
        m=model_for(mode);m.fit(inputs(train,mode),[r[2] for r in train])
        vp=prediction(m,inputs(val,mode));lim=thresholds(val,vp)
        pred=prediction(m,inputs(te,mode))
        results[mode]=dict(thresholds=lim,calibration_raw=raw_metrics(val,vp),
               calibration_selective=selective(val,vp,lim),synth3_raw=raw_metrics(te,pred),
               synth3_selective=selective(te,pred,lim))
        models[mode]=(m,lim)
    out=dict(train_labels=dict(Counter(r[2] for r in train)),calibration_labels=dict(Counter(r[2] for r in val)),
        scope='weak_role_labels_document_disjoint_calibration_not_natural_unknown_truth',
        calibration_rule='max coverage per predicted class with >=35 examples and Wilson lower score >=0.90; heuristic not guarantee',
        results=results,db_writes=False,external_calls=0,serving_changed=False,independent_test=False)
    print('V7_CONTEXT_ROLE_DIAGNOSTIC_SYNTH_RESULT',json.dumps(out,ensure_ascii=False),flush=True)
    if a.synthetic_only:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    from .v7_conversation import known_subjects,person_request_scope
    from .v7_mention_binding_eval import score
    documents=E.EVAL/'holdout_labeled.jsonl'
    E.require(E.sha(documents)==E.DOC_SHA,'SOURCE_HASH')
    rows,key,ready=read_detected(documents);aa=list(examples(rows))
    names={}
    for d,t,es in rows:
        for e in es:
            if e['label']=='person':
                s,b=e['start'],e['end'];names[d,s,b]=make_hmac_token(key,'person',t[s:b])[1]
    report=json.loads(a.report.read_text())
    E.require(report['schema']=='v7_role_rank_eval_v1' and report['prepared']==report['evaluated'],'CACHE_SCHEMA')
    baseline=report['ranks']['compatible_role_LR'];queries={}
    for r in E.jsonl(E.EVAL/'holdout_retrieval_queries.jsonl'):
        q=r['qid']
        if q not in baseline:continue
        t=next(r[k] for k in ('query','question','text') if isinstance(r.get(k),str))
        ns=known_subjects(t,set(names.values()));E.require(len(ns)==1,'NAME_DRIFT')
        name=next(iter(ns));role,_=person_request_scope([t],[name])
        E.require(bool(role),'ROLE_DRIFT');queries[q]=(name,role)
    E.require(set(queries)==set(baseline),'COHORT')
    candidates={}
    for mode,(m,lim) in models.items():
        ap=prediction(m,inputs(aa,mode));named=defaultdict(lambda:defaultdict(list))
        for (mention,_,obs),(pred,prob) in zip(aa,ap):named[names[mention]][mention[0]].append((obs,pred,prob))
        candidates[mode]={}
        for q,(name,role) in queries.items():
            by=named[name]
            E.require(set(baseline[q])<=set(ready) and all(by[d] for d in baseline[q]),'CACHE_SCOPE')
            candidates[mode][q]=[d for d in baseline[q] if keep_doc(by[d],role,lim)]
        results[mode].update(a187_raw=raw_metrics(aa,ap),a187_selective=selective(aa,ap,lim))
    gold={r['qid']:set(r['relevant_doc_ids']) for r in E.jsonl(E.EVAL/'holdout_retrieval_queries_gold.jsonl')}
    out['a187_relevance_proxy']={'cached_R2_LR':score(baseline,gold,set(ready))}
    for mode,cd in candidates.items():
        out['a187_relevance_proxy'][mode]=score(cd,gold,set(ready))
        out['a187_relevance_proxy'][mode]['removed_gold']=sum(len((set(baseline[q])-set(cd[q]))&gold[q]) for q in cd)
        out['a187_relevance_proxy'][mode]['removed_other']=sum(len((set(baseline[q])-set(cd[q]))-gold[q]) for q in cd)
    out['seconds']=round(time.perf_counter()-start,3)
    print('V7_CONTEXT_ROLE_DIAGNOSTIC_RESULT',json.dumps(out,ensure_ascii=False),flush=True)

if __name__=='__main__':main()
