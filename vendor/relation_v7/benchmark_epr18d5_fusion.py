#!/usr/bin/env python3
"""D5: frozen-score generalized evidence fusion; development only, no DB or new holdout.
Gate-only ablation: relation and GB scores are unchanged. No production authorization.
"""
import argparse, os, sys, time, json, secrets
from pathlib import Path
from collections import defaultdict, Counter
from itertools import combinations, product
import benchmark_epr18d4_selective as P
import benchmark_epr18d3_registry as G
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**kw): R.emit('EPR18D5_'+tag,**kw)
TYPES=('phone_number','email','resident_registration_number','address','account_number','card_number')
MODES=('any_attribute','two_types','three_types','two_or_corroborated','any_competition','two_or_corroborated_competition','bridge_any','bridge_two_or_corroborated')
class Fusion(P.Evidence):
    def __init__(self,d,suffix,flags,n,excluded=(),sc=None,t=.5):
        super().__init__(d,suffix,flags,n); self.excluded=set(excluded); self.sc=sc or {};self.t=t
        self.quality=defaultdict(dict)
        qs={q['v']:q for q in d['queries'].values()}
        for v,ms in self.accept.items():
            k=self.loc[ms[0]];val=d['attrs'][v];q=qs[v]; old=self.quality[k].get(val,(0.,0.));self.quality[k][val]=max(old,(q['score'],q['gap']))
        self.rule_agreement=set() # filled from frozen legacy rules
        self.by_doc=defaultdict(list)
        for k in d['local']:self.by_doc[k[0]].append(k)
    def matched(self,a,b,val=None):
        return {v for v in (self.ev[a]&self.ev[b])-{val}-self.amb if v[0] in TYPES and v[0] not in self.excluded}
    def common(self,a,b,val=None):return {v[0] for v in self.matched(a,b,val)}
    def valid(self,a,b):
        return a[0]!=b[0] and self.compat(a,b) and not self.conflict(a,b) and self.d['inputs'][a[0]]['text']!=self.d['inputs'][b[0]]['text']
    def min_score(self,a,b):return min(self.sc.get(E.edge(x,y),-1.) for x,y in product(self.d['local'][a],self.d['local'][b]))
    def competition(self,a,b,val=None):
        # Competing same-document candidate with the same usable evidence or a comparably high ER score.
        # Cannot detect all same-name sharing across unrelated documents.
        for x,y in ((a,b),(b,a)):
            s=self.min_score(x,y)
            for z in self.by_doc[y[0]]:
                if z==y or not self.valid(x,z):continue
                if self.matched(x,z,val) or self.min_score(x,z)>=max(self.t,s-.05):return True
        return False
    def support(self,a,b,val,mode):
        if not self.valid(a,b):return False
        if mode in P.MODES and mode!='any_attribute':
            # baseline contact etc; use type-exclusion aware common() above
            return super().support(a,b,val,mode)
        vals=self.matched(a,b,val); labs={v[0] for v in vals}
        if not labs:return False
        if mode in ('any_attribute','bridge_any'):return True
        if mode=='two_types':return len(labs)>=2
        if mode=='three_types':return len(labs)>=3
        # No preferred attribute type. One match needs stronger RE agreement and role+affiliation.
        # Evidence frequency is measured as competing local groups per document, not raw mention frequency.
        if mode in ('two_or_corroborated','two_or_corroborated_competition','bridge_two_or_corroborated'):
            q=any(min(self.quality[a][v][0],self.quality[b][v][0])>=.95 and min(self.quality[a][v][1],self.quality[b][v][1])>=.15 and (a,v) in self.rule_agreement and (b,v) in self.rule_agreement for v in vals)
            ok=len(labs)>=2 or (q and self.context(a,b))
            if not ok:return False
        elif mode!='any_competition':raise ValueError(mode)
        return not self.competition(a,b,val) if mode.endswith('_competition') else True

def attach_rules(ev,old):
    for k,vals in ev.ev.items():
        for v in vals:
            lab,tok=v
            for ch in ('strict','team4'):
                hits={ev.loc[m] for m,z in old['nodes'].items() if m[0]==k[0] and tok in z[ch].get(lab,set())}
                if hits=={k}:ev.rule_agreement.add((k,v))

