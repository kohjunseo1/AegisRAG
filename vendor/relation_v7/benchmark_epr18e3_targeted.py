#!/usr/bin/env python3
"""Targeted cluster audit on frozen development scores. No identity/PII authorization.
Gold is used only after ranking for diagnostic metrics and oracle ceilings.
"""
from collections import Counter, defaultdict
from itertools import combinations, product
import math
import benchmark_epr18e2b_ambiguity as B
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18e_stability as S
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E


def partition_pairs(groups):
    return {p for p in E.pairs_for(groups) if p[0][0]!=p[1][0]}


def profile(d,n,ev,sc,ms):
    """Observed pair-level flags within a predicted group; no gold, no raw output."""
    ks=sorted({ev.loc[m] for m in ms}); cnt=Counter(); pair_flags={}; pair_score={}
    for a,b in combinations(ks,2):
        if a[0]==b[0]:
            cnt['same_doc_separate']+=1; continue
        labs=set(); common=ev.matched(a,b)
        for lab in F.TYPES:
            x={v for l,v in ev.ev[a]-ev.amb if l==lab}; y={v for l,v in ev.ev[b]-ev.amb if l==lab}
            if x and y and not x&y: labs.add(lab)
        roles=any(E.role_cmp(n[x][k],n[y][k])[1] for x,y in product(d['local'][a],d['local'][b]) for k in ('role','role4'))
        aff=any(E.role_cmp(n[x]['aff'],n[y]['aff'])[1] for x,y in product(d['local'][a],d['local'][b]))
        rrn=F.TYPES[2] in labs
        flags=set('disjoint_'+lab for lab in labs)
        if roles:flags.add('role_diff')
        if aff:flags.add('aff_diff')
        if common:flags.add('direct_match')
        if not common and labs:flags.add('unmatched_disjoint')
        if not common and len(labs)>=2:flags.add('multi_disjoint')
        if not common and labs and (roles or aff):flags.add('disjoint_context')
        if rrn:flags.add('screened_rrn_diff')
        if not common and roles and aff:flags.add('role_aff_diff')
        p=E.edge(a,b);pair_flags[p]=flags;pair_score[p]=ev.min_score(a,b)
        cnt.update(flags);cnt['compared']+=1
    # profile evidence is only a risk indication; repeated mutable values may change.
    return ks,cnt,pair_flags,pair_score


def risk_rank(cnt,sz,bridge_parts,mode):
    den=max(1,cnt['compared']); risk=cnt['multi_disjoint']+cnt['disjoint_context']+cnt['role_aff_diff']
    if mode=='conflict_count':return (cnt['screened_rrn_diff']>0,risk,cnt['unmatched_disjoint'],cnt['same_doc_separate'],sz)
    if mode=='conflict_rate':return (cnt['screened_rrn_diff']>0,risk/den,cnt['unmatched_disjoint']/den,cnt['same_doc_separate'],sz)
    if mode=='fragmentation':return (cnt['screened_rrn_diff']>0,bridge_parts>1,risk/den,bridge_parts,cnt['unmatched_disjoint']/den,sz)
    raise ValueError(mode)


def split_selected(hyp,base,selected):
    # Intersect with Bridge only inside flagged GB groups; no forced new merges.
    loc=R.index_groups(base); out={}
    for k,ms in hyp.items():
        if k not in selected:out[min(ms)]=set(ms);continue
        parts=defaultdict(set)
        for m in ms:parts[loc[m]].add(m)
        for part in parts.values():out[min(part)]=part
    return out


def constrained_split(d,n,ev,sc,hyp,t,mode):
    """Recluster inside each original GB group. Direct evidence first, then model.
    Conflict rules are diagnostic, not confirmed identity constraints except observed
    RRN disagreements; even that is contingent on correct ownership.
    """
    out={};counts=Counter()
    for ms in hyp.values():
        # Keep existing mention unit as the vertex. Do not force G3 local groups
        # across separate GB clusters. All cross-mention scores checked.
        u=E.Groups(ms); _,_,pf,_=profile(d,n,ev,sc,ms)
        def blocked(a,b):
            if a[0]==b[0] and ev.loc[a]!=ev.loc[b]:return mode!='rrn_only'
            flags=pf.get(E.edge(ev.loc[a],ev.loc[b]),set())
            if 'screened_rrn_diff' in flags:return True
            if mode=='multi_conflict':return 'multi_disjoint' in flags
            if mode=='corroborated_conflict':return 'multi_disjoint' in flags or 'disjoint_context' in flags
            return False
        edges=[]
        for a,b in combinations(sorted(ms),2):
            s=sc.get(E.edge(a,b),-1.)
            if s<t or E.rrn_conflict(n[a],n[b]) or blocked(a,b):continue
            direct=bool(ev.matched(ev.loc[a],ev.loc[b])) if a[0]!=b[0] else ev.loc[a]==ev.loc[b]
            edges.append((a,b,s,direct))
        for a,b,s,direct in sorted(edges,key=lambda z:(-int(z[3]),-z[2],z[0],z[1])):
            x,y=u.find(a),u.find(b)
            if x==y:continue
            if any(sc.get(E.edge(i,j),-1.)<t or E.rrn_conflict(n[i],n[j]) or blocked(i,j) for i,j in product(u.members[x],u.members[y])):
                counts['blocked']+=1;continue
            u.join(x,y)
        for part in u.members.values():out[min(part)]=part
    return out,dict(counts)


