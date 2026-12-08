#!/usr/bin/env python3
"""A187-targeted DEVELOPMENT tuning, not a blind or production evaluation.
F2 and GB training unchanged. Select graph config by A187 dictionary scores only.
Gold never enters partition construction or owner predictions. Replay selected
config unchanged on Synth3; no Holdout2, database, or external model access.
"""
import argparse, math, os, json, re
from pathlib import Path
from collections import Counter, defaultdict
from itertools import combinations
from threadpoolctl import threadpool_limits
import benchmark_a187_scope as S
B,H,G,I,F,P,D,C,R,E = S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
need=R.need

# Intentionally small, explicit dev grid. No name, document or PID exceptions.
GRID=[(t,g,e) for t in (.35,.5,.65,.8) for g in ('rank','name','role','name_role') for e in ('screen','holder')]

def filtered_evidence(d,links,ev):
    evidence=I.evidence(d,links);amb=set(ev.amb);inv=defaultdict(set);loc=R.index_groups(d['local'])
    for m,vs in evidence.items():
        for v in vs:inv[v].add(loc[m])
    for v,ks in inv.items():
        if len({k[0] for k in ks})<len(ks) or any(not ev.compat(a,b) for a,b in combinations(ks,2)):amb.add(v)
    return {m:vs-amb for m,vs in evidence.items()}

def graph(n,sc,h,f,obs,t,guard,suffix):
    adj={};removed=Counter()
    for (a,b),s in sc.items():
        if H.compare(f[a],f[b],'rank')[1]:removed['rank']+=1;continue
        compatible=n[a]['name']==n[b]['name'] or suffix(n[a]['name'],n[b]['name'])
        if guard in ('name','name_role') and not compatible:removed['name']+=1;continue
        # Explicit staff/customer conflict is a heuristic (not a true identity proof).
        # Do not enforce it when a direct, unambiguous attribute match is observed.
        if guard in ('role','name_role') and H.compare(f[a],f[b],'role')[1] and not(obs.get(a,set())&obs.get(b,set())):
            removed['role']+=1;continue
        w=H.pair_weight(s,t,a,b,f,obs,'rank_guard',n)
        adj[a,b]=1/(1+math.exp(-w))
    g,diag=G.optimize(n,adj,h,{},.5,'logit',24,.75)
    diag['guard_removed']=dict(removed);return g,diag

def report(d,g,links,h):
    z=G.report(d,g,links,h);z['homonym']=R.registry_metrics(d,g,links)['homonym_cross_doc'];return z

def diagnostic(d,g,links,n,sc,f):
    # Gold-selected audit for diagnosis ONLY. No names, raw text, values, or IDs exported.
    loc=R.index_groups(g);ev=I.evidence(d,links);rows=[];bygroup=defaultdict(list)
    for v,ms in links.items():
        for k in {loc[m] for m in ms}:bygroup[k].append(v)
    for ms in sorted(g.values(),key=lambda x:min(x)):
        pids={d['truth'][m] for m in ms}
        if len(pids)<2:continue
        k=loc[min(ms)];pairs=[(a,b) for a,b in combinations(sorted(ms),2) if a[0]!=b[0] and d['truth'][a]!=d['truth'][b]];c=Counter();ps=[]
        for a,b in pairs:
            c['same_name' if n[a]['name']==n[b]['name'] else 'different_name']+=1
            for lab in ('rank','org','role'):
                match,diff=H.compare(f[a],f[b],lab);c[lab+'_match']+=match;c[lab+'_conflict']+=diff
            c.update(I.ev_signature(ev.get(a,set()),ev.get(b,set())))
            if E.edge(a,b) in sc:ps.append(sc[E.edge(a,b)])
        rows.append(dict(mentions=len(ms),docs=len({m[0] for m in ms}),gold_partition_sizes=sorted(Counter(d['truth'][m] for m in ms).values(),reverse=True),cross_doc_fp=len(pairs),mixed_dictionary_values=len({d['attrs'][v] for v in bygroup[k]}),pair_strata=dict(c),score_min=min(ps,default=None),score_max=max(ps,default=None)))
    return sorted(rows,key=lambda z:(-z['cross_doc_fp'],-z['mixed_dictionary_values']))

