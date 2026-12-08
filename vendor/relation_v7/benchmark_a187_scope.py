#!/usr/bin/env python3
"""Frozen scope verification: A187 + Synth3 development transfer, occurrence-level O4.
No A187 fitting, no blind data, no DB writes or authorization. All outputs aggregated.
"""
import argparse, os, sys, json, time, secrets, re
from pathlib import Path
from collections import Counter, defaultdict
from threadpoolctl import threadpool_limits
import benchmark_a187_frozen as B
import benchmark_epr18e6_profile as H
import benchmark_epr18e5_global as G
import benchmark_epr18e4_identifiability as I
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
need=R.need
# Existing O3/O4 scope decisions, not dataset labels. Keep unknown distinct from negative.
VETO={'nonperson_scope','ambiguous_or_negated','quoted_scope','prior_scope_change','mail_scope_conflict','multiple_recipients','explicit_conflict','proposal_conflict'}
# Existing O4 transaction-field vocabulary expanded by ordinary transaction roles.
# Match a bounded field label, not arbitrary occurrences in a document.
TX=re.compile(r'^(?:(?:출금|입금|환급|환불|정산|수납|결제|송금|이체|수수료|대금)\s*(?:용\s*)?계좌(?:번호)?|(?:destination|settlement|payment|refund|fee|transfer|debit|credit)\s+account(?:\s+number)?)$',re.I)
FIELD=re.compile(r'^\s*(?:[-·•]\s*|\d+[.)]\s*)?([^:：\n]{1,40})\s*[:：]\s*')

def scope_reason(lab,reason,strict,field):
    if reason in VETO and not strict:return reason
    if lab=='account_number' and field and TX.fullmatch(field.strip()) and not strict:return 'transaction_field'
    return None

def occurrence_rules(d,own,token,refine):
    rows=defaultdict(list);loc=R.index_groups(d['local']);strong={};blocked={};holder_unknown=set();reasons=Counter()
    for m in d['nodes']:rows[m[0]].append(('person',m[1],m[2]))
    for v in d['attrs']:rows[v[0]].append(v[1:])
    for did,items in sorted(rows.items()):
        text=d['inputs'][did]['text'];records=[]
        for lab,a,b in sorted(items,key=lambda x:(x[1],x[2],x[0])):
            t,norm=token(None,lab,text[a:b]);records.append(dict(label=lab,start=a,end=b,token=t,normalized=norm))
        if not any(e['label']=='person' for e in records):continue
        ss,_,_,modes,strict,_=refine(text,records,own)
        ns=[(did,s['checks'][0]['start'],s['checks'][0]['end']) for s in ss];need(set(ns)=={m for m in d['nodes'] if m[0]==did},'RULE_MENTION_PARITY')
        for e in records:
            lab,a,b=e['label'],e['start'],e['end'];v=(did,lab,a,b)
            if lab=='person':continue
            j,why=strict[lab,a,b];_,oldwhy=modes['O3B_explicit_scope'][lab,a,b]
            if j is not None:
                # exact occurrence, not same-value lookup across document
                strong[v]=tuple(sorted(d['local'][loc[ns[j]]]))
            start=text.rfind('\n',0,a)+1;end=text.find('\n',a);end=len(text) if end<0 else end
            hit=FIELD.match(text[start:end]);field=hit.group(1) if hit and start+hit.end()<=a else None
            r=scope_reason(lab,why,j is not None,field) or scope_reason(lab,oldwhy,j is not None,field)
            if r:blocked[v]=r;reasons[r]+=1
            if lab=='account_number' and j is None:holder_unknown.add(v)
    need(not(set(strong)&set(blocked)),'RULE_CONFLICT');return strong,blocked,holder_unknown,dict(reasons)

def choose(screen,best,strong,blocked,holder_unknown):
    """Explicit rules do not magically prove ownership; disagreement abstains.
    Conservative account-holder policy is separate ablation, not blanket deletion.
    """
    def veto(x,extra=()):return {v:ms for v,ms in x.items() if v not in blocked and v not in extra}
    def hybrid(x,extra=()):
        z=veto(x,extra)
        for v,ms in strong.items():
            if v in blocked or v in extra:continue
            # If the less restrictive F2 candidate disagrees, do not override silently.
            if v in best and set(best[v])!=set(ms):z.pop(v,None);continue
            z[v]=ms
        return z
    return {'screened':screen,'best_f1':best,'O4_explicit':strong,
        'screened_scope':veto(screen),'best_scope':veto(best),
        'screened_scope_rescue':hybrid(screen),'best_scope_rescue':hybrid(best),
        'screened_holder_rescue':hybrid(screen,holder_unknown),'best_holder_rescue':hybrid(best,holder_unknown)}

