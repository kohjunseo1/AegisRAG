#!/usr/bin/env python3
"""EPR6: groupwise owner ranking, explicit NONE, consensus. Gold-span diagnostic.
Requires EPR3/4/5 scripts beside this file. No model persistence or raw logs.
"""
import argparse, math, sys, time
from pathlib import Path
from collections import Counter
import numpy as np
from scipy.optimize import minimize
from sklearn.feature_extraction import DictVectorizer
import benchmark_epr3_matching as b
import benchmark_epr4_ownership as o
import benchmark_epr5_context as c


def structural(rows):
    return [dict(r,features=[(f,{k:v for k,v in g.items() if not k.startswith('lex:')}) for f,g in r['features']]) for r in rows]


def group_features(row, context):
    fs=row['features']; n=len(fs)
    ds=[f['distance_log'] for f,g in fs]; nearest=min(ds,default=0.)
    out=[]
    for f,g in fs:
        x=dict(g if context else {k:v for k,v in g.items() if not k.startswith('lex:')})
        x.update(candidate_bias=1.,candidate_count=math.log1p(n),distance_from_min=f['distance_log']-nearest,
                 distance_rank=sum(d<f['distance_log'] for d in ds)/max(1,n),
                 nearest_before=int(f['person_before'] and not any(h['person_before'] and h['distance_log']<f['distance_log'] for h,_ in fs)))
        out.append(x)
    out.append({'none_bias':1.,'none_count':math.log1p(n),'none_min_distance':nearest,
                'none_has_before':int(any(f['person_before'] for f,g in fs)),
                'none_has_explicit':int(any(g.get('o4_explicit',0) for f,g in fs)),
                'none_has_candidate':int(any(g.get('o4_candidate',0) for f,g in fs)),
                'none_label='+row['label']:1.})
    return out


def drop_positive(row):
    # Training-only simulated missing candidate. Original text/context is NOT edited.
    # Not equivalent to a real no-owner or organization/event attribute.
    ix=[i for i,y in enumerate(row['gold']) if not y]
    if not any(row['gold']) or not ix:return None
    return dict(row,gold=[False]*len(ix),features=[row['features'][i] for i in ix],
                explicit=ix.index(row['explicit']) if row['explicit'] in ix else None,
                wide=ix.index(row['wide']) if row['wide'] in ix else None)


def pack(rows,context,augment=False):
    fs=[]; ys=[]; sizes=[]; weights=[]; synthetic=0
    for r in rows:
        rr=[(r,1.)]; dr=drop_positive(r) if augment else None
        if dr is not None:rr.append((dr,.5));synthetic+=1
        for q,w in rr:
            f=group_features(q,context); y=list(q['gold'])+[not any(q['gold'])]
            b.need(len(f)==len(y) and any(y),'GROUP_TARGET')
            fs.extend(f);ys.extend(y);sizes.append(len(y));weights.append(w)
    return fs,np.array(ys,dtype=bool),np.array(sizes,dtype=int),np.array(weights),synthetic


def fit_rank(rows,context,augment):
    fs,y,sizes,weights,syn=pack(rows,context,augment)
    freq=Counter(k for f in fs for k in f if k.startswith('lex:'))
    fs=[{k:v for k,v in f.items() if not k.startswith('lex:') or freq[k]>=2} for f in fs]
    vec=DictVectorizer(); X=vec.fit_transform(fs).tocsr()
    starts=np.r_[0,np.cumsum(sizes)[:-1]]; W=weights.sum(); l2=.001
    def obj(w):
        z=np.asarray(X@w); mx=np.maximum.reduceat(z,starts); e=np.exp(z-np.repeat(mx,sizes)); den=np.add.reduceat(e,starts)
        # Stable marginal likelihood for multiple correct mentions.
        pz=np.where(y,z,-np.inf); pm=np.maximum.reduceat(pz,starts); pe=np.exp(pz-np.repeat(pm,sizes)); pn=np.add.reduceat(pe,starts)
        loss=np.dot(weights,mx+np.log(den)-pm-np.log(pn))/W+.5*l2*np.dot(w,w)
        grad=np.repeat(weights/W,sizes)*(e/np.repeat(den,sizes)-pe/np.repeat(pn,sizes))
        return float(loss),np.asarray(X.T@grad).ravel()+l2*w
    res=minimize(obj,np.zeros(X.shape[1]),jac=True,method='L-BFGS-B',options={'maxiter':300,'ftol':1e-9})
    b.need(np.isfinite(res.fun) and np.isfinite(res.x).all(),'RANK_NONFINITE')
    b.emit('EPR6_FIT',mode='rank_context' if context else 'rank_structure',augment=augment,groups=len(sizes),synthetic_none=syn,features=X.shape[1],converged=bool(res.success),iterations=int(res.nit),loss=float(res.fun))
    return context,vec,res.x