def phone_rescue(d,links,ranked,blocked,holder,t,gap):
    # Only revisit unassigned phone occurrences; use existing top F2 candidate.
    # Gold is not used; low score candidates can be wrong. No target-derived graph propagation.
    z=dict(links)
    for q in d['queries'].values():
        v=q['v']
        if v[1]!='phone_number' or v in z or v in blocked or v in holder:continue
        # Do not override explicit rule disagreement, checked by caller.
        if q['selected'] and q['score']>=t and q['gap']>=gap:z[v]=q['selected']
    return z

def key(z):
    m=z['dictionary_hypothesis_only'];i=z['identity'];return (m['f1'] or 0,-m['fp'],i['f1'] or 0,-i['fp'])

def run(a):
    chosen={}
    def evaluate(d,b,ranked,statuses,fit,suffix,own,token,refine,scope):
        n,ps,fs=C.design(d,b,suffix,'confidence');sc=C.scores_for(fit,(n,ps,fs)) if ps else {};_,_,flags=D.repair(d,ranked,suffix);flags['union'].update(set(d['attrs'])-set(ranked));ev=F.Fusion(d,suffix,flags['union'],n,sc=sc,t=.3);screen=P.local_links(d,b,ev)['screened'];best=R.proposals(d,'best_f1');f=H.features(d);h=E.cluster(n,sc,.5,True)
        obs0={m:vs-ev.amb for m,vs in I.evidence(d,screen).items()};fixed,_=H.signed_graph(n,sc,h,f,obs0,.5,'rank_guard',24,.75)
        strong,blocked,holder,_=S.occurrence_rules(d,own,token,refine);pol=S.choose(screen,best,strong,blocked,holder);links=pol['best_holder_rescue'];base=report(d,fixed,links,h);ob=R.own_score(d,links)
        expect={'A187':((2034,34,175),(285,1,9),(207,11,12)), 'Synth3':((2872,236,163),(585,52,155),(315,83,103))}[scope]
        for m,x in zip((base['identity'],ob,base['dictionary_hypothesis_only']),expect):need(tuple(m[k] for k in ('tp','fp','fn'))==x,'BASELINE_PARITY_'+scope)
        out={'baseline_best_holder':dict(ownership=ob,**base),'baseline_screened_scope_rescue':dict(ownership=R.own_score(d,pol['screened_scope_rescue']),**report(d,fixed,pol['screened_scope_rescue'],h)),'baseline_mixed_audit':diagnostic(d,fixed,links,n,sc,f),'trials':{}}
        # Score-only lower threshold for remaining phones; keep all scope vetoes.
        # Exclude explicit-rule disagreement even below normal F2 thresholds.
        qmap={q['v']:q for q in d['queries'].values()};veto=set(blocked)|{v for v,ms in strong.items() if v in qmap and set(qmap[v]['selected'])!=set(ms)}
        phone_grid=[(.2,.15),(.1,.15),(.05,.15),(.1,.0),(.05,.0)]
        lp={'base':links}
        for t,m in phone_grid:lp[f'phone_{t}_{m}']=phone_rescue(d,links,ranked,veto,holder,t,m)
        # Use exact same graph evidence source when varying threshold/guards.
        obs={'screen':obs0,'holder':filtered_evidence(d,links,ev)};graphs={'fixed':fixed};gparams={'fixed':None}
        if scope=='A187': configs=GRID
        else: configs=[] if chosen['graph']=='fixed' else [tuple(chosen['params'])]
        for t,guard,source in configs:
            name=f'g_{t}_{guard}_{source}';g,diag=graph(n,sc,h,f,obs[source],t,guard,suffix);graphs[name]=g;gparams[name]=[t,guard,source];B.emit('DEV_GRAPH',scope=scope,policy=name,identity=E.pair_score(d['truth'],E.pairs_for(g))['cross_doc'],solver=diag)
        # Evaluate base ownership for each partition; choose only on A187.
        trials={name:report(d,g,links,h) for name,g in graphs.items()}
        if scope=='A187':
            # Pair with phone-recovery policies on the best 4 graph variants plus fixed.
            finalists=set(sorted(trials,key=lambda k:key(trials[k]),reverse=True)[:4])|{'fixed'}
            candidates=[(g,'base',r) for g,r in trials.items()]
            for g in sorted(finalists):
                for lpname,l in lp.items():
                    if lpname!='base':candidates.append((g,lpname,report(d,graphs[g],l,h)))
            for g,l,r in candidates:out['trials'][g+'/'+l]=dict(ownership=R.own_score(d,lp[l]),**r)
            g,l,r=max(candidates,key=lambda x:(key(x[2]),R.own_score(d,lp[x[1]])['f1'] or 0));chosen.update(graph=g,params=gparams[g],ownership=l)
        else:
            g,l=chosen['graph'],chosen['ownership'];r=report(d,graphs[g],lp[l],h)
        out['selected_A187_dev_config']=dict(chosen);out['selected_result']=dict(ownership=R.own_score(d,lp[l]),**r);out['selected_mixed_audit']=diagnostic(d,graphs[g],lp[l],n,sc,f)
        out['selection_uses_A187_gold']=True;out['production_authorized']=False;B.emit('DEV_SELECTED',scope=scope,config=chosen,identity=r['identity'],dictionary=r['dictionary_hypothesis_only'],ownership=out['selected_result']['ownership']);return out
    S.evaluate=evaluate;S.main(a)
    # Override misleading parent flags: A187 model weights unchanged, policy selected on A187 labels.
    result=json.loads(a.out.read_text());result.update(a187_policy_tuned=True,selection_metric='dictionary_f1_then_fewer_fp_then_identity_f1',a187_not_independent_holdout=True,actual_ner_evaluated=False,production_authorized=False);C.save(a.out,result);B.emit('DEV_FINISH_COMPLETE',output=str(a.out))