def evaluate(d,b,ranked,statuses,fit,suffix,own,token,refine,scope):
    n,ps,fs=C.design(d,b,suffix,'confidence');sc=C.scores_for(fit,(n,ps,fs)) if ps else {};_,_,flags=D.repair(d,ranked,suffix);flags['union'].update(set(d['attrs'])-set(ranked));ev=F.Fusion(d,suffix,flags['union'],n,sc=sc,t=.3);screen=P.local_links(d,b,ev)['screened'];best=R.proposals(d,'best_f1');f=H.features(d);h=E.cluster(n,sc,.5,True)
    fixed,diag=H.signed_graph(n,sc,h,f,{m:vs-ev.amb for m,vs in I.evidence(d,screen).items()},.5,'rank_guard',24,.75)
    check=G.report(d,fixed,screen,h);expected={'A187':(2034,34,175,237,34,57),'Synth3':(2872,236,163,564,7,176)}[scope];z=check['identity'];q=R.own_score(d,screen);need(tuple(q[k] for k in ('tp','fp','fn'))==expected[3:],'OWNERSHIP_BASELINE_DRIFT_'+scope);graph_parity=tuple(z[k] for k in ('tp','fp','fn'))==expected[:3];gb=E.pair_score(d['truth'],E.pairs_for(h))['cross_doc'];need(tuple(gb[k] for k in ('tp','fp','fn'))=={'A187':(1677,42,532),'Synth3':(2614,367,421)}[scope],'GB_BASELINE_DRIFT_'+scope);B.emit('RANK_GUARD_PARITY',scope=scope,matched=graph_parity,expected=list(expected[:3]),actual=[z[k] for k in ('tp','fp','fn')])
    strong,blocked,holder,reasons=occurrence_rules(d,own,token,refine);policies=choose(screen,best,strong,blocked,holder);out={}
    # Gold enters only reporting below. Score each policy with frozen identity first;
    # recompute graph only for changed positive evidence, keeping GB scores fixed.
    visible={(m[0],p) for m,p in d['truth'].items()}
    goldlinks={v:tuple(sorted(m for m,p in d['truth'].items() if m[0]==v[0] and p==d['owner'][v])) for v in d['attrs'] if (v[0],d['owner'][v]) in visible}
    oracle=R.registry_metrics(d,fixed,goldlinks)['dictionary'];goldgroups=defaultdict(set)
    for m,p in d['truth'].items():goldgroups[p].add(m)
    for name,links in policies.items():
        q=R.own_score(d,links);q['pending_docs']=len({v[0] for v in set(d['attrs'])-set(links)});q['removed_screened']=len(set(screen)-set(links));q['added_screened']=len(set(links)-set(screen));q['changed_owner']=sum(set(links[v])!=set(screen[v]) for v in set(links)&set(screen));q['by_type']={}
        for lab in sorted({v[1] for v in d['attrs']}):
            vs={v for v in d['attrs'] if v[1]==lab};p={v:ms for v,ms in links.items() if v in vs};tp=sum(all(d['truth'][m]==d['owner'][v] for m in ms) for v,ms in p.items());q['by_type'][lab]=R.metric(tp,len(p)-tp,sum((v[0],d['owner'][v]) in visible for v in vs)-tp)
        if statuses:q.update(assigned_nonperson=sum(statuses[v]=='EVENT_OR_ORG' for v in links),assigned_uncertain=sum(statuses[v]=='UNCERTAIN' for v in links))
        r=G.report(d,fixed,links,h);r['homonym']=R.registry_metrics(d,fixed,links)['homonym_cross_doc'];out[name]=dict(ownership=q,fixed_rank_guard=r,oracle_identity_dictionary=R.registry_metrics(d,goldgroups,links)['dictionary']);B.emit('SCOPE_POLICY',scope=scope,policy=name,ownership=q,dictionary=r['dictionary_hypothesis_only'])
    # Only predeclared combined policies re-optimize; no label-driven winner selection.
    for name in ('screened_scope_rescue','best_scope_rescue','screened_holder_rescue','best_holder_rescue','O4_explicit'):
        links=policies[name];evidence=I.evidence(d,links);amb=set(ev.amb);inv=defaultdict(set);loc=R.index_groups(d['local'])
        for m,vs in evidence.items():
            for v in vs:inv[v].add(loc[m])
        for v,ks in inv.items():
            if len({k[0] for k in ks})<len(ks) or any(not ev.compat(a,b) for a,b in __import__('itertools').combinations(ks,2)):amb.add(v)
        groups,gdiag=H.signed_graph(n,sc,h,f,{m:vs-amb for m,vs in evidence.items()},.5,'rank_guard',24,.75);r=G.report(d,groups,links,h);r['homonym']=R.registry_metrics(d,groups,links)['homonym_cross_doc'];r['diagnostics']=gdiag;out[name]['reweighted_rank_guard']=r;B.emit('SCOPE_GRAPH',scope=scope,policy=name,identity=r['identity'],dictionary=r['dictionary_hypothesis_only'])
    return dict(documents=len(d['inputs']),mentions=len(d['nodes']),attributes=len(d['attrs']),rank_guard_baseline_parity=graph_parity,rank_guard_baseline_solver=diag,scope_veto_reasons=reasons,strict_occurrences=len(strong),account_holder_unknown=len(holder),fixed_graph_oracle_ownership_dictionary=oracle,oracle_identity_and_ownership_dictionary=R.registry_metrics(d,goldgroups,goldlinks)['dictionary'],policies=out)

