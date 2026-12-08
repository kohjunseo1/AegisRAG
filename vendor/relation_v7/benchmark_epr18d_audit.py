#!/usr/bin/env python3
"""EPR18-D1: cached-score error detection and conservative repair probes.
Development only, no gold in policies, no external calls or database writes.
No deployment policy selected on Synth3. Uses F2 direct observations only for corroboration.
"""
import argparse, json, os, sys, time, secrets
from collections import defaultdict
from itertools import combinations, product
from pathlib import Path
import numpy as np
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**x): R.emit('EPR18D_'+tag,**x)

def screen(flag,bad,universe):
    flag=set(flag)&universe;bad=set(bad)&universe
    return dict(R.metric(len(flag&bad),len(flag-bad),len(bad-flag)),flagged=len(flag),total=len(universe),actual_errors=len(bad))

def relation_candidates(d,docs,probs):
    # Candidate ordering matches C.join_scope, checked against the source export.
    bytext={v['text']:k for k,v in d['inputs'].items()};out={}
    for doc in docs:
        did=bytext[doc['text']]
        for q in doc['rows']:
            i=q['index'];v=d['queries'][i]['v'];ms=[(did,*p['p']) for p in q['pairs']]
            ranked=[(tuple(sorted(ms[j] for j in g)),float(max(probs[i][j] for j in g))) for g in q['groups']]
            out[v]=sorted(ranked,key=lambda z:(-z[1],z[0]))
    R.need(set(out)==set(d['attrs']),'ALL_ATTR_CANDIDATES');return out

def repair(d,ranked,suffix):
    # Frozen p95 direct evidence from OTHER documents, no propagated/edited links.
    # Target value is NOT used to establish identity. Require compatible name and
    # a separate matching RRN, or both phone and email, excluding target value.
    base=R.proposals(d,'best_f1');strict=R.proposals(d,'p95');loc=R.index_groups(d['local']);ev=defaultdict(set);sources=defaultdict(set)
    for v,ms in strict.items():
        k=loc[ms[0]];val=d['attrs'][v];ev[k].add(val);sources[val].add(k)
    names={k:{d['nodes'][m] for m in ms} for k,ms in d['local'].items()}
    def compatible(a,b):return all(x==y or suffix(x,y) for x in names[a] for y in names[b])
    def conflict(a,b):
        x={v for l,v in ev[a] if l==R.RRN};y={v for l,v in ev[b] if l==R.RRN};return len(x)>1 or len(y)>1 or bool(x and y and not x&y)
    def supports(k,other,val):
        if k[0]==other[0] or not compatible(k,other) or conflict(k,other):return False
        common=(ev[k]&ev[other])-{val}-shared_ambiguous;labs={l for l,v in common};return R.RRN in labs or R.CONTACT<=labs
    shared_ambiguous={v for v,ks in sources.items() if any(not compatible(a,b) for a,b in combinations(ks,2))}
    flags=defaultdict(set,{k:set() for k in ('abstained','not_p95','small_margin','incompatible_name_shared_value','local_rrn_conflict','independent_source_disagreement')});changed=dict(base)
    for v,rs in ranked.items():
        val=d['attrs'][v];top=rs[0][1];gap=top-rs[1][1] if len(rs)>1 else 1.
        if v not in base:flags['abstained'].add(v)
        if v not in strict:flags['not_p95'].add(v)
        if gap<.15:flags['small_margin'].add(v)
        if val in shared_ambiguous:flags['incompatible_name_shared_value'].add(v)
        old=base.get(v,());oldkey=loc[old[0]] if old else None
        if oldkey is not None and len({x for l,x in ev[oldkey] if l==R.RRN})>1:flags['local_rrn_conflict'].add(v)
        # Require an independently linked source and a unique supported owner.
        # Shared/reused contact/ID is not definitive; this is a probe, not VERIFIED.
        if val in shared_ambiguous:continue
        hits=[]
        for ms,score in rs:
            k=loc[ms[0]]
            if any(supports(k,o,val) for o in sources[val]):hits.append((ms,score))
        if len(hits)==1:
            ms,score=hits[0]
            if set(ms)!=set(old):
                flags['independent_source_disagreement'].add(v)
                if v not in strict and score>=.3:changed[v]=ms
    flags['union']=set().union(*flags.values()) if flags else set()
    return base,changed,flags

