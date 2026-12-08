#!/usr/bin/env python3
"""D3: selective identity/ownership registry and source-level transfer audit.
Gold spans, development only. No production verification or authorization.
Frozen C3 scores; all decisions use observed evidence only; gold scores results.
"""
import argparse, os, sys, time, json, secrets
from pathlib import Path
from collections import defaultdict
from itertools import combinations, product
import benchmark_epr18d2_finalize as B
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**kw): R.emit('EPR18D3_'+tag,**kw)

class Direct(B.Evidence):
    def __init__(self,d,suffix,flags,screened):
        super().__init__(d,suffix)
        self.strict=R.proposals(d,'p95')
        self.accept={v:ms for v,ms in self.strict.items() if not screened or v not in flags}
        self.ev=defaultdict(set);self.inv=defaultdict(set)
        for v,ms in self.accept.items():
            k=self.loc[ms[0]];val=d['attrs'][v]
            R.need(all(self.loc[m]==k for m in ms),'LOCAL_GROUP')
            self.ev[k].add(val);self.inv[val].add(k)
        # Preserve all originally observed ambiguity/conflict evidence, even if screened out.
        self.all_strict=B.Evidence(d,suffix)
        self.amb=self.all_strict.amb | {v for v,ks in self.inv.items() if any(not self.compat(a,b) for a,b in combinations(ks,2))}
    def conflict(self,a,b):return self.all_strict.conflict(a,b)
    def support(self,a,b,val,mode):
        # val=None for identity; leave target out for ownership/transfer.
        return super().support(a,b,val,mode)

def supported_partition(d,n,sc,hyp,ev,mode,threshold):
    """Start singleton mentions; no automatic same-doc coref (audit separately).
    Every pair in a supported cross-doc group must have direct qualifying evidence,
    compatible names, no conflict and sufficient C3 score. Do not use transitive-only evidence.
    Allow no more than one mention per document in this conservative projection.
    Candidate local groups remain hypotheses, not verified aliases.
    """
    hl=R.index_groups(hyp);edges={};blocks=defaultdict(int)
    for (a,b),s in sc.items():
        if a[0]==b[0] or hl[a]!=hl[b] or s<threshold:continue
        ka,kb=ev.loc[a],ev.loc[b]
        # Multiple local mentions are not independent ownership confirmations.
        if len(d['local'][ka])!=1 or len(d['local'][kb])!=1:continue
        if E.rrn_conflict(n[a],n[b]) or not ev.support(ka,kb,None,mode):continue
        edges[E.edge(a,b)]=s
    g=E.Groups(d['nodes'])
    for (a,b),s in sorted(edges.items(),key=lambda p:(-p[1],p[0])):
        u,w=g.find(a),g.find(b)
        if u==w:continue
        if any(E.edge(x,y) not in edges for x,y in product(g.members[u],g.members[w])):
            blocks['incomplete_support']+=1;continue
        g.join(u,w)
    return g.members,dict(eligible_edges=len(edges),**blocks)

def accepted_ownership(d,ev,groups,mode):
    """Only unique local mention and source corroboration, excluding target value.
    Both sources require screened p95. No use of propagated evidence or gold.
    A repeated value alone is not independent ownership support.
    """
    lk=R.index_groups(groups);out={}
    for v,ms in ev.accept.items():
        if len(ms)!=1:continue
        m=ms[0];a=ev.loc[m];val=d['attrs'][v]
        if val in ev.amb:continue
        for b in ev.inv[val]:
            if b not in lk or lk[m]!=lk[b]:continue
            if ev.support(a,b,val,mode):out[v]=ms;break
    return out

def projected(d,groups,links,ev,mode):
    """Explicit allow-list of source-to-target observations, never via gold.
    Metrics count unique (target mention, attribute value). Gold is read after decisions.
    """
    lk=R.index_groups(groups);local=defaultdict(set);src=defaultdict(set)
    for v,ms in links.items():
        for m in ms:
            local[m].add(d['attrs'][v]);src[lk[m]].add((v,m))
    allowed=defaultdict(set);possible=set()
    for m in d['nodes']:
        for v,s in src[lk[m]]:
            val=d['attrs'][v]
            if m[0]==s[0] or val in local[m]:continue
            possible.add((m,val))
            if ev.support(ev.loc[m],ev.loc[s],val,mode):allowed[m,val].add(v)
    # Evaluation below: gold only used to label allowed transfers and calculate recall.
    truth=d['truth'];owner=d['owner'];want=defaultdict(set);direct=defaultdict(set)
    for v,val in d['attrs'].items():want[owner[v]].add(val);direct[v[0],owner[v]].add(val)
    tp=fp=wrong=0;newtp=newfp=newwrong=0
    for (m,val),vs in allowed.items():
        p=truth[m];good=val in want[p];bad=any(owner[v]!=p for v in vs)
        tp+=good;fp+=not good;wrong+=bad
        if val not in direct[m[0],p]:newtp+=good;newfp+=not good;newwrong+=bad
    total=sum(len(want[p]-direct[m[0],p]) for m,p in truth.items())
    return dict(operational_allowed=len(allowed),operational_possible=len(possible),operational_wrong_source=wrong,operational_value_tp=tp,operational_value_fp=fp,new_attribute=dict(R.metric(newtp,newfp,total-newtp),wrong_source_transfer=newwrong))

