#!/usr/bin/env python3
"""EPR8: local mention grouping and group-aware ownership selection.
Gold spans; existing EPR3/4/5/6/7_fixed scripts required. No deployment.
Grouping is a conservative heuristic hypothesis, not a trained coreference model.
"""
import argparse, sys, time, unicodedata
from pathlib import Path
from collections import Counter, defaultdict
from itertools import combinations
import numpy as np
import benchmark_epr3_matching as b
import benchmark_epr4_ownership as o
import benchmark_epr5_context as c
import benchmark_epr6_ranking as r
import benchmark_epr7_diagnostics_fixed as d


def name_norm(s):
    return ''.join(unicodedata.normalize('NFKC',s).split())


def capture_features(text,rec,person,attr,role,strict,wide):
    f,g=c.lexical_features(text,rec,person,attr,role,strict,wide)
    # Sidecar metadata, explicitly removed before fitting/scoring.
    return f,g,((person['start'],person['end']),name_norm(text[person['start']:person['end']]),role,
                attr['token'] if attr['label']==b.RRN and strict else None)


def prepare(split,root,own,hmac,refine,clean):
    prev=o.features;o.features=capture_features
    try: docs=o.prepare(split,root,own,hmac,refine,clean)
    finally:o.features=prev
    for doc in docs.values():
        meta=None;rrns=defaultdict(set)
        for q in doc['rows']:
            side=[x[2] for x in q['features']];names=[x[:3] for x in side]
            if meta is None:meta=names
            b.need(meta==names,'EPR8_MENTION_ORDER')
            for i,x in enumerate(side):
                if x[3] is not None:rrns[i].add(x[3])
            q['features']=[x[:2] for x in q['features']]
        doc['meta']=meta or [];doc['rrns']=rrns
    return docs


def groups(meta,rrns,mode,suffix):
    # Complete-link compatibility; never use gold IDs. Ambiguous suffixes stay separate.
    n=len(meta); gs=[{i} for i in range(n)]
    def compatible(i,j):
        _,a,x=meta[i];_,z,y=meta[j]
        if b.known(x) and b.known(y) and x!=y:return False
        p,q=rrns.get(i,set()),rrns.get(j,set())
        return len(p)<=1 and len(q)<=1 and not(p and q and not p&q)
    def pair(i,j):
        a,x=meta[i][1:];z,y=meta[j][1:]
        return bool(a and a==z and compatible(i,j) and (mode!='exact_role' or (b.known(x) and x==y)))
    if mode=='singleton':return [[i] for i in range(n)]
    for i,j in combinations(range(n),2):
        if not pair(i,j):continue
        A=next(x for x in gs if i in x);B=next(x for x in gs if j in x)
        if A is not B and all(pair(u,v) for u in A for v in B):gs.remove(B);A.update(B)
    if mode=='unique_alias':
        # Only a shorter name with exactly one longer-name group candidate.
        # No alias chaining: propose using the exact groups, then check all cross pairs.
        snapshot=[set(g) for g in gs];proposals=[]
        for A in snapshot:
            a=meta[min(A)][1]
            options=[B for B in snapshot if A!=B and len(meta[min(B)][1])>len(a)
                     and suffix(a,meta[min(B)][1]) and all(compatible(i,j) for i in A for j in B)]
            if len(options)==1:proposals.append((min(A),min(options[0])))
        for i,j in sorted(proposals,key=lambda ij:(-len(meta[ij[1]][1]),ij)):
            A=next(x for x in gs if i in x);B=next(x for x in gs if j in x)
            if A is not B and all(compatible(u,v) and (meta[u][1]==meta[v][1] or suffix(meta[u][1],meta[v][1])) for u in A for v in B):gs.remove(A);B.update(A)
    return sorted([sorted(g) for g in gs],key=lambda x:x[0])

GROUP_MODES=('singleton','exact_role','exact_compatible','unique_alias')
POLICY_MODES=('context','gb','rank','context_near','context_gb','unanimous','two_of_three')


def build_groups(docs,mode,suffix):
    out=[];elapsed=0.
    for doc in docs.values():
        t=time.perf_counter();g=groups(doc['meta'],doc['rrns'],mode,suffix);elapsed+=time.perf_counter()-t
        for q in doc['rows']:
            b.need(sum(map(len,g))==len(q['gold']),'EPR8_GROUP_COUNT');out.append(g)
    return out,elapsed


