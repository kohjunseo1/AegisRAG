#!/usr/bin/env python3
"""EPR7: complementary errors, mention disagreement and top-k owner candidate oracle.
Diagnostic only. Requires EPR3/4/5/6 scripts beside this file. No raw logs or model writes.
"""
import argparse, sys, time, json
import numpy as np
from collections import Counter
from itertools import combinations
from pathlib import Path
import benchmark_epr3_matching as b
import benchmark_epr4_ownership as o
import benchmark_epr5_context as c
import benchmark_epr6_ranking as r

POLICIES = [('nearest_before',None,False,None),('O4_explicit',None,False,None),
            ('context_best','context',True,0),('context_p99','context',True,1),
            ('gb_best','gb',False,0),('rank_aug_best','rank_context_aug',False,0),
            ('rank_aug_p99','rank_context_aug',False,1),
            ('context_near','context_near_agree',True,0),('unanimous','unanimous',True,0)]

def json_scalar(value):
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def emit(tag, **data):
    # Keep the original log schema, converting NumPy scalar counters only.
    print(tag, json.dumps(data, ensure_ascii=False, sort_keys=True,
                          default=json_scalar, allow_nan=False), flush=True)


def predictions(rows, scores, policies):
    out={}
    for name,mode,hybrid,ix in POLICIES:
        if name=='nearest_before':out[name]=[c.nearest(q,True) for q in rows]
        elif name=='O4_explicit':out[name]=[q['explicit'] for q in rows]
        else:
            opt=policies[mode,hybrid][ix]
            if opt is None: continue
            t,m,_=opt;out[name]=r.prediction(rows,scores,mode,t,m,hybrid)
    return out

def correct(q,p):return p is not None and q['gold'][p]

def summary(rows,preds):
    n=len(rows);b.need(all(len(x)==n for x in preds.values()),'PRED_LENGTH')
    visible=sum(any(q['gold']) for q in rows)
    union=sum(any(correct(q,p[i]) for p in preds.values()) for i,q in enumerate(rows))
    return dict(total=n,visible=visible,oracle_correct=union,oracle_recall_all=union/n if n else None,
                oracle_recall_visible=union/visible if visible else None,
                all_miss_visible=visible-union)

def contrast(rows,a,z):
    t=Counter()
    for q,x,y in zip(rows,a,z):
        cx,cy=correct(q,x),correct(q,y)
        t['both_correct']+=cx and cy;t['a_only_correct']+=cx and not cy;t['b_only_correct']+=cy and not cx
        t['neither_correct']+=not cx and not cy
        t['both_correct_different_mentions']+=cx and cy and x!=y
        t['same_wrong_mention']+=x is not None and x==y and not cx
        t['both_wrong_different_mentions']+=x is not None and y is not None and x!=y and not cx and not cy
        t['b_correct_a_abstains']+=cy and x is None;t['b_wrong_a_abstains']+=y is not None and not cy and x is None
    return dict(t)

def topk(rows,scores,is_rank):
    b.need(len(rows)==len(scores),'TOPK_ROW_COUNT');t=Counter(total=len(rows));
    for q,s in zip(rows,scores):
        n=len(q['gold']);b.need(len(s)==n+int(is_rank),'SCORE_LENGTH')
        t['visible']+=any(q['gold']);t['absent']+=not any(q['gold']);
        if is_rank and n:
            t['none_top_on_absent']+=not any(q['gold']) and s[-1]>max(s[:-1]);t['none_top_on_visible']+=any(q['gold']) and s[-1]>max(s[:-1])
        ix=sorted(range(n),key=lambda i:(-s[i],i))
        for k in (1,2,3):t[f'top{k}_has_gold']+=any(q['gold'][i] for i in ix[:k])
    return dict(t)