def self_test():
    S.self_test();a=('a',0,1);b=('b',0,1);c=('c',0,1);v=('a','phone_number',2,3);w=('b','phone_number',2,3);d={'queries':{0:dict(v=v,selected=(a,),score=.1,gap=.2),1:dict(v=w,selected=(b,),score=.2,gap=.2)}}
    need(phone_rescue(d,{}, {},{w},set(),.05,.15)=={v:(a,)},'PHONE_VETO');need(phone_rescue(d,{}, {},set(),set(),.3,.0)=={},'PHONE_THRESHOLD')
    n={a:dict(name='가상민',strict={}),b:dict(name='가상민',strict={}),c:dict(name='나상민',strict={})};f={m:dict(rank=set(),org=set(),role={'staff'} if m==b else {'customer'}) for m in n};sc={E.edge(x,y):.99 for x,y in combinations(n,2)};h={a:set(n)};g,_=graph(n,sc,h,f,{},.5,'name_role',lambda x,y:False);need(len(g)==3,'ROLE_NAME_GUARD');g,_=graph(n,sc,h,f,{a:{('phone_number','x')},b:{('phone_number','x')}},.5,'name_role',lambda x,y:False);need(len(g)==2,'EXPLICIT_MATCH_EXCEPTION');B.emit('DEV_FINISH_SELF_TEST',passed=True)

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','documents','persons','reference','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--allow-download',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();need(a.self_test or all(getattr(a,k) for k in ('data','scores','checkpoint','cache','documents','persons','reference','out')),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):
        self_test()
        if not a.self_test:run(a)