def audit_groups(split,root,docs,mode,suffix):
    # Gold used only here, never in the grouping rule or inference features.
    gold=b.read(root/split/f'{split}_persons_gold.jsonl',b.HASHES[split][1]);pg={str(x['id']):{(e['start'],e['end']):e['person_id'] for e in x['persons']} for x in gold}
    tp=fp=fn=mixed=ng=0
    for did,doc in docs.items():
        ids=[pg[did][x[0]] for x in doc['meta']];gs=groups(doc['meta'],doc['rrns'],mode,suffix)
        pred={tuple(p) for g in gs for p in combinations(g,2)};truth={(i,j) for i,j in combinations(range(len(ids)),2) if ids[i]==ids[j]}
        tp+=len(pred&truth);fp+=len(pred-truth);fn+=len(truth-pred);mixed+=sum(len({ids[i] for i in g})>1 for g in gs);ng+=len(gs)
    return dict(tp=tp,fp=fp,fn=fn,precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None,f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,mixed_groups=mixed,groups=ng,docs_with_attributes=sum(bool(x['rows']) for x in docs.values()))


def group_pick(s,g,t,m,rank=False):
    if not g:return None
    v=[max(s[i] for i in a) for a in g]
    if rank:v.append(s[-1]) # preserve NONE; no sum inflation for repeated mentions
    return r.rank_pick(v,t,m) if rank else r.binary_pick(v,t,m)


def prediction(rows,scores,gs,mode,t,m,hybrid):
    out=[]
    for j,(q,g) in enumerate(zip(rows,gs)):
        lookup={i:k for k,a in enumerate(g) for i in a}
        if hybrid and q['explicit'] is not None:out.append(q['explicit']);continue
        def pick(k):return group_pick(scores[k][j],g,t,m,k=='rank_context_aug')
        near=lookup.get(c.nearest(q,True));ctx=pick('context') if mode not in ('gb','rank') else None
        if mode=='context':p=ctx
        elif mode=='gb':p=pick('gb')
        elif mode=='rank':p=pick('rank_context_aug')
        elif mode=='context_near':p=ctx if ctx is not None and ctx==near else None
        else:
            gb=pick('gb')
            if mode=='context_gb':p=ctx if ctx is not None and ctx==gb else None
            elif mode=='unanimous':p=ctx if ctx is not None and ctx==gb==near else None
            elif mode=='two_of_three':p=next((k for k,v in Counter(x for x in (ctx,gb,near) if x is not None).items() if v>=2),None)
            else:raise ValueError(mode)
        if p is None:out.append(None);continue
        k='gb' if mode=='gb' else 'rank_context_aug' if mode=='rank' else 'context'
        out.append(max(g[p],key=lambda i:(scores[k][j][i],-i)))
    return out


def safe_rows(rows,gs):
    # If selected group includes another identity, count it as wrong, even if representative is correct.
    out=[]
    for q,g in zip(rows,gs):
        truth=[False]*len(q['gold'])
        for a in g:
            for i in a:truth[i]=all(q['gold'][k] for k in a)
        # Preserve visible denominator separately through reporting below.
        out.append(dict(q,gold=truth))
    return out


def metrics(rows,safe,p):
    m,_=o.metric(rows,p);z,by=o.metric(safe,p)
    # all-attribute recall denominator unchanged. Restore true visibility for safe metrics.
    z['owner_mentioned']=m['owner_mentioned'];z['owner_not_mentioned']=m['owner_not_mentioned'];z['recall_owner_mentioned']=z.get('correct',0)/m['owner_mentioned'] if m['owner_mentioned'] else None
    return z,m,sum(x is not None and not any(q['gold']) for q,x in zip(rows,p))


def tune(rows,safe,scores,gs,mode,hybrid):
    opts=[]
    for t in r.GRID:
        for m in r.MARGINS:
            p=prediction(rows,scores,gs,mode,t,m,hybrid);z,_,_=metrics(rows,safe,p);opts.append((t,m,z))
    best=max(opts,key=lambda x:(x[2]['f1_all'] or 0,x[2]['precision'] or 0,x[0],x[1]));ok=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2].get('correct',0)>0]
    return best,max(ok,key=lambda x:(x[2]['recall_all'],x[2]['precision'],x[0],x[1])) if ok else None


