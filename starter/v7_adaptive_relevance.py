"""Development-only relevance estimation. No identity or disclosure authorization."""
import math
from collections import Counter
import numpy as np

def features(base, ds, kl, req, ns, exact, rs, route, direct, group, ps, ms, has_text):
    def frac(d,sets): return sum(d in s for s in sets)/len(sets) if sets else 0.
    def margin(d,s): return s.get(d,0.)-max(s.values()) if s else 0.
    out={}
    for i,d in enumerate(base):
        out[d]=[ds[d], margin(d,ds), math.log1p(max(0,kl.get(d,0))), ps.get(d,0.), ms.get(d,0.), margin(d,ps), margin(d,ms), 1/(i+1), float(has_text), *[float(route==r) for r in ('name','mixed','identifier','address','semantic')], *[float(bool(s)) for s in (req,ns,rs)], frac(d,req),frac(d,ns),frac(d,exact),frac(d,rs),float(direct.get(d,0)),float(group.get(d,0))]
    return out

def crossfit(rows,gold,with_evidence):
    from sklearn.model_selection import KFold
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    ids=sorted(gold);pred={q:{} for q in ids}
    for train,test in KFold(n_splits=5,shuffle=True,random_state=9123).split(ids):
        def subset(ix):
            return [(ids[i],d,v if with_evidence else v[:-2]) for i in ix for d,v in rows.get(ids[i],{}).items()]
        a,b=subset(train),subset(test)
        if not b:continue
        x=np.asarray([v for q,d,v in a]);y=np.asarray([int(d in gold[q]) for q,d,v in a]);assert len(set(y))==2
        model=make_pipeline(StandardScaler(),LogisticRegression(C=1.,max_iter=1000,random_state=9123));model.fit(x,y)
        p=model.predict_proba(np.asarray([v for q,d,v in b]))[:,1]
        for (q,d,_),s in zip(b,p):pred[q][d]=float(s)
    assert all(set(pred[q])==set(rows.get(q,{})) for q in ids)
    return pred

def select(rank, scores, threshold, cap=None):
    kept=[d for d in rank if scores.get(d,-1.)>=threshold]
    return kept if cap is None else kept[:cap]

def variable_metrics(ranks,gold,confusable):
    tp=fp=fn=conf=complete=hit=0;macro=0.;sizes=[];empty=0;wrong_only=0;missed=0
    for q,rel in gold.items():
        rank=ranks.get(q,[]);s=set(rank);assert len(s)==len(rank);n=len(s&rel);tp+=n;fp+=len(s-rel);fn+=len(rel-s);conf+=len(s&confusable.get(q,set()));hit+=bool(n);complete+=bool(rel) and rel<=s;macro+=n/len(rel) if rel else 0.;sizes.append(len(s));empty+=not s;wrong_only+=bool(s) and not n;missed+=bool(rel) and not s
    n=len(gold);p=tp/(tp+fp) if tp+fp else None;r=tp/(tp+fn) if tp+fn else None
    return dict(tp=tp,fp=fp,fn=fn,precision=p,micro_recall=r,f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,macro_recall=macro/n,hit=hit/n,complete=complete,confusable=conf,mean_k=sum(sizes)/n,max_k=max(sizes),empty=empty,empty_with_gold=missed,returned_without_relevant=wrong_only)

def evaluate(rows,gold,confusable,ranks):
    probs={k:crossfit(rows,gold,e) for k,e in [('LR_NO_EVIDENCE',False),('LR_EVIDENCE',True)]}
    fixed={k:v for k,v in ranks.items() if k in ('RR0_DB','RR2_DB','RR4_DB','RR2_FULL_CE','RR4_FULL_CE')}
    for k,p in probs.items():fixed[k]={q:sorted(s,key=lambda d:(-s[d],d)) for q,s in p.items()}
    variable={}
    for k,rr in fixed.items():
        for cap in (3,5,10,20,40):variable[f'{k}_K{cap}']=variable_metrics({q:r[:cap] for q,r in rr.items()},gold,confusable)
    for k,p in probs.items():
        for threshold in (.1,.2,.3,.4,.5,.6,.7,.8,.9,.95):
            for cap in (None,20,40):
                for rank_name,rr in [('score',fixed[k]),('RR2',fixed['RR2_DB'])]:
                    name=f'{k}_{rank_name}_T{threshold:g}_CAP{cap or "all"}'
                    variable[name]=variable_metrics({q:select(rr[q],p[q],threshold,cap) for q in gold},gold,confusable)
    return fixed,variable

def self_test():
    assert select(['b','a','c'],{'a':.8,'b':.3,'c':.9},.5)==['a','c']
    assert select(['a'],{'a':.2},.5)==[]
    m=variable_metrics({'q':['a','b'],'r':[]},{'q':{'a','c'},'r':{'d'}},{'q':{'b'}});assert (m['tp'],m['fp'],m['fn'],m['empty'],m['confusable'])==(1,1,2,1,1)
    rows={f'Q{i}':{'a':[1.,0.,0.],'b':[0.,0.,0.]} for i in range(10)};gold={q:{'a'} for q in rows};p=crossfit(rows,gold,True);assert all(s['a']>s['b'] for s in p.values())
    print('V7_ADAPTIVE_SELF_TEST_PASS',flush=True)