def partition(d,n,sc,hyp,ev,mode,t):
    if not mode.startswith('bridge_'):return P.partition(d,n,sc,hyp,ev,mode,t)
    # Only directly supported edges can trigger a merge; all cross-pairs still
    # require compatible names, no RRN conflict, distinct docs, and frozen GB score.
    # Missing scores are not evidence. Never promote derived attributes.
    groups=d['local'];eligible={};compatible=set();cnt=Counter()
    for a,b in combinations(sorted(groups),2):
        if not ev.valid(a,b):continue
        pairs=list(product(groups[a],groups[b]));s=min(sc.get(E.edge(x,y),-1.) for x,y in pairs)
        if s<t or any(E.rrn_conflict(n[x],n[y]) for x,y in pairs):continue
        compatible.add(E.edge(a,b))
        if ev.support(a,b,None,mode):eligible[E.edge(a,b)]=s
    u=E.Groups(groups)
    for (a,b),s in sorted(eligible.items(),key=lambda z:(-z[1],z[0])):
        x,y=u.find(a),u.find(b)
        if x==y:continue
        cross=list(product(u.members[x],u.members[y]))
        if not all(E.edge(i,j) in compatible for i,j in cross):cnt['blocked_cross_pair']+=1;continue
        # Direct edges within a group are frozen; merging through a bridge is diagnostic.
        # No single member may be joined without a directly supported connection.
        cnt['bridge_merges']+=int(any(E.edge(i,j) not in eligible for i,j in cross));u.join(x,y)
    return {k:set().union(*(groups[x] for x in ms)) for k,ms in u.members.items()},dict(cnt,eligible_edges=len(eligible),compatible_edges=len(compatible))

def result(d,n,sc,hyp,ev,mode,t,own):
    groups,diag=partition(d,n,sc,hyp,ev,mode,t);r=R.registry_metrics(d,groups,own)
    # Transfer only with fresh direct evidence excluding the target value, independent of graph mode.
    r.update(graph=diag,transfer={m:G.projected(d,groups,own,ev,m) for m in ('any_attribute','two_types','two_or_corroborated','any_competition')},review=P.review(d,groups,own,hyp,sc,t))
    return r

def coverage(d,n,sc,ev,t):
    # Gold for aggregate evaluation only, after computing all eligibility.
    counts=defaultdict(lambda:Counter())
    for a,b in combinations(sorted(d['local']),2):
        if a[0]==b[0]:continue
        pairs=list(product(d['local'][a],d['local'][b]));labs=ev.common(a,b);key=str(len(labs));valid=ev.valid(a,b);passed=valid and ev.min_score(a,b)>=t and not any(E.rrn_conflict(n[x],n[y]) for x,y in pairs)
        for x,y in pairs:
            good=d['truth'][x]==d['truth'][y]
            if good:counts[key]['gold_true']+=1
            if passed:counts[key]['eligible_true' if good else 'eligible_false']+=1
    return {k:dict(v) for k,v in counts.items()}

def evaluate(d,n,old,sc,hyp,flags,suffix,t,ablate=True):
    ev=Fusion(d,suffix,flags,n,sc=sc,t=t);attach_rules(ev,old);links=P.local_links(d,old,ev);own=links['screened'];out=dict(ownership={k:R.own_score(d,v) for k,v in links.items()},policies={},evidence_count_coverage=coverage(d,n,sc,ev,t))
    for mode in MODES:out['policies'][mode]=result(d,n,sc,hyp,ev,mode,t,own)
    # Compare source ownership gates independently, retaining identical identity groups.
    groups,_=partition(d,n,sc,hyp,ev,'any_attribute',t)
    out['ownership_on_fixed_any_graph']={k:dict(registry=R.registry_metrics(d,groups,v),transfer=G.projected(d,groups,v,ev,'any_attribute'),review=P.review(d,groups,v,hyp,sc,t)) for k,v in links.items() if k in ('screened','screened_rule_any','screened_rule_both')}
    # IMPORTANT: above transfer still uses screened anchors. Diagnostic only.
    out['ablation_gate_only']={}
    if ablate:
        for excluded in [(l,) for l in TYPES]+[('phone_number','email'),TYPES]:
            ae=Fusion(d,suffix,flags,n,excluded,sc,t);attach_rules(ae,old)
            out['ablation_gate_only']['without_'+ '+'.join(excluded)]={m:result(d,n,sc,hyp,ae,m,t,own) for m in ('any_attribute','two_types','bridge_any')}
    return out