def evaluate(scope,split,root,docs,suffix,models,policies=None):
    rows=o.flatten(docs);t=time.perf_counter();scores=r.score_all(rows,models);score_s=time.perf_counter()-t
    d.emit('EPR8_SCORE_TIME',scope=scope,seconds=score_s,attrs=len(rows),note='batch scoring three models; excludes feature preparation')
    selected={} if policies is None else policies
    for gm in GROUP_MODES:
        gs,elapsed=build_groups(docs,gm,suffix);safe=safe_rows(rows,gs)
        d.emit('EPR8_GROUP',scope=scope,mode=gm,group_seconds=elapsed,**audit_groups(split,root,docs,gm,suffix))
        for mode in POLICY_MODES:
            for hybrid in (False,True):
                key=(gm,mode,hybrid)
                if policies is None:selected[key]=tune(rows,safe,scores,gs,mode,hybrid)
                for tag,opt in zip(('best_f1','p99'),selected[key]):
                    if opt is None:continue
                    th,ma,_=opt;t0=time.perf_counter();p=prediction(rows,scores,gs,mode,th,ma,hybrid);secs=time.perf_counter()-t0
                    z,m,absent=metrics(rows,safe,p)
                    d.emit('EPR8_RESULT',scope=scope,group=gm,mode=mode,policy=tag,explicit_first=hybrid,threshold=th,margin=ma,metrics=z,representative_metrics=m,unsafe_group_selections=m.get('correct',0)-z.get('correct',0),absent_wrong=absent,selection_seconds=secs)
    return selected


def selftest():
    meta=[((0,3),'김민수','고객'),((9,11),'민수','고객'),((13,16),'김민수','직원')]
    sf=lambda a,z:len(a)!=len(z) and (a.endswith(z) or z.endswith(a))
    assert groups(meta,{},'unique_alias',sf)==[[0,1],[2]]
    assert groups(meta,{0:{'x'},1:{'y'}},'unique_alias',sf)==[[0],[1],[2]]
    assert groups([meta[0],meta[1],((13,16),'이민수','고객')],{},'unique_alias',sf)==[[0],[1],[2]]
    q={'label':'email','gold':[True,True,False],'explicit':None,'features':[({'person_before':1,'distance_log':x},{}) for x in (1,2,3)]}
    s={'context':[[.9,.8,.1]],'gb':[[.7,.95,.1]],'rank_context_aug':[[.4,.35,.1,.15]]}
    assert prediction([q],s,[[[0],[1],[2]]],'context_gb',.5,0,False)==[None]
    assert prediction([q],s,[[[0,1],[2]]],'context_gb',.5,.05,False)==[0]
    safe=safe_rows([q],[[[0,2],[1]]]);z,m,_=metrics([q],safe,[0]);assert z.get('wrong')==1 and m.get('correct')==1
    assert group_pick([.2,.2,.6],[[0,1]],0,0,True) is None
    d.emit('EPR8_SELF_TEST',passed=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    start=time.perf_counter();own=team_source(a.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,a.fetch_team4)
    d.emit('EPR8_START',scope='gold-span development; local grouping heuristic',raw_logs=False,transfer='seen synth3 development',gold='training/partition/evaluation only',aggregation='max; NONE unchanged')
    with threadpool_limits(limits=4):
        data=b.prepare('synth2',a.root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(data['truth'],data['pairs']);tp={data['truth'][m] for m in tr};vp={data['truth'][m] for m in va}
        t=time.perf_counter();ds=prepare('synth2',a.root,own,make_hmac_token,refine,True);d.emit('EPR8_PREP_TIME',scope='synth2_clean',seconds=time.perf_counter()-t,docs=len(ds))
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val)
        b.need(not tp&vp and not set(train)&set(val) and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        models={'gb':o.fit(r.structural(rtr),'GB_evidence'),'context':c.fit(rtr,'context_only'),'rank_context_aug':r.fit_rank(rtr,True,True)}
        policies=evaluate('synth2_validation','synth2',a.root,val,suffix,models)
        for clean in (True,False):
            scope='synth3_clean' if clean else 'synth3_original';t=time.perf_counter();ds=prepare('synth3',a.root,own,make_hmac_token,refine,clean);d.emit('EPR8_PREP_TIME',scope=scope,seconds=time.perf_counter()-t,docs=len(ds));evaluate(scope,'synth3',a.root,ds,suffix,models,policies)
    d.emit('EPR8_COMPLETE',seconds=time.perf_counter()-start,holdout2_accessed=False,db_writes=False,external_model_calls=False,detector_inference=False)

if __name__=='__main__':main()