def own_delta(d,base,after):
    def good(v,ms):return bool(ms) and all(d['truth'][m]==d['owner'][v] for m in ms)
    changed={v for v in d['attrs'] if set(base.get(v,()))!=set(after.get(v,()))}
    return dict(changed=len(changed),corrected=sum(not good(v,base.get(v,())) and good(v,after.get(v,())) for v in changed),damaged=sum(good(v,base.get(v,())) and not good(v,after.get(v,())) for v in changed),still_wrong=sum(not good(v,after.get(v,())) for v in changed),removed=sum(v not in after for v in changed))

def audit(d,n,sc,t,ranked,suffix):
    base,changed,flags=repair(d,ranked,suffix);groups=E.cluster(n,sc,t,True);pairs=E.pairs_for(groups);cross={p for p in pairs if p[0][0]!=p[1][0]};bad={p for p in cross if d['truth'][p[0]]!=d['truth'][p[1]]}
    good=lambda v,ms: bool(ms) and all(d['truth'][m]==d['owner'][v] for m in ms)
    visible={(m[0],p) for m,p in d['truth'].items()};err={v for v in d['attrs'] if (v in base and not good(v,base[v])) or (v not in base and (v[0],d['owner'][v]) in visible)}
    ip=defaultdict(set);strict=C.relation_conf(d,R.proposals(d,'p95'))
    for a,b in cross:
        p=E.edge(a,b);x,y=strict.get(a,{}),strict.get(b,{});common=x.keys()&y.keys();labs={v[0] for v in common}
        if sc.get(p,0)<.95:ip['score_below_095'].add(p)
        if not (R.RRN in labs or R.CONTACT<=labs):ip['no_strong_direct_anchor'].add(p)
        if not common:ip['no_shared_direct_attribute'].add(p)
        if E.rrn_conflict(n[a],n[b]):ip['rrn_conflict'].add(p)
    # Audit plausible missing same-person edges separately. Gold used only for metrics.
    missing={p for p in sc if p[0][0]!=p[1][0] and p not in cross};missbad={p for p in missing if d['truth'][p[0]]==d['truth'][p[1]]}
    miss={str(s):screen({p for p in missing if sc[p]>=s},missbad,missing) for s in (t,.75,.95)}
    # Fixed, untuned pruning comparator. Re-cluster only surviving direct pair scores.
    # Strong evidence absence is NOT a negative; keep candidate hypothesis separately.
    strict_groups=E.cluster(n,sc,.95,True)
    after_cross={p for p in E.pairs_for(strict_groups) if p[0][0]!=p[1][0]};removed=cross-after_cross;added=after_cross-cross
    def correct(p):return d['truth'][p[0]]==d['truth'][p[1]]
    graph_delta=dict(removed_true=sum(map(correct,removed)),removed_false=sum(not correct(p) for p in removed),added_true=sum(map(correct,added)),added_false=sum(not correct(p) for p in added))
    return dict(baseline=R.registry_metrics(d,groups,base),ownership_before=R.own_score(d,base),ownership_after=R.own_score(d,changed),ownership_delta=own_delta(d,base,changed),ownership_screen={k:screen(v,err,set(d['attrs'])) for k,v in flags.items()},identity_screen={k:screen(ip[k],bad,cross) for k in ('score_below_095','no_strong_direct_anchor','no_shared_direct_attribute','rrn_conflict')},missing_identity_screen=miss,ownership_repair_fixed_groups=R.registry_metrics(d,groups,changed),strict_graph_diagnostic=R.registry_metrics(d,strict_groups,base),strict_graph_delta=graph_delta,retention=dict(attributes=len(d['attrs']),direct_assigned=len(changed),unassigned=len(d['attrs'])-len(changed),person_mentions=len(d['nodes']),covered_mentions=sum(map(len,groups.values())),storage_simulation_only=True))

