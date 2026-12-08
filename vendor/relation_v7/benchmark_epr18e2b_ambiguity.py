#!/usr/bin/env python3
"""Name-block ambiguity audit, frozen GB/RE scores. Weak links are hypotheses ONLY.
No new model, final holdout, DB mutation, or transfer authorization."""
from collections import defaultdict, Counter
from itertools import combinations, product
from pathlib import Path
import argparse, os, sys, time, json, secrets
from threadpoolctl import threadpool_limits
import benchmark_epr18e_stability as S
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A

def emit(tag,**kw): R.emit('EPR18E2B_'+tag,**kw)

def risk(d,n,ev,a,b):
    # Disjoint mutable attributes or roles are *risk flags*, not proof of different people.
    f=set()
    if a[0]==b[0]: f.add('same_doc_separate_local_groups')
    if ev.conflict(a,b) or any(E.rrn_conflict(n[x],n[y]) for x,y in product(d['local'][a],d['local'][b])):f.add('rrn_conflict')
    for k in ('role','role4','aff'):
        if any(E.role_cmp(n[x][k],n[y][k])[1] for x,y in product(d['local'][a],d['local'][b])):f.add(k+'_disagreement')
    for lab in F.TYPES:
        x={v for l,v in ev.ev[a] if l==lab};y={v for l,v in ev.ev[b] if l==lab}
        if x and y and not x&y:f.add('disjoint_'+lab)
    if d['inputs'][a[0]]['text']==d['inputs'][b[0]]['text']:f.add('duplicate_text')
    return f

def group_names(d,ks):return {d['nodes'][m] for k in ks for m in d['local'][k]}

def decision(d,n,sc,ev,base,t,mode):
    # Initial direct-evidence groups are kept, not asserted verified. Never modify them in-place.
    roots=defaultdict(set);loc=R.index_groups(base)
    for k,ms in d['local'].items():
        R.need(len({loc[m] for m in ms})==1,'LOCAL_GROUP_SPLIT');roots[loc[k]].add(k)
    name_blocks=defaultdict(set)
    for k in d['local']:
        for nm in group_names(d,{k}):name_blocks[nm].add(k)
    blocked={nm:set().union(*(risk(d,n,ev,a,b) for a,b in combinations(sorted(ks),2))) for nm,ks in name_blocks.items()}
    # Blocks with a known competing direct-evidence group cannot use global uniqueness fallback.
    anchors={r for r,ks in roots.items() if len(ks)>1 or any(ev.ev[k]-ev.amb for k in ks)}
    by_name=defaultdict(list)
    for r,ks in roots.items():
        names=group_names(d,ks)
        if len(names)==1:by_name[next(iter(names))].append(r)
    def compatible(x,y):
        cross=list(product(roots[x],roots[y]))
        if any(risk(d,n,ev,a,b) for a,b in cross):return False
        return all(ev.valid(a,b) and ev.min_score(a,b)>=t for a,b in cross)
    links={};counts=Counter()
    for nm,rs in by_name.items():
        seed=[r for r in rs if r in anchors];counts['multi_anchor_name_blocks']+=len(seed)>1
        if mode=='clean_block':
            if blocked[nm] or len(seed)>1:continue
            for x,y in combinations(sorted(rs),2):
                if compatible(x,y):links[E.edge(x,y)]=min(ev.min_score(a,b) for a,b in product(roots[x],roots[y]))
        elif mode=='unique_anchor':
            # Unanchored groups compete against all observed compatible anchors in the exact-name block.
            for x in rs:
                if x in anchors:continue
                eligible=[y for y in seed if compatible(x,y)]
                if len(eligible)==1:
                    y=eligible[0];links[E.edge(x,y)]=min(ev.min_score(a,b) for a,b in product(roots[x],roots[y]))
                elif len(eligible)>1:counts['competing_anchor_abstain']+=1
        else:raise ValueError(mode)
    u=E.Groups(roots)
    for (a,b),score in sorted(links.items(),key=lambda z:(-z[1],z[0])):
        x,y=u.find(a),u.find(b)
        if x==y:continue
        # Never connect two seed groups via a weak edge. All cross-root pairs must remain compatible.
        if (u.members[x]&anchors and u.members[y]&anchors) or not all(compatible(i,j) for i,j in product(u.members[x],u.members[y])):
            counts['blocked_weak_merge']+=1;continue
        u.join(x,y);counts['weak_merges']+=1
    out={r:set().union(*(base[x] for x in rs)) for r,rs in u.members.items()}
    return out,dict(counts,weak_edges=len(links),name_blocks=len(name_blocks),flagged_blocks=sum(bool(v) for v in blocked.values()))