def self_test():
    P.self_test()
    a,b,c=[(x,0,1) for x in 'abc'];nodes={m:'가' for m in (a,b,c)};attrs={};qs={};owner={};n={m:dict(strict={},wide={},team4={},role='staff',role4='staff',aff='unit') for m in nodes}
    truth={m:'1' for m in nodes}
    for m,vals in [(a,[('phone_number','X'),('address','A')]),(b,[('phone_number','X'),('address','A'),('account_number','Y')]),(c,[('account_number','Y')])]:
        for j,v in enumerate(vals):
            k=(m[0],v[0],2+j*2,3+j*2);attrs[k]=v;owner[k]='1';qs[len(qs)]=dict(v=k,selected=(m,),score=.99,gap=.8);n[m]['strict'].setdefault(v[0],set()).add(v[1])
    d=dict(nodes=nodes,truth=truth,attrs=attrs,owner=owner,local={m:{m} for m in nodes},inputs={m[0]:{'text':m[0]} for m in nodes},queries=qs,model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    sc={E.edge(x,y):.99 for x,y in combinations(nodes,2)};hyp={a:set(nodes)};ev=Fusion(d,lambda x,y:False,set(),n,sc=sc,t=.3);attach_rules(ev,{'nodes':n})
    R.need(ev.support(a,b,None,'two_types') and not ev.support(b,c,None,'two_types'),'TWO_TYPES');R.need(not ev.support(a,b,('phone_number','X'),'two_types'),'EXCLUDE_TARGET');R.need(not ev.support(a,b,None,'three_types'),'THREE_TYPES')
    g,_=partition(d,n,sc,hyp,ev,'any_attribute',.3);h,_=partition(d,n,sc,hyp,ev,'bridge_any',.3);R.need(len(g)==2 and len(h)==1,'BRIDGE_TEST')
    low=dict(sc);low[E.edge(a,c)]=.1;ev2=Fusion(d,lambda x,y:False,set(),n,sc=low,t=.3);h2,_=partition(d,n,low,hyp,ev2,'bridge_any',.3);R.need(len(h2)==2,'BRIDGE_GB_GUARD')
    ex=Fusion(d,lambda x,y:False,set(),n,excluded=('phone_number','address'),sc=sc,t=.3);R.need(not ex.support(a,b,None,'any_attribute'),'ABLATION')
    d2=dict(d,truth={a:'1',b:'2',c:'3'},owner={v:'x' for v in attrs});ev3=Fusion(d2,lambda x,y:False,set(),n,sc=sc,t=.3);h3,_=partition(d2,n,sc,hyp,ev3,'bridge_any',.3);R.need(h3==h,'GOLD_IN_POLICY');R.need(E.pair_score(d2['truth'],E.pairs_for(h3))['cross_doc']['fp']==3,'BRIDGE_RISK_EXPOSED')
    # Any pair of distinct PII types has identical count semantics; no hardwired phone requirement.
    for l1,l2 in combinations(TYPES,2):
        ev.ev[a]={(l1,'v1'),(l2,'v2')};ev.ev[b]=set(ev.ev[a]);ev.amb=set()
        R.need(ev.support(a,b,None,'two_types'),'ALL_TYPE_PAIRS')
        R.need(not ev.support(a,b,(l1,'v1'),'two_types'),'ALL_TYPE_TARGET_EXCLUSION')
        ev.amb={(l2,'v2')};R.need(not ev.support(a,b,None,'two_types'),'AMBIGUOUS_VALUE_EXCLUDED')
    dup=dict(d,inputs={**d['inputs'],b[0]:{'text':d['inputs'][a[0]]['text']}})
    evdup=Fusion(dup,lambda x,y:False,set(),n,sc=sc,t=.3);R.need(not evdup.support(a,b,None,'any_attribute'),'DUPLICATE_TEXT_GUARD')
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
            r=evaluate(d,n,base[scope],sc,hyp,flags,suffix,threshold,ablate=(label=="val_selected"));r['candidate_baseline']=baseline
            out['results'][scope+'/'+label]=r
            emit('RESULT',scope=scope,policy=label,ownership=r['ownership'],policies={k:dict(identity=v['identity']['cross_doc'],dictionary=v['dictionary'],transfer=v['transfer']['any_attribute'],review=v['review']) for k,v in r['policies'].items()})
            if scope==te:
                q=r['policies']['any_attribute']['identity']['cross_doc'];R.need((q['tp'],q['fp'])==((504,0) if label=='fixed_05' else (520,0)),'D4_ANY_DRIFT')
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,automatic_supported_not_verified=True,local_coreference_candidate_only=True,or_policy_diagnostic=True,ablation_gate_only=True,bridge_diagnostic=True,policies_predeclared_no_s3_selection=True);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