def rank_scores(rows,model):
    context,vec,w=model;fs=[];sizes=[]
    for r in rows:
        f=group_features(r,context);fs.extend(f);sizes.append(len(f))
    z=np.asarray(vec.transform(fs)@w);out=[];i=0
    for n in sizes:
        x=z[i:i+n];p=np.exp(x-x.max());out.append(list(p/p.sum()));i+=n
    return out


def rank_pick(s,t,margin):
    if len(s)<=1:return None
    ix=sorted(range(len(s)),key=lambda i:(-s[i],i));i,j=ix[:2]
    return i if i!=len(s)-1 and s[i]>s[j] and s[i]>=t and s[i]-s[j]>=margin else None


def binary_pick(s,t,margin):
    if not s:return None
    ix=sorted(range(len(s)),key=lambda i:(-s[i],i));i=ix[0]
    gap=s[i]-s[ix[1]] if len(ix)>1 else 1.
    return i if s[i]>=t and gap>=margin and gap>0 else None


def score_all(rows,models):
    out={}
    for k,m in models.items():
        if k.startswith('rank_'):out[k]=rank_scores(rows,m)
        elif k=='context':out[k]=c.scores(rows,m)
        else:out[k]=o.predict_scores(structural(rows),m)
    return out


def prediction(rows,scores,mode,t,margin,hybrid):
    out=[]
    for j,r in enumerate(rows):
        if hybrid and r['explicit'] is not None:out.append(r['explicit']);continue
        if mode.startswith('rank_'):p=rank_pick(scores[mode][j],t,margin)
        elif mode in ('context','gb','lr'):p=binary_pick(scores[mode][j],t,margin)
        else:
            ctx=binary_pick(scores['context'][j],t,margin);gb=binary_pick(scores['gb'][j],t,margin);near=c.nearest(r,True)
            if mode=='context_near_agree':p=ctx if ctx is not None and ctx==near else None
            elif mode=='context_gb_agree':p=ctx if ctx is not None and ctx==gb else None
            elif mode=='unanimous':p=ctx if ctx is not None and ctx==gb==near else None
            elif mode=='two_of_three':
                votes=Counter(x for x in (ctx,gb,near) if x is not None);p=next((k for k,v in votes.items() if v>=2),None)
            else:raise ValueError(mode)
        out.append(p)
    return out


MODES=('lr','gb','context','rank_structure','rank_structure_aug','rank_context','rank_context_aug','context_near_agree','context_gb_agree','unanimous','two_of_three')
GRID=(0,.3,.5,.65,.75,.85,.9,.95,.97,.99,.995,1.000001)
MARGINS=(0,.05,.15,.3)

def tune(rows,scores,mode,hybrid):
    opts=[]
    for t in GRID:
        for m in MARGINS:
            met,_=o.metric(rows,prediction(rows,scores,mode,t,m,hybrid));opts.append((t,m,met))
    best=max(opts,key=lambda x:(x[2]['f1_all'] or 0,x[2]['precision'] or 0,x[0],x[1]))
    ok=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2]['correct']>0]
    return best,max(ok,key=lambda x:(x[2]['recall_all'],x[2]['precision'],x[0],x[1])) if ok else None


def report(scope,mode,rows,p,**kw):
    m,by=o.metric(rows,p);absent=[(r,x) for r,x in zip(rows,p) if not any(r['gold'])]
    b.emit('EPR6_RESULT',scope=scope,mode=mode,metrics=m,by_label=by,owner_absent={'total':len(absent),'false_assignment':sum(x is not None for r,x in absent)},**kw)


