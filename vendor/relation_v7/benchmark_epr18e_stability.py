#!/usr/bin/env python3
"""EPR18-E1: frozen-score policy stability and counterexamples, no final holdout.
Synthetic tests use constructed observations/scores, not raw-text model inference.
Subset tests rebuild the gate, not corpus-dependent GB features or a live DB.
"""
import argparse, os, sys, time, json, secrets, random, copy
from pathlib import Path
from collections import defaultdict
from itertools import combinations
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18d3_registry as G
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**kw): R.emit('EPR18E_'+tag,**kw)
MODES=('any_attribute','bridge_any','two_types')

def restrict(ev,links):
    # Consistent ownership gate: excluded observations may not supply positive anchors.
    # Preserve original ambiguity/conflict guards, even for excluded positives.
    ev.accept=dict(links);ev.ev=defaultdict(set);ev.inv=defaultdict(set)
    for v,ms in links.items():
        k=ev.loc[ms[0]];val=ev.d['attrs'][v];ev.ev[k].add(val);ev.inv[val].add(k)
    return ev

def snapshot(d,n,old,sc,flags,suffix,t,mode,owner_policy='screened'):
    hyp=E.cluster(n,sc,t,True);ev=F.Fusion(d,suffix,flags,n,sc=sc,t=t);F.attach_rules(ev,old)
    own=P.local_links(d,old,ev)[owner_policy];restrict(ev,own)
    groups,diag=F.partition(d,n,sc,hyp,ev,mode,t)
    R.need(set(R.index_groups(groups))==set(d['nodes']) and sum(map(len,groups.values()))==len(d['nodes']),'MENTION_RETENTION')
    R.need(set(own)<=set(d['attrs']),'ATTRIBUTE_RETENTION')
    r=R.registry_metrics(d,groups,own)
    return groups,own,dict(identity=r['identity'],clusters=r['clusters'],dictionary=r['dictionary'],mention_attribute=r['mention_attribute'],ownership=R.own_score(d,own),graph=diag,transfer={k:G.projected(d,groups,own,ev,k) for k in ('any_attribute','two_types')},review=P.review(d,groups,own,hyp,sc,t))

def subset(d,n,old,sc,flags,docs):
    docs=set(docs);out=dict(d)
    for k in ('nodes','truth','attrs','owner','local'):out[k]={m:v for m,v in d[k].items() if m[0] in docs}
    out['inputs']={k:v for k,v in d['inputs'].items() if k in docs};out['queries']={k:v for k,v in d['queries'].items() if v['v'][0] in docs}
    return out,{k:v for k,v in n.items() if k[0] in docs},{'nodes':{k:v for k,v in old['nodes'].items() if k[0] in docs}},{k:v for k,v in sc.items() if all(m[0] in docs for m in k)},{v for v in flags if v[0] in docs}

def sig(g):return {frozenset(v) for v in g.values()}
def shuffle_map(x,rng):
    items=list(x.items());rng.shuffle(items);return dict(items)