def self_test():
    H.self_test();a=('a',0,1);b=('a',2,3);v=('a','account_number',4,5);w=('a','email',6,7);x=('a','phone_number',8,9)
    need(scope_reason('account_number','no_explicit_scope',False,'출금 계좌')=='transaction_field','TX_VETO');need(scope_reason('account_number','no_explicit_scope',True,'출금 계좌') is None,'EXPLICIT_HOLDER');need(scope_reason('account_number','no_explicit_scope',False,'계좌번호') is None,'NO_TYPE_ONLY_VETO');need(scope_reason('email','nonperson_scope',False,None)=='nonperson_scope','ORG_VETO')
    z=choose({v:(a,),w:(a,)},{v:(a,),w:(a,)},{w:(b,),x:(a,)},{v:'transaction_field'},{v});need(z['screened_scope_rescue']=={x:(a,)},'CONFLICT_AND_RESCUE');need(z['screened']=={v:(a,),w:(a,)},'INPUT_UNCHANGED');B.emit('SCOPE_SELF_TEST',passed=True)

def main(a):
    self_test()
    if a.self_test:return
    # Reuse the actual previously executed A187 entrypoint, replacing only reporting.
    def report(d,b,ranked,statuses,fit,suffix,t4):
        from starter.s2_pseudonymizer import make_hmac_token
        from tools.benchmark_s2_ownership_o4 import refine,nodes_for
        from tools.benchmark_s2_identity_graph import team_source
        own=team_source(False);secret=secrets.token_bytes(32)
        def token(_,lab,val):return make_hmac_token(secret,lab,val)
        # Reuse original A187 HMAC tokens for rules; only normalized names are required
        # but strict O4 uses within-doc token equality. Same normalization, new secret.
        result={'A187':evaluate(d,b,ranked,statuses,fit,suffix,own,token,refine,'A187')}
        p=json.loads(a.data.read_text());_,_,models=A.load(a.scores);model=models[R.MODEL];probs=C.score_all(a,p,model);s='synth3';old=E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,False);orig=E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]);k='synth3_original';sd,sb=C.join_scope(p['sets'][k],orig,old,probs[k],token,model);sr=D.relation_candidates(sd,p['sets'][k],probs[k]);result['Synth3']=evaluate(sd,sb,sr,None,fit,suffix,own,token,refine,'Synth3');return result
    B.report_scope=report;B.main(a)

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','documents','persons','reference','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--allow-download',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();need(a.self_test or all(getattr(a,k) for k in ('data','scores','checkpoint','cache','documents','persons','reference','out')),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