def evaluate(scope,rows,models,policies):
    s=score_all(rows,models)
    for name,p in [('O4_explicit',[r['explicit'] for r in rows]),('O4_candidate',[r['wide'] for r in rows]),('nearest_before',[c.nearest(r,True) for r in rows])]:report(scope,name,rows,p)
    for (mode,hybrid),opts in policies.items():
        for name,opt in zip(('best_f1','p99'),opts):
            if opt is None:continue
            t,m,_=opt;report(scope,mode+'_'+name+('_explicit_first' if hybrid else ''),rows,prediction(rows,s,mode,t,m,hybrid),threshold=t,margin=m)


def selftest():
    def f(d):return ({'distance_log':d,'person_before':1},{'distance_log':d,'person_before':1,'lex:yes':float(d==0),'o4_explicit':0})
    r=dict(label='email',gold=[True,False,True],features=[f(0),f(4),f(0)],explicit=None,wide=None)
    d=drop_positive(r);assert d['gold']==[False] and len(d['features'])==1
    rows=[r]*25;model=fit_rank(rows,True,True);s=rank_scores([r,d],model)
    assert all(abs(sum(x)-1)<1e-9 for x in s) and s[0][0]>s[0][1] and s[1][-1]>s[1][0]
    assert rank_pick([.1,.2,.7],0,0) is None and rank_pick([.8,.1,.1],.5,.1)==0
    assert rank_pick([.45,.45,.1],0,0) is None
    assert binary_pick([.9,.9],0,0) is None
    b.emit('EPR6_SELF_TEST',passed=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    t=time.perf_counter();own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4)
    b.emit('EPR6_START',scope='ownership only; gold spans',transfer='seen synth3 development',augmentation='candidate dropout only, not real absent owner',no_raw_logs=True)
    with threadpool_limits(limits=4):
        d=b.prepare('synth2',a.root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        o.features=c.lexical_features;ds=o.prepare('synth2',a.root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val)
        b.need(not tp&vp and not set(train)&set(val) and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        b.emit('EPR6_PARTITION',train_docs=len(train),val_docs=len(val),train_attrs=len(rtr),val_attrs=len(rva))
        st=structural(rtr);models={'lr':o.fit(st,'LR_structure'),'gb':o.fit(st,'GB_evidence'),'context':c.fit(rtr,'context_only')}
        for context in (False,True):
            for aug in (False,True):models['rank_'+('context' if context else 'structure')+('_aug' if aug else '')]=fit_rank(rtr,context,aug)
        s=score_all(rva,models);policies={}
        for mode in MODES:
            for hybrid in (False,True):
                opts=tune(rva,s,mode,hybrid);policies[mode,hybrid]=opts;b.emit('EPR6_SELECTED',mode=mode,explicit_first=hybrid,best_f1=opts[0],p99=opts[1])
        evaluate('synth2_validation_whole_docs',rva,models,policies)
        stress=[x for r in rva if (x:=drop_positive(r)) is not None]
        if stress:
            # Frozen thresholds, synthetic missing-candidate stress only.
            ss=score_all(stress,models)
            for (mode,hybrid),opts in policies.items():
                for name,opt in zip(('best_f1','p99'),opts):
                    if opt is None:continue
                    th,ma,_=opt;pred=prediction(stress,ss,mode,th,ma,hybrid);b.emit('EPR6_DROPOUT_STRESS',mode=mode,explicit_first=hybrid,policy=name,total=len(stress),false_assignment=sum(x is not None for x in pred))
        for clean in (True,False):
            ds=o.prepare('synth3',a.root,own,make_hmac_token,refine,clean);evaluate('synth3_clean' if clean else 'synth3_original',o.flatten(ds),models,policies)
    b.emit('EPR6_COMPLETE',seconds=time.perf_counter()-t,db_writes=False,external_model_calls=False,detector_inference=False,holdout2_accessed=False,production_registry_written=False)

if __name__=='__main__':main()