def audit(d,n,old,sc,flags,suffix,t,ablate=False):
    out={};base={}
    for owner in ('screened','screened_rule_any'):
        for mode in MODES:
            g,ln,r=snapshot(d,n,old,sc,flags,suffix,t,mode,owner);out[owner+'/'+mode]=r;base[owner,mode]=(g,ln)
    # Compare candidate-model coverage independently of automatic confirmation.
    hyp=E.cluster(n,sc,t,True);out['candidate']=R.registry_metrics(d,hyp,R.proposals(d,'best_f1'))
    if not ablate:return out
    # Reordering inputs with stable identifiers should not change deterministic batch decisions.
    rng=random.Random(9123);sd=dict(d)
    for k in ('nodes','truth','attrs','owner','local','inputs','queries'):sd[k]=shuffle_map(d[k],rng)
    g0,l0=base['screened','bridge_any'];g1,l1,_=snapshot(sd,shuffle_map(n,rng),old,shuffle_map(sc,rng),flags,suffix,t,'bridge_any')
    R.need(sig(g0)==sig(g1) and l0==l1,'ORDER_INVARIANCE')
    # Rebuild on a deterministic sequence of subsets; never reuse derived edges.
    ids=sorted(d['inputs']);rng.shuffle(ids);history=[];prior=set()
    for size in sorted(set([max(1,len(ids)//2),max(1,3*len(ids)//4),len(ids)])):
        chosen=set(ids[:size]);args=subset(d,n,old,sc,flags,chosen);gg,ll,rr=snapshot(*args,suffix,t,'bridge_any');pp=E.pairs_for(gg)
        history.append(dict(docs=size,identity=rr['identity']['cross_doc'],new_pairs=len(pp-prior),removed_pairs=len(prior-pp),pending_ownership=rr['review']['pending_ownership']));prior=pp
    R.need(sig(gg)==sig(g0) and ll==l0,'FULL_REBUILD_PARITY')
    removed=set(ids[:max(1,len(ids)//10)]);args=subset(d,n,old,sc,flags,set(ids)-removed);gg,ll,rr=snapshot(*args,suffix,t,'bridge_any');R.need(all(m[0] not in removed for m in R.index_groups(gg)) and all(v[0] not in removed for v in ll),'DELETED_SOURCE_RETAINED')
    expected={p for p in E.pairs_for(g0) if all(m[0] not in removed for m in p)};after=E.pairs_for(gg)
    out['batch_rebuild']=dict(stable_id_order_invariant=True,full_rebuild_parity=True,arrival_prefixes=history,deleted_docs=len(removed),deletion_identity=rr['identity']['cross_doc'],remaining_pairs_removed=len(expected-after),remaining_pairs_added=len(after-expected),stale_deleted_sources=0,frozen_scores=True,not_live_incremental_db=True)
    return out

def scenario(name,people,low=(),same_text=(),flagged=(),bad_owner=(),t=.3):
    # Each tuple: (document ID, gold PID, observed name, [(label, symbolic value)]).
    # Symbolic values are fabricated; no actual PII or raw-text inference.
    d=dict(nodes={},truth={},attrs={},owner={},queries={},local={},inputs={},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}});n={};flags=set();byid={}
    for did,pid,nm,vs in people:
        m=(did,0,1);byid[did]=m;d['nodes'][m]=nm;d['truth'][m]=pid;d['local'][m]={m};d['inputs'][did]={'text':did};n[m]=dict(strict={},wide={},team4={},role='staff',role4='staff',aff='unit')
        for j,(lab,val) in enumerate(vs):
            v=(did,lab,2+j*2,3+j*2);d['attrs'][v]=(lab,val);d['owner'][v]='absent' if (did,lab) in bad_owner else pid;d['queries'][len(d['queries'])]=dict(v=v,selected=(m,),score=.99,gap=.8);n[m]['strict'].setdefault(lab,set()).add(val)
            if (did,lab) in flagged:flags.add(v)
    for a,b in same_text:d['inputs'][b]['text']=d['inputs'][a]['text']
    sc={E.edge(x,y):.99 for x,y in combinations(d['nodes'],2)}
    for a,b in low:sc[E.edge(byid[a],byid[b])]=.1
    res={}
    for mode in MODES:
        g,own,r=snapshot(d,n,{'nodes':n},sc,flags,lambda x,y:False,t,mode)
        # Gold mutation cannot change the partition or selected ownership.
        dd=dict(d,truth={m:'mutated'+str(i) for i,m in enumerate(d['nodes'])},owner={v:'other' for v in d['attrs']});gg,ll,_=snapshot(dd,n,{'nodes':n},sc,flags,lambda x,y:False,t,mode)
        R.need(sig(g)==sig(gg) and own==ll,'GOLD_CHANGED_DECISION')
        res[mode]=dict(identity=r['identity']['cross_doc'],ownership=r['ownership'],transfer=r['transfer'],groups=r['clusters']['clusters'])
    return name,res

def challenges():
    p='phone_number';e='email';a='address';c='account_number';r='resident_registration_number';card='card_number'
    tests=[
      scenario('same_person_single_noncontact',[('a','1','가',[(c,'X')]),('b','1','가',[(c,'X')])]),
      scenario('true_bridge',[('a','1','가',[(p,'X')]),('b','1','가',[(p,'X'),(c,'Y')]),('c','1','가',[(c,'Y')])]),
      scenario('bridge_low_cross_score',[('a','1','가',[(p,'X')]),('b','1','가',[(p,'X'),(c,'Y')]),('c','1','가',[(c,'Y')])],low=[('a','c')]),
      scenario('homonym_shared_single',[('a','1','가',[(p,'X')]),('b','2','가',[(p,'X')])]),
      scenario('homonym_shared_two',[('a','1','가',[(p,'X'),(a,'Y')]),('b','2','가',[(p,'X'),(a,'Y')])]),
      scenario('homonym_shared_bridge',[('a','1','가',[(p,'X')]),('b','2','가',[(p,'X'),(c,'Y')]),('c','2','가',[(c,'Y')])]),
      scenario('incompatible_names_share',[('a','1','가',[(p,'X')]),('b','2','나',[(p,'X')])]),
      scenario('rrn_conflict',[('a','1','가',[(p,'X'),(r,'R1')]),('b','2','가',[(p,'X'),(r,'R2')])]),
      scenario('no_shared_evidence',[('a','1','가',[(p,'X')]),('b','1','가',[(c,'Y')])]),
      scenario('duplicate_document',[('a','1','가',[(p,'X')]),('b','1','가',[(p,'X')])],same_text=[('a','b')]),
      scenario('flagged_anchor',[('a','1','가',[(card,'X')]),('b','2','가',[(card,'X')])],flagged=[('a',card)]),
      scenario('wrong_ownership_can_propagate',[('a','1','가',[(p,'X'),(e,'Y')]),('b','1','가',[(p,'X')])],bad_owner=[('a',e)]),
    ];out=dict(tests)
    for name in ('bridge_low_cross_score','incompatible_names_share','rrn_conflict','duplicate_document','flagged_anchor','no_shared_evidence'):
        for mode in MODES:R.need(out[name][mode]['identity']['fp']==0 and (name=='bridge_low_cross_score' or out[name][mode]['identity']['tp']==0),'GUARD_'+name)
    R.need(out['true_bridge']['bridge_any']['identity']['tp']==3 and out['true_bridge']['any_attribute']['identity']['tp']==1,'BRIDGE_REPLAY')
    R.need(out['homonym_shared_two']['two_types']['identity']['fp']==1,'KNOWN_COUNTEREXAMPLE')
    R.need(out['wrong_ownership_can_propagate']['bridge_any']['transfer']['any_attribute']['operational_wrong_source']>0,'KNOWN_OWNERSHIP_RISK')
    return out

def self_test():
    F.self_test();x=challenges();emit('CHALLENGE_SUMMARY',cases=len(x),known_counterexamples={k:{m:v['identity']['fp'] for m,v in z.items()} for k,z in x.items() if k.startswith('homonym')});emit('SELF_TEST',passed=True)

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
            r=audit(d,n,base[scope],sc,flags,suffix,threshold,ablate=(label=='val_selected'))
            out['results'][scope+'/'+label]=r
            emit('RESULT',scope=scope,policy=label,policies={k:dict(identity=v['identity']['cross_doc'],ownership=v['ownership'],dictionary=v['dictionary'],transfer=v['transfer']) for k,v in r.items() if '/' in k})
            if scope==te:
                q=r['screened/bridge_any']['identity']['cross_doc'];R.need((q['tp'],q['fp'])==((600,0) if label=='fixed_05' else (637,0)),'D5_BRIDGE_DRIFT')
    out['constructed_challenges']=challenges()
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,automatic_supported_not_verified=True,local_coreference_candidate_only=True,constructed_scores_not_model_generalization=True,batch_rebuild_frozen_scores_only=True);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