def audit(d,n,old,sc,flags,suffix,t):
    hyp=E.cluster(n,sc,t,True);ev=F.Fusion(d,suffix,flags,n,sc=sc,t=t);F.attach_rules(ev,old)
    own=P.local_links(d,old,ev)['screened'];S.restrict(ev,own)
    base,_=F.partition(d,n,sc,hyp,ev,'bridge_any',t);loc=R.index_groups(base)
    observed={}; gold={}; truth=d['truth']; hpair=partition_pairs(hyp)
    for k,ms in hyp.items():
        ks,cnt,pf,ps=profile(d,n,ev,sc,ms)
        if len({m[0] for m in ms})<2:continue
        observed[k]=(cnt,len(ms),len({loc[m] for m in ms}))
        pp=partition_pairs({k:ms}); fp=sum(truth[a]!=truth[b] for a,b in pp)
        gold[k]=dict(tp=len(pp)-fp,fp=fp,mixed=len({truth[m] for m in ms})>1,mentions=len(ms),docs=len({m[0] for m in ms}))
    def result(groups):
        R.need(set(R.index_groups(groups))==set(d['nodes']),'RETENTION'); pp=partition_pairs(groups)
        R.need(pp<=hpair,'UNEXPECTED_NEW_CROSS_PAIR')
        r=R.registry_metrics(d,groups,own)
        return dict(identity=r['identity']['cross_doc'],clusters=r['clusters'],dictionary_hypothesis_only=r['dictionary'],removed_tp=sum(truth[a]==truth[b] for a,b in hpair-pp),removed_fp=sum(truth[a]!=truth[b] for a,b in hpair-pp))
    totalfp=sum(z['fp'] for z in gold.values()); mixed={k for k,z in gold.items() if z['mixed']}
    rankings={}; rows=[]
    for mode in ('conflict_count','conflict_rate','fragmentation'):
        order=sorted(observed,key=lambda k:(risk_rank(*observed[k],mode),k),reverse=True); curve=[]
        for size in sorted({0,min(5,len(order)),min(10,len(order)),min(15,len(order)),min(20,len(order)),min(30,len(order)),len(order)}):
            sel=set(order[:size]); captured=sum(gold[k]['fp'] for k in sel)
            curve.append(dict(review_groups=size,review_mentions=sum(gold[k]['mentions'] for k in sel),review_documents=len({m[0] for k in sel for m in hyp[k]}),mixed_captured=len(sel&mixed),error_pairs_captured=captured,error_capture=captured/totalfp if totalfp else None,normal_pairs_in_review=sum(gold[k]['tp'] for k in sel),fallback_bridge=result(split_selected(hyp,base,sel))))
        rankings[mode]=curve
        # Rank required to capture all mixed groups: evaluation diagnostic only.
        rankings[mode+'_all_mixed_rank']=max((i+1 for i,k in enumerate(order) if k in mixed),default=0)
    # Oracle review *selection* is not deployable; fallback split is still observed evidence only.
    oracle=result(split_selected(hyp,base,mixed))
    for k in sorted(gold,key=lambda k:(-gold[k]['fp'],k)):
        c,sz,parts=observed[k]; rows.append(dict(case=len(rows)+1,**gold[k],bridge_parts=parts,observed_flags=dict(c)))
    # pair-level flags on predicted GB pairs (not block-level flags).
    strata=defaultdict(Counter)
    for ms in hyp.values():
        _,_,pf,_=profile(d,n,ev,sc,ms)
        for a,b in partition_pairs({0:ms}):
            fs=pf.get(E.edge(ev.loc[a],ev.loc[b]),set()); key='true' if truth[a]==truth[b] else 'false'
            for f in fs or {'no_pair_flag'}:strata[f][key]+=1
    repairs={}
    for mode in ('rrn_only','multi_conflict','corroborated_conflict'):
        g,diag=constrained_split(d,n,ev,sc,hyp,t,mode); repairs[mode]=dict(result(g),graph=diag)
        dd=dict(d,truth={m:str(i) for i,m in enumerate(d['nodes'])},owner={v:'x' for v in d['attrs']});gg,_=constrained_split(dd,n,ev,sc,hyp,t,mode);R.need(S.sig(g)==S.sig(gg),'GOLD_IN_SPLIT')
    baseline=result(hyp); b=baseline['identity']
    # Baseline parity for the exact previously evaluated S3 scope.
    if len(d['nodes'])==890 and len(d['inputs'])==300:
        R.need((b['tp'],b['fp'],b['fn'])==((2614,367,421) if t==.5 else (2733,400,302)),'BASELINE_DRIFT')
    B.emit('TARGETED_RESULT',threshold=t,baseline=b,mixed_groups=len(mixed),repairs={k:v['identity'] for k,v in repairs.items()},oracle_fallback=oracle['identity'])
    return dict(baseline=baseline,bridge=R.registry_metrics(d,base,own)['identity']['cross_doc'],cross_doc_groups=len(gold),mixed_cross_doc_groups=len(mixed),oracle_mixed_selection_fallback=oracle,rankings=rankings,pair_level_flags={k:dict(v) for k,v in strata.items()},group_cases_anonymous=rows,repairs=repairs,ownership=R.own_score(d,own),weak_links_authorized=False)


