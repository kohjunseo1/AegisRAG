"""Compare frozen GB and Rank Guard partitions; no model/DB writes.
Disagreement is a review signal, not a proof of identity or separation.
"""
import argparse
from collections import Counter,defaultdict
from itertools import combinations
import json,time
from pathlib import Path


def pairset(groups,cross=True):
    return {p for g in groups for p in combinations(sorted(g),2) if not cross or p[0][0]!=p[1][0]}


def compare(gb,rank,truth,names):
    universe=set(truth)
    for gs in (gb,rank):
        flat=[m for g in gs for m in g]
        if set(flat)!=universe or len(flat)!=len(universe):raise ValueError('PARTITION_DRIFT')
    gg=defaultdict(set);nn=defaultdict(set)
    for m,p in truth.items():gg[p].add(m);nn[names[m]].add(p)
    positive=pairset(gg.values());a,b=pairset(gb),pairset(rank)
    cohorts={'all':lambda x,y:True,'homonym':lambda x,y:names[x]==names[y] and len(nn[names[x]])>1,'different_name':lambda x,y:names[x]!=names[y]}
    out={}
    for k,fn in cohorts.items():
        p={v for v in positive if fn(*v)};old={v for v in a if fn(*v)};new={v for v in b if fn(*v)}
        out[k]={'gb_tp':len(old&p),'gb_fp':len(old-p),'gb_fn':len(p-old),'rank_tp':len(new&p),'rank_fp':len(new-p),'rank_fn':len(p-new),
                'retained_true':len(old&new&p),'retained_false':len((old&new)-p),'added_true':len((new-old)&p),'added_false':len((new-old)-p),'removed_true':len((old-new)&p),'removed_false':len((old-new)-p)}
    gm={m:i for i,g in enumerate(gb) for m in g}
    flagged=[g for g in rank if len({gm[m] for m in g})>1]
    review_pairs=pairset(flagged)
    out['partition_disagreement_review']={'flagged_groups':len(flagged),'total_groups':len(rank),'flagged_mentions':sum(map(len,flagged)), 'mixed_groups_flagged':sum(len({truth[m] for m in g})>1 for g in flagged),'mixed_groups_total':sum(len({truth[m] for m in g})>1 for g in rank),'false_pairs_in_flagged':len(review_pairs-positive),'true_pairs_in_flagged':len(review_pairs&positive),'false_pairs_outside_flagged':len((b-positive)-review_pairs)}
    return out


def self_test():
    a,b,c,d=[(s,0,1) for s in 'abcd'];truth={a:1,b:1,c:2,d:2};names=dict.fromkeys(truth,'x')
    r=compare([{a,c},{b},{d}],[{a,b,c},{d}],truth,names)
    assert r['homonym']['retained_false']==1 and r['homonym']['added_true']==1 and r['homonym']['added_false']==1
    assert r['partition_disagreement_review']['false_pairs_in_flagged']==2
    r=compare([{a,c},{b,d}],[{a,b},{c,d}],truth,names)
    assert r['all']['removed_false']==2 and r['all']['added_true']==2 and r['all']['rank_fp']==0
    print('V7_ER_STAGE_ATTRIBUTION_SELF_TEST_PASS',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--bundle',type=Path);p.add_argument('--self-test',action='store_true');args=p.parse_args();self_test()
    if args.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    start=time.perf_counter()
    E.require(args.bundle is not None and args.bundle.resolve().is_relative_to(E.AUDIT.resolve()),'BUNDLE_PATH')
    docs=E.EVAL/'holdout_labeled.jsonl';E.require(E.sha(docs)==E.DOC_SHA,'SOURCE_HASH')
    rows,key,ready=read_detected(docs)
    z=json.loads(args.bundle.read_text());E.require(z['schema']=='v7_a187_comparison_v1' and z['document_hashes']==ready and all(z[k] is False for k in ('db_writes','restore_authorized','external_transfer_approved')),'BUNDLE')
    names={}
    for d,t,es in rows:
        for e in es:
            if e['label']=='person':
                a,b=e['start'],e['end'];names[d,a,b]=make_hmac_token(key,'person',t[a:b])[1]
    gb=[set(map(tuple,g)) for g in z['candidates']['gb_cluster_holder']['groups']];rank=[set(map(tuple,g)) for g in z['candidates']['rank_guard_holder']['groups']]
    persons=E.EVAL/'holdout_persons_gold.jsonl';E.require(E.sha(persons)==E.PERSON_SHA,'PERSON_HASH')
    pg={str(x['id']):x['persons'] for x in E.jsonl(persons)}
    truth={(d,e['start'],e['end']):e['person_id'] for d in ready for e in pg[d]}
    E.require(set(names)==set(truth),'SPAN_DRIFT')
    print('V7_ER_STAGE_ATTRIBUTION_RESULT',json.dumps(dict(documents=len(ready),results=compare(gb,rank,truth,names),seconds=round(time.perf_counter()-start,3),db_writes=False,external_calls=0,model_forward_calls=0,serving_changed=False,independent_test=False,scope='A187_frozen_partition_transition_audit_not_edge_trace'),ensure_ascii=False),flush=True)


if __name__=='__main__':main()