def review_stats(d,hyp,groups,links,sc,threshold):
    """Queue unresolved candidates, not negative assertions. Dedup by doc and group-pair.
    All unresolved ownership observations retained, including genuine non-person cases.
    Counts are conservative potential work, not actual human effort.
    """
    lk=R.index_groups(groups);unassigned=set(d['attrs'])-set(links)
    hp=E.pairs_for(hyp);gp=E.pairs_for(groups)
    candidates={p for p,s in sc.items() if s>=threshold}|hp
    pending={E.edge(lk[a],lk[b]) for a,b in candidates if lk[a]!=lk[b]}
    docs={v[0] for v in unassigned}
    visible={(m[0],pid) for m,pid in d['truth'].items()}
    unresolved_visible=sum((v[0],d['owner'][v]) in visible for v in unassigned)
    missing_true_candidates=sum(a[0]!=b[0] and d['truth'][a]==d['truth'][b] for a,b in candidates-gp)
    return dict(retained_attributes=len(d['attrs']),retained_mentions=sum(map(len,groups.values())),auto_ownership=len(links),pending_ownership=len(unassigned),ownership_review_documents=len(docs),identity_review_group_pairs=len(pending),identity_review_groups=len({k for p in pending for k in p}),candidate_pairs_not_auto=len(candidates-gp),pending_visible_owner_evaluation=unresolved_visible,pending_absent_owner_evaluation=len(unassigned)-unresolved_visible,missing_true_candidate_pairs_evaluation=missing_true_candidates,review_counts_are_upper_worklist_not_human_tasks=True)

def evaluate(d,n,sc,hyp,flags,suffix,mode,screened,t):
    ev=Direct(d,suffix,flags,screened);groups,diag=supported_partition(d,n,sc,hyp,ev,mode,t)
    own=accepted_ownership(d,ev,groups,mode)
    # Alternative local proposal policy is explicitly non-authoritative. Evaluate residual risk.
    return dict(identity=E.pair_score(d['truth'],E.pairs_for(groups)),clusters=E.cluster_stats(d['truth'],groups),graph=diag,local_candidate_only=R.own_score(d,ev.accept),auto_ownership=R.own_score(d,own),dictionary_ungated_diagnostic=R.registry_metrics(d,groups,own)['dictionary'],transfer=projected(d,groups,own,ev,mode),review=review_stats(d,hyp,groups,own,sc,t))

def self_test():
    B.self_test()
    a=('a',0,1);b=('b',0,1);c=('c',0,1);nodes={a:'가',b:'가',c:'가'}
    attrs={};owner={};queries={}
    for m,p,phone,email,addr in [(a,'1','x','y','A'),(b,'1','x','y','B'),(c,'2','z','w','C')]:
        for j,(lab,val) in enumerate([('phone_number',phone),('email',email),('address',addr)]):
            v=(m[0],lab,2+j*2,3+j*2);attrs[v]=(lab,val);owner[v]=p;queries[len(queries)]=dict(v=v,selected=(m,),score=.99,gap=.99)
    d=dict(nodes=nodes,truth={a:'1',b:'1',c:'2'},attrs=attrs,owner=owner,local={m:{m} for m in nodes},inputs={m[0]:{'text':m[0]} for m in nodes},queries=queries,model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    n={m:{'strict':{}} for m in nodes};sc={E.edge(x,y):.99 for x,y in combinations(nodes,2)};hyp={a:set(nodes)}
    ev=Direct(d,lambda x,y:False,set(),True);g,_=supported_partition(d,n,sc,hyp,ev,'contact',.3);R.need(R.index_groups(g)[a]==R.index_groups(g)[b]!=R.index_groups(g)[c],'SUPPORTED_PARTITION')
    own=accepted_ownership(d,ev,g,'contact');R.need(len(own)==4 and all(v[1]!='address' for v in own),'CORROBORATED_OWNER')
    R.need(projected(d,g,own,ev,'contact')['operational_wrong_source']==0,'TRANSFER')
    # Shared contacts among homonyms can still fool the gate: score as risk, not proof.
    shared_truth=dict(d,truth={a:'1',b:'2',c:'3'},owner={v:('1' if v[0]=='a' else '2' if v[0]=='b' else '3') for v in attrs})
    R.need(E.pair_score(shared_truth['truth'],E.pairs_for(g))['cross_doc']['fp']==1,'SHARED_CONTACT_RISK_TEST')
    # Gold mutation must not alter decisions.
    changed=dict(d,truth={a:'1',b:'2',c:'3'},owner={v:'x' for v in attrs});g2,_=supported_partition(changed,n,sc,hyp,ev,'contact',.3);R.need(g2==g and accepted_ownership(changed,ev,g2,'contact')==own,'GOLD_IN_POLICY')
    # Identical documents, target-only anchor, and incompatible groups cannot establish support.
    R.need(not ev.support(a,b,('phone_number','x'),'strong'),'TARGET_EXCLUSION')
    # Every retained record accounted for; no review is silently promoted.
    r=review_stats(d,hyp,g,own,sc,.3);R.need(r['pending_ownership']+r['auto_ownership']==len(attrs),'RETENTION');emit('SELF_TEST',passed=True)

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
            r=dict(candidate_baseline=baseline,policies={})
            for mode,screened in [('contact',False),('contact',True),('strong',True)]:
                name=mode+('_screened' if screened else '_p95');r['policies'][name]=evaluate(d,n,sc,hyp,flags,suffix,mode,screened,threshold)
                z=r['policies'][name];emit('RESULT',scope=scope,policy=label,gate=name,identity=z['identity']['cross_doc'],auto_ownership=z['auto_ownership'],transfer=z['transfer'],review=z['review'])
            out['results'][scope+'/'+label]=r
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,automatic_supported_not_verified=True,local_coreference_candidate_only=True);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
