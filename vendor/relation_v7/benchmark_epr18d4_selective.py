#!/usr/bin/env python3
"""D4: cached selective prediction audit; OR evidence, local ownership separate.
Development-only hypotheses, no DB/LLM/holdout. No production verification.
"""
import argparse, os, sys, time, json, secrets
from pathlib import Path
from collections import defaultdict, Counter
from itertools import combinations, product
import benchmark_epr18d3_registry as G
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**kw): R.emit('EPR18D4_'+tag,**kw)
MODES=('contact','any_attribute','multi_or_context','context_only_diagnostic','all_or_context_diagnostic')
FIN={'account_number','card_number'}

class Evidence(G.Direct):
    def __init__(self,d,suffix,flags,n):
        super().__init__(d,suffix,flags,True);self.n=n
        # Do not use values assigned to two distinct local groups in the same doc.
        self.amb |= {v for v,ks in self.all_strict.inv.items() if len({k[0] for k in ks})<len(ks)}
    def context(self,a,b):
        # Agreement in both role and affiliation; missing is not agreement.
        pairs=list(product(self.d['local'][a],self.d['local'][b]))
        def match(x,y,k):return bool(E.role_cmp(self.n[x][k],self.n[y][k])[0])
        def diff(x,y,k):return bool(E.role_cmp(self.n[x][k],self.n[y][k])[1])
        return (any(match(x,y,'role') or match(x,y,'role4') for x,y in pairs)
                and any(match(x,y,'aff') for x,y in pairs)
                and not any(diff(x,y,k) for x,y in pairs for k in ('role','role4','aff')))
    def common(self,a,b,val=None):
        return {l for l,v in ((self.ev[a]&self.ev[b])-{val}-self.amb)}
    def support(self,a,b,val,mode):
        if a[0]==b[0] or not self.compat(a,b) or self.conflict(a,b):return False
        if self.d['inputs'][a[0]]['text']==self.d['inputs'][b[0]]['text']:return False
        labs=self.common(a,b,val)
        if mode=='contact':return bool(labs&(R.CONTACT|{R.RRN}))
        if mode=='any_attribute':return bool(labs)
        if mode=='multi_or_context':return bool(labs&(R.CONTACT|{R.RRN})) or len(labs)>=2 or bool(labs&FIN) and self.context(a,b)
        if mode=='context_only_diagnostic':return self.context(a,b) and not labs
        if mode=='all_or_context_diagnostic':return bool(labs) or self.context(a,b)
        raise ValueError(mode)

def local_links(d,old,ev):
    # Compare RE policy to pre-existing rule outputs. Same input, correlated evidence.
    # No cross-doc duplicate-value requirement for document-local ownership.
    out={'best_f1':R.proposals(d,'best_f1'),'p95':R.proposals(d,'p95'),'screened':ev.accept}
    for key,channels in [('screened_rule_any',('strict','team4')),('screened_rule_both',('strict','team4'))]:
        selected={}
        for v,ms in ev.accept.items():
            lab,tok=d['attrs'][v];candidate=ev.loc[ms[0]]
            # A rule must support exactly this local group, not competing groups.
            agreement=[]
            for ch in channels:
                hits={ev.loc[m] for m,z in old['nodes'].items() if m[0]==v[0] and tok in z[ch].get(lab,set())}
                agreement.append(hits=={candidate})
            if (any(agreement) if key.endswith('any') else all(agreement)):selected[v]=ms
        out[key]=selected
    return out

def partition(d,n,sc,hyp,ev,mode,t):
    # Seed observed G3 local hypotheses (not verified); require all mention-pair
    # scores across two local groups to pass, plus OR evidence and conflict guard.
    # Compare with local-only baseline to expose local coreference errors.
    groups=d['local'];hl=R.index_groups(hyp);edges={};counts=Counter()
    for a,b in combinations(sorted(groups),2):
        if a[0]==b[0]:continue
        pairs=list(product(groups[a],groups[b]));scores=[sc.get(E.edge(x,y),-1.) for x,y in pairs]
        if min(scores)<t or any(E.rrn_conflict(n[x],n[y]) for x,y in pairs):continue
        if not ev.support(a,b,None,mode):continue
        edges[E.edge(a,b)]=min(scores)
        labs=ev.common(a,b)
        counts['with_contact' if labs&(R.CONTACT|{R.RRN}) else 'without_contact']+=1
        for lab in labs:counts['shared_'+lab]+=1
        counts['no_shared_attribute']+=int(not labs)
        counts['outside_candidate_cluster']+=int(any(hl[x]!=hl[y] for x,y in pairs))
    g=E.Groups(groups)
    for (a,b),s in sorted(edges.items(),key=lambda z:(-z[1],z[0])):
        u,w=g.find(a),g.find(b)
        if u==w:continue
        if any(E.edge(x,y) not in edges for x,y in product(g.members[u],g.members[w])):
            counts['incomplete_support']+=1;continue
        g.join(u,w)
    return {k:set().union(*(groups[x] for x in ms)) for k,ms in g.members.items()},dict(counts,eligible_edges=len(edges))