def audit(d,n,old,sc,flags,suffix,t):
    hyp=E.cluster(n,sc,t,True);ev=F.Fusion(d,suffix,flags,n,sc=sc,t=t);F.attach_rules(ev,old);own=P.local_links(d,old,ev)['screened'];S.restrict(ev,own)
    base,_=F.partition(d,n,sc,hyp,ev,'bridge_any',t);bp=E.pairs_for(base)
    results={};bl=defaultdict(set)
    for k in d['local']:
        for name in group_names(d,{k}):bl[name].add(k)
    # Evaluate observed ambiguity flags against all exact-name cross-document mention pairs.
    strata=defaultdict(Counter);hp=E.pairs_for(hyp);seen=set()
    for name,ks in sorted(bl.items()):
        reasons=set().union(*(risk(d,n,ev,a,b) for a,b in combinations(sorted(ks),2)))
        key='observed_risk' if reasons else 'no_observed_risk'
        for a,b in combinations(sorted(ks),2):
            if a[0]==b[0]:continue
            for x,y in product(d['local'][a],d['local'][b]):
                p=E.edge(x,y)
                if p in seen or d['nodes'][x]!=d['nodes'][y]:continue
                seen.add(p);good=d['truth'][x]==d['truth'][y]
                for bucket in (key,*sorted(reasons)):
                    strata[bucket]['true' if good else 'false']+=1
                    if p in hp:strata[bucket]['gb_tp' if good else 'gb_fp']+=1
                    if p in bp:strata[bucket]['bridge_tp' if good else 'bridge_fp']+=1
    for mode in ('bridge','clean_block','unique_anchor','gb'):
        groups,diag=(base,{}) if mode=='bridge' else (hyp,{}) if mode=='gb' else decision(d,n,sc,ev,base,t,mode)
        pp=E.pairs_for(groups);added={p for p in pp-bp if p[0][0]!=p[1][0]};rr=R.registry_metrics(d,groups,own)
        results[mode]=dict(identity=rr['identity'],clusters=rr['clusters'],dictionary_hypothesis_only=rr['dictionary'],additional_tp=sum(d['truth'][a]==d['truth'][b] for a,b in added),additional_fp=sum(d['truth'][a]!=d['truth'][b] for a,b in added),graph=diag)
        if mode in ('clean_block','unique_anchor'):
            dd=dict(d,truth={m:str(i) for i,m in enumerate(d['nodes'])},owner={v:'other' for v in d['attrs']});gg,_=decision(dd,n,sc,ev,base,t,mode);R.need(S.sig(gg)==S.sig(groups),'GOLD_IN_DECISION');R.need(bp<=pp,'BASE_PAIRS_REMOVED')
    return dict(strata={k:dict(v) for k,v in strata.items()},policies=results,ownership=R.own_score(d,own),weak_links_authorized=False)

