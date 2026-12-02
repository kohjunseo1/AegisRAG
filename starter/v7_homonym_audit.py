"""Stratified historical homonym audit. No model, API, writes to DB, or Gold in inference.
Existing READY offsets and graph are fixed. Names and person IDs are never printed.
"""
import argparse
from collections import defaultdict, Counter
from itertools import combinations
import json
import time

def audit(mentions, groups, truth, profiles):
    # mentions: exact normalized name by occurrence; groups: existing partition.
    # truth is evaluation-only. Unknown annotations must not count as negatives.
    membership={m:i for i,g in enumerate(groups) for m in g}
    assert set(membership)==set(mentions) and len(membership)==sum(map(len,groups))
    by_name=defaultdict(list)
    for m,n in mentions.items():by_name[n].append(m)
    totals=Counter();cases=[]
    for i,ms in enumerate(by_name.values(),1):
        known=[m for m in ms if m in truth]
        pids={truth[m] for m in known}
        if len(pids)<2:continue
        c=Counter()
        for a,b in combinations(known,2):
            if a[0]==b[0]:continue
            same=truth[a]==truth[b];linked=membership[a]==membership[b]
            c["tp" if same and linked else "fn" if same else "fp" if linked else "tn"]+=1
        totals.update(c)
        by_person=defaultdict(list)
        for m in known:by_person[truth[m]].append(m)
        role_sets=[set().union(*(set(profiles[m]["role"]) for m in mm)) for mm in by_person.values()]
        rank_sets=[set().union(*(set(profiles[m]["rank"]) for m in mm)) for mm in by_person.values()]
        cases.append(dict(case=i,mentions=len(ms),annotated_mentions=len(known),
                          gold_people=len(pids),candidate_groups=len({membership[m] for m in ms}),
                          cross_doc_pairs=dict(c),role_known_mentions=sum(bool(profiles[m]["role"]) for m in ms),
                          people_with_role=sum(bool(r) for r in role_sets),
                          people_with_rank=sum(bool(r) for r in rank_sets),
                          role_overlap_pairs=sum(bool(a&b) for a,b in combinations(role_sets,2)),
                          role_unknown_pairs=sum(not a or not b for a,b in combinations(role_sets,2)),
                          documents=len({m[0] for m in ms})))
    mixed=[]
    for i,g in enumerate(groups,1):
        p={truth[m] for m in g if m in truth}
        if len(p)<2:continue
        c=Counter()
        for a,b in combinations(sorted(g),2):
            if a not in truth or b not in truth or truth[a]==truth[b]:continue
            c["false_pairs"]+=1
            c["cross_doc_false_pairs"]+=a[0]!=b[0]
            c["same_name_false_pairs"]+=mentions[a]==mentions[b]
        mixed.append(dict(group=i,mentions=len(g),gold_people=len(p),
                          names=len({mentions[m] for m in g}),**dict(c)))
    tp,fp,fn,tn=(totals[k] for k in ("tp","fp","fn","tn"))
    return dict(homonym_names=len(cases),homonym_mentions=sum(c["mentions"] for c in cases),
                same_name_cross_doc_pairs=dict(tp=tp,fp=fp,fn=fn,tn=tn,
                    precision=tp/(tp+fp) if tp+fp else None,
                    recall=tp/(tp+fn) if tp+fn else None,
                    f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,
                    false_merge_rate=fp/(fp+tn) if fp+tn else None),
                mixed_groups=len(mixed),mixed_group_details=mixed,homonym_details=cases,
                unmatched_mentions=len(set(mentions)-set(truth)))

def self_test():
    a,b,c,d=("A",0,3),("B",0,3),("C",0,3),("D",0,3)
    m={a:"x",b:"x",c:"x",d:"y"};t={a:"p",b:"p",c:"q",d:"q"}
    p={a:{"role":["customer"],"rank":[]},b:{"role":[],"rank":[]},
       c:{"role":["staff"],"rank":["과장"]},d:{"role":[],"rank":[]}}
    s=audit(m,[{a,c},{b},{d}],t,p)
    assert s["homonym_names"]==1 and s["mixed_groups"]==1
    assert s["same_name_cross_doc_pairs"]==dict(tp=0,fp=1,fn=1,tn=1,precision=0.,recall=0.,f1=0.,false_merge_rate=.5)
    assert audit(m,[{a,b},{c,d}],t,p)["same_name_cross_doc_pairs"]["f1"]==1
    print("V7_HOMONYM_AUDIT_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--self-test",action="store_true");a=p.parse_args()
    self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    documents=E.EVAL/"holdout_labeled.jsonl";persons=E.EVAL/"holdout_persons_gold.jsonl"
    E.require(E.sha(documents)==E.DOC_SHA,"SOURCE_HASH")
    started=time.perf_counter()
    rows,key,ready=read_detected(documents)
    groups,links,tokens=E.read_baseline(ready)
    mentions={};profiles={}
    for doc,text,es in rows:
        for e in es:
            if e["label"]!="person":continue
            a,b=e["start"],e["end"];m=(doc,a,b)
            mentions[m]=make_hmac_token(key,"person",text[a:b])[1]
            profiles[m]=profile(text,a,b)
    E.require(E.sha(persons)==E.PERSON_SHA,"PERSON_GOLD_HASH")
    pg={str(x["id"]):x["persons"] for x in E.jsonl(persons)}
    truth={(d,e["start"],e["end"]):e["person_id"] for d in ready for e in pg[d]}
    report=audit(mentions,groups,truth,profiles)
    report.update(documents=len(ready),scope="READY_historical_development",
                  role_gold_available=False,db_writes=False,external_calls=0,
                  elapsed_seconds=round(time.perf_counter()-started,3))
    print("V7_HOMONYM_AUDIT_RESULT",json.dumps(report,ensure_ascii=False),flush=True)

if __name__=="__main__":main()