def self_test():
    a,b,c=[(x,0,1) for x in 'abc']; h={a:{a,b,c}}; base={a:{a,b},c:{c}}
    R.need(split_selected(h,base,set())==h,'KEEP');R.need(split_selected(h,base,{a})==base,'SPLIT')
    R.need(risk_rank(Counter(compared=2,multi_disjoint=1),3,2,'conflict_count')>risk_rank(Counter(compared=2),3,2,'conflict_count'),'RISK_RANK')
    # Same name with two disjoint attributes: direct A-B preserved, C split.
    nodes={m:'가' for m in (a,b,c)}; attrs={}; owner={}; queries={}; n={m:dict(strict={},wide={},team4={},role='staff',role4='staff',aff='unit') for m in nodes}
    for m,pid,vals in [(a,'p',[('email','X'),('account_number','Y')]),(b,'p',[('email','X'),('account_number','Y')]),(c,'q',[('email','Z'),('account_number','W')])]:
        for j,v in enumerate(vals):
            key=(m[0],v[0],2+j*2,3+j*2);attrs[key]=v;owner[key]=pid;queries[len(queries)]=dict(v=key,selected=(m,),score=.99,gap=.8);n[m]['strict'][v[0]]={v[1]}
    d=dict(nodes=nodes,truth={a:'p',b:'p',c:'q'},local={m:{m} for m in nodes},attrs=attrs,owner=owner,queries=queries,inputs={m[0]:{'text':m[0]} for m in nodes},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    sc={E.edge(x,y):.99 for x,y in combinations(nodes,2)};ev=F.Fusion(d,lambda x,y:False,set(),n,sc=sc,t=.3)
    g,_=constrained_split(d,n,ev,sc,h,.3,'multi_conflict');R.need(S.sig(g)==S.sig(base),'TARGETED_CONFLICT_SPLIT')
    dd=dict(d,truth={a:'p',b:'q',c:'p'},owner={v:'unknown' for v in attrs});gg,_=constrained_split(dd,n,ev,sc,h,.3,'multi_conflict');R.need(S.sig(g)==S.sig(gg),'GOLD_IN_DECISION')
    # Full audit of a tiny fixture, not real model inference.
    r=audit(d,n,{'nodes':n},sc,set(),lambda x,y:False,.3);R.need(r['baseline']['identity']['fp']==2 and r['repairs']['multi_conflict']['identity']['fp']==0,'FIXTURE_AUDIT')
    print('EPR18E3_SELF_TEST passed',flush=True)

if __name__=='__main__':
    # Reuse exactly the E2B pinned input preparation and cached scores. Its main
    # only expects a policies dictionary for logging and parity; supply the
    # original diagnostic fields as well. No retraining except the same GB fit.
    import argparse, os
    from pathlib import Path
    from threadpoolctl import threadpool_limits
    old_audit=B.audit;old_test=B.self_test
    def combined(*args):
        r=old_audit(*args); r['targeted']=audit(*args);return r
    def tests():old_test();self_test()
    B.audit=combined;B.self_test=tests
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):B.main(a)
    if not a.self_test:print('EPR18E3_COMPLETE',flush=True)