def self_test():
    F.self_test();a,b,c=[(x,0,1) for x in 'abc'];nodes={m:'가' for m in (a,b,c)};n={m:dict(strict={},wide={},team4={},role='staff',role4='staff',aff='unit') for m in nodes};v=('a','account_number',2,3);d=dict(nodes=nodes,truth={m:'p' for m in nodes},local={m:{m} for m in nodes},attrs={v:('account_number','X')},owner={v:'p'},queries={0:dict(v=v,selected=(a,),score=.99,gap=.8)},inputs={m[0]:{'text':m[0]} for m in nodes},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}});sc={E.edge(x,y):.99 for x,y in combinations(nodes,2)};ev=F.Fusion(d,lambda x,y:False,set(),n,sc=sc,t=.3);base={m:{m} for m in nodes};g,_=decision(d,n,sc,ev,base,.3,'unique_anchor');R.need(len(g)==1,'ANCHOR_ATTACH');n[c]['aff']='other';g,_=decision(d,n,sc,ev,base,.3,'unique_anchor');R.need(len(g)==2,'CONFLICT_BLOCK');n[c]['aff']='unit';dd=dict(d,truth={a:'p',b:'q',c:'p'});g,_=decision(dd,n,sc,ev,base,.3,'unique_anchor');R.need(len(g)==1,'INDISTINGUISHABLE_COUNTEREXAMPLE');emit('SELF_TEST',passed=True,weak_homonym_risk_exposed=True)

def main(a):
    self_test()
    if a.self_test:return
    st=time.perf_counter();R.need(C.sha(a.data)==C.SHA,'DATA_HASH');p=json.loads(a.data.read_text());man,_,models=A.load(a.scores);model=models[R.MODEL];R.need(man['data_sha256']==C.SHA and model['checkpoint_sha256']==C.CK and p['source_revision']==E.REV,'PINNED_INPUT')
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    old={s:E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,s=='synth2') for s in ('synth2','synth3')};orig={s:E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]) for s in old};a.eval_only=True;probs=C.score_all(a,p,model);data={};base={};ranked={}
    for k in C.SCOPES:
        s='synth3' if k=='synth3_original' else 'synth2';data[k],base[k]=C.join_scope(p['sets'][k],orig[s],old[s],probs[k],token,model);ranked[k]=D.relation_candidates(data[k],p['sets'][k],probs[k]);emit('SCOPE',scope=k,docs=len(data[k]['inputs']))
    tr,va,te=C.SCOPES;R.need(not(set(data[tr]['inputs'])&set(data[va]['inputs'])) and not((set(data[tr]['truth'].values())|set(data[tr]['owner'].values()))&(set(data[va]['truth'].values())|set(data[va]['owner'].values()))),'SPLIT_LEAK')
    designs={k:C.design(data[k],base[k],suffix,'confidence') for k in C.SCOPES};fit=C.fit_model(designs[tr][2],[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]],'GB');scores={k:C.scores_for(fit,designs[k]) for k in C.SCOPES};opts,_=C.select(data[va],designs[va][0],scores[va]);t=opts['best_f1']['threshold'];out=dict(development_only=True,gold_spans=True,training_relation_scores_in_sample=True,data_sha256=C.SHA,checkpoint_sha256=C.CK,source_revision=E.REV,results={})
    for scope in (va,te):
        d=data[scope];n=designs[scope][0];sc=scores[scope];links,_,flags=D.repair(d,ranked[scope],suffix);flags=flags['union']
        for label,threshold in [('fixed_05',.5),('val_selected',t)]:
            hyp=E.cluster(n,sc,threshold,True);baseline=R.registry_metrics(d,hyp,links)
            if scope==te:
                z=baseline['identity']['cross_doc'];expected=(2614,367,421) if label=='fixed_05' else (2733,400,302);R.need((z['tp'],z['fp'],z['fn'])==expected,'C3_BASELINE_DRIFT')
            r=audit(d,n,base[scope],sc,flags,suffix,threshold)
            out['results'][scope+'/'+label]=r
            emit('RESULT',scope=scope,policy=label,policies={k:dict(identity=v['identity']['cross_doc'],additional_tp=v['additional_tp'],additional_fp=v['additional_fp']) for k,v in r['policies'].items()},strata=r['strata'])
            if scope==te:
                q=r['policies']['bridge']['identity']['cross_doc'];R.need((q['tp'],q['fp'])==((600,0) if label=='fixed_05' else (637,0)),'D5_BRIDGE_DRIFT')
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,automatic_supported_not_verified=True,local_coreference_candidate_only=True,weak_policies_diagnostic_only=True,weak_links_authorized=False);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