def self_test():
    C.self_test();a=('a',0,1);b=('b',0,1);c=('a',4,5);v=('a','phone_number',8,9);w=('b','phone_number',8,9);r=('a','resident_registration_number',10,11);s=('b','resident_registration_number',10,11)
    d=dict(nodes={a:'가',b:'가',c:'나'},truth={a:'1',b:'1',c:'2'},attrs={v:('phone_number','x'),w:('phone_number','x'),r:(R.RRN,'z'),s:(R.RRN,'z')},owner={v:'1',w:'1',r:'1',s:'1'},local={m:{m} for m in (a,b,c)},queries={i:dict(v=k,selected=(m,),score=z,gap=z) for i,(k,m,z) in enumerate([(v,c,.6),(w,b,.99),(r,a,.99),(s,b,.99)])},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    base,after,flags=repair(d,{v:[((c,),.6),((a,),.5)],w:[((b,),.99)],r:[((a,),.99)],s:[((b,),.99)]},lambda x,y:False)
    R.need(after[v]==(a,) and own_delta(d,base,after)['corrected']==1,'REPAIR_TEST');R.need(screen({1},{1,2},{1,2,3})['recall']==.5,'SCREEN_TEST');emit('SELF_TEST',passed=True)

def main(a):
    self_test()
    if a.self_test:return
    st=time.perf_counter();R.need(C.sha(a.data)==C.SHA,'DATA_HASH');p=json.loads(a.data.read_text());man,_,models=A.load(a.scores);model=models[R.MODEL];R.need(man['data_sha256']==C.SHA and model['checkpoint_sha256']==C.CK and p['source_revision']==E.REV,'PINNED_INPUT')
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    old={s:E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,s=='synth2') for s in ('synth2','synth3')};orig={s:E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]) for s in old}
    a.eval_only=True;probs=C.score_all(a,p,model);data={};base={};ranked={}
    for k in C.SCOPES:
        s='synth3' if k=='synth3_original' else 'synth2';data[k],base[k]=C.join_scope(p['sets'][k],orig[s],old[s],probs[k],token,model);ranked[k]=relation_candidates(data[k],p['sets'][k],probs[k]);emit('SCOPE',scope=k,docs=len(data[k]['inputs']),attributes=len(data[k]['attrs']))
    tr,va,te=C.SCOPES;R.need(not(set(data[tr]['inputs'])&set(data[va]['inputs'])) and not((set(data[tr]['truth'].values())|set(data[tr]['owner'].values()))&(set(data[va]['truth'].values())|set(data[va]['owner'].values()))),'SPLIT_LEAK')
    out=dict(development_only=True,gold_spans=True,training_relation_scores_in_sample=True,data_sha256=C.SHA,checkpoint_sha256=C.CK,source_revision=E.REV,results={},audit={})
    for mode in ('legacy','confidence'):
        designs={k:C.design(data[k],base[k],suffix,mode) for k in C.SCOPES};y=[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]];fit=C.fit_model(designs[tr][2],y,'GB');scores={k:C.scores_for(fit,designs[k]) for k in C.SCOPES};opts,_=C.select(data[va],designs[va][0],scores[va]);t=opts['best_f1']['threshold'];out['results'][mode+'_GB']={}
        for label,threshold in [('fixed_05',.5),('val_selected',t)]:
            m=C.eval_at(data[te],designs[te][0],scores[te],threshold);out['results'][mode+'_GB'][label]=m;emit('BASELINE',model=mode+'_GB',policy=label,identity=m['identity']['cross_doc'],dictionary=m['dictionary'])
            if mode=='confidence':
                expected=(2614,367,421) if label=='fixed_05' else (2733,400,302);z=m['identity']['cross_doc'];R.need((z['tp'],z['fp'],z['fn'])==expected,'C3_BASELINE_DRIFT')
                for scope in (va,te):
                    v=audit(data[scope],designs[scope][0],scores[scope],threshold,ranked[scope],suffix);out['audit'][scope+'/'+label]=v;emit('AUDIT',scope=scope,policy=label,ownership_delta=v['ownership_delta'],ownership_screen=v['ownership_screen'],identity_screen=v['identity_screen'])
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