def audit(scope,rows,scores,policies):
    preds=predictions(rows,scores,policies)
    emit('EPR7_ORACLE',scope=scope,**summary(rows,preds))
    for lab in sorted({q['label'] for q in rows}):
        ix=[i for i,q in enumerate(rows) if q['label']==lab]
        emit('EPR7_ORACLE_LABEL',scope=scope,label=lab,**summary([rows[i] for i in ix],{k:[p[i] for i in ix] for k,p in preds.items()}))
    for a,z in combinations(preds,2):
        emit('EPR7_PAIR',scope=scope,a=a,b=z,**contrast(rows,preds[a],preds[z]))
    for mode,s in scores.items():emit('EPR7_TOPK',scope=scope,mode=mode,**topk(rows,s,mode.startswith('rank_')))
    # Is the owner visible, and how many distinct *gold-correct mentions* exist? Diagnostic only.
    groups=Counter((min(5,len(q['gold'])),min(5,sum(q['gold']))) for q in rows)
    emit('EPR7_MENTION_COUNTS',scope=scope,counts=[{'mentions_capped5':k[0],'correct_mentions_capped5':k[1],'attrs':v} for k,v in sorted(groups.items())])
    for name,p in preds.items():
        m,_=o.metric(rows,p);emit('EPR7_PARITY',scope=scope,mode=name,metrics=m,absent_wrong=sum(x is not None and not any(q['gold']) for q,x in zip(rows,p)))

def selftest():
    rows=[{'gold':[True,True,False]},{'gold':[False,True]},{'gold':[False]}]
    a=[0,None,0];z=[1,1,None]
    assert summary(rows,{'a':a,'z':z})['oracle_correct']==2
    k=contrast(rows,a,z);assert k['both_correct_different_mentions']==1 and k['b_correct_a_abstains']==1
    t=topk(rows,[[.2,.3,.4,.1],[.5,.4,.1],[.1,.9]],True)
    assert t['top1_has_gold']==0 and t['top2_has_gold']==2 and t['none_top_on_absent']==1
    # Regression: real rank_scores returns NumPy float64 elements, and
    # Counter additions with numpy.bool_ produce numpy.int64.
    import contextlib, io
    arr=[np.asarray(x,dtype=np.float64) for x in [[.2,.3,.4,.1],[.5,.4,.1],[.1,.9]]]
    nt=topk(rows,arr,True)
    assert nt==t
    buf=io.StringIO()
    with contextlib.redirect_stdout(buf):
        emit('EPR7_TOPK',**nt)
        emit('EPR7_SCALARS',i=np.int64(7),flag=np.bool_(True),f=np.float64(.5))
    lines=buf.getvalue().splitlines()
    assert json.loads(lines[0].split(' ',1)[1])==t
    assert json.loads(lines[1].split(' ',1)[1])=={'i':7,'flag':True,'f':.5}
    emit('EPR7_SELF_TEST',passed=True,numpy_json_regression=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    t=time.perf_counter();own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4)
    emit('EPR7_START',scope='gold-span development diagnostics',oracle='not deployable; gold used for scoring only',raw_logs=False)
    with threadpool_limits(limits=4):
        d=b.prepare('synth2',a.root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        o.features=c.lexical_features;ds=o.prepare('synth2',a.root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val)
        b.need(not tp&vp and not set(train)&set(val) and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        st=r.structural(rtr);models={'gb':o.fit(st,'GB_evidence'),'context':c.fit(rtr,'context_only'),'rank_context_aug':r.fit_rank(rtr,True,True)}
        s=r.score_all(rva,models);policies={}
        for _,mode,hybrid,_ in POLICIES:
            if mode is not None and (mode,hybrid) not in policies:policies[mode,hybrid]=r.tune(rva,s,mode,hybrid)
        audit('synth2_validation',rva,s,policies)
        for clean in (True,False):
            ds=o.prepare('synth3',a.root,own,make_hmac_token,refine,clean);rows=o.flatten(ds);audit('synth3_clean' if clean else 'synth3_original',rows,r.score_all(rows,models),policies)
    emit('EPR7_COMPLETE',seconds=time.perf_counter()-t,holdout2_accessed=False,db_writes=False,external_model_calls=False,detector_inference=False)

if __name__=='__main__':main()