def review(d,groups,links,hyp,sc,t):
    lk=R.index_groups(groups);pending=set(d['attrs'])-set(links);hp=E.pairs_for(hyp)
    candidates=hp|{p for p,s in sc.items() if s>=t}
    pending_pairs={E.edge(lk[a],lk[b]) for a,b in candidates if lk[a]!=lk[b]}
    # Worklist components: one connected ambiguity case rather than each pair.
    u=E.Groups({k for p in pending_pairs for k in p})
    for a,b in sorted(pending_pairs):u.join(a,b)
    return dict(retained_attributes=len(d['attrs']),retained_mentions=sum(map(len,groups.values())),pending_ownership=len(pending),ownership_review_documents=len({v[0] for v in pending}),identity_candidate_group_pairs=len(pending_pairs),identity_worklist_components=len(u.members),largest_component=max(map(len,u.members.values()),default=0),upper_worklist_not_actual_human_tasks=True)

def evaluate(d,n,old,sc,hyp,flags,suffix,t):
    ev=Evidence(d,suffix,flags,n);links=local_links(d,old,ev)
    out=dict(local_coreference=E.pair_score(d['truth'],E.pairs_for(d['local'])),ownership={k:R.own_score(d,v) for k,v in links.items()},policies={})
    # Hold screened local relation decisions fixed, do not relabel them VERIFIED.
    own=links['screened'];out['local_only_registry']=R.registry_metrics(d,d['local'],own)
    # Operational transfer uses predicted local evidence, not gold filtering.
    out['candidate_transfer_diagnostic']={m:G.projected(d,hyp,own,ev,m) for m in MODES if not m.endswith('_diagnostic')}
    for mode in MODES:
        groups,diag=partition(d,n,sc,hyp,ev,mode,t)
        q=R.registry_metrics(d,groups,own)
        # Never use context-only diagnostic as a transfer authorization.
        q.update(graph=diag,transfer=G.projected(d,groups,own,ev,'multi_or_context'),review=review(d,groups,own,hyp,sc,t))
        out['policies'][mode]=q
    return out

def self_test():
    G.self_test()
    a=('a',0,1);b=('b',0,1);c=('c',0,1);nodes={m:'가' for m in (a,b,c)}
    attrs={};owner={};qs={};n={m:dict(strict={},wide={},team4={},role='staff',role4='staff',aff='unit') for m in nodes}
    for m,p,val in [(a,'1','X'),(b,'1','X'),(c,'2','Z')]:
        v=(m[0],'account_number',2,3);attrs[v]=('account_number',val);owner[v]=p;qs[len(qs)]=dict(v=v,selected=(m,),score=.99,gap=.99);n[m]['strict']={'account_number':{val}}
    d=dict(nodes=nodes,truth={a:'1',b:'1',c:'2'},attrs=attrs,owner=owner,local={m:{m} for m in nodes},inputs={m[0]:{'text':m[0]} for m in nodes},queries=qs,model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    ev=Evidence(d,lambda x,y:False,set(),n);sc={E.edge(x,y):.99 for x,y in combinations(nodes,2)};hyp={a:set(nodes)}
    R.need(not ev.support(a,b,None,'contact') and ev.support(a,b,None,'any_attribute') and ev.support(a,b,None,'multi_or_context'),'OR_ACCOUNT')
    R.need(not ev.support(a,b,('account_number','X'),'multi_or_context'),'TARGET_EXCLUSION')
    g,_=partition(d,n,sc,hyp,ev,'multi_or_context',.3);R.need(R.index_groups(g)[a]==R.index_groups(g)[b]!=R.index_groups(g)[c],'PARTITION')
    R.need(len(local_links(d,{'nodes':n},ev)['screened_rule_any'])==3,'LOCAL_RULE_AGREEMENT')
    d2=dict(d,truth={a:'1',b:'2',c:'3'},owner={v:'x' for v in attrs});g2,_=partition(d2,n,sc,hyp,ev,'multi_or_context',.3);R.need(g==g2,'GOLD_IN_POLICY')
    z=evaluate(d,n,{'nodes':n},sc,hyp,set(),lambda x,y:False,.3);R.need(z['policies']['multi_or_context']['review']['retained_mentions']==3,'RETENTION')
    emit('SELF_TEST',passed=True)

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
            r=evaluate(d,n,base[scope],sc,hyp,flags,suffix,threshold);r['candidate_baseline']=baseline
            out['results'][scope+'/'+label]=r
            emit('RESULT',scope=scope,policy=label,ownership=r['ownership'],local_coreference=r['local_coreference'],policies={k:dict(identity=v['identity']['cross_doc'],dictionary=v['dictionary'],transfer=v['transfer'],review=v['review']) for k,v in r['policies'].items()})
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,automatic_supported_not_verified=True,local_coreference_candidate_only=True,or_policy_diagnostic=True);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
