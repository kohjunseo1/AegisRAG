"""Read-only development comparison of identity partition and role eligibility.
No NER, embedding, RE/ER inference, HCX, database mutation, or team reruns.
Gold is used only after all candidate predictions are constructed.
"""
from collections import defaultdict, Counter
import argparse
import json
import os
from pathlib import Path
import time

def partition(groups, labels, mode):
    """Split existing provisional groups only; never join by role/name alone."""
    out=[]
    for group in groups:
        if mode=="existing":
            out.append(set(group));continue
        buckets=defaultdict(set)
        if mode=="exact_name":
            for m in group:buckets[labels[m][0]].add(m)
        elif mode=="role_conflict":
            roles={labels[m][1] for m in group if labels[m][1]}
            if len(roles)<2:
                out.append(set(group));continue
            # Unknown role cannot be assigned to either conflicting identity.
            # Unknown mentions remain independent, not a new inferred person.
            for m in group:
                role=labels[m][1]
                buckets[("role",role) if role else ("unknown",m)].add(m)
        else:raise ValueError("UNKNOWN_POLICY")
        out.extend(buckets.values())
    return out

def role_sets(mentions, desired):
    """Candidate eligibility only, not identity or restoration authorization."""
    all_docs={d for d,roles,ranks in mentions}
    def matches(r,rs):
        return desired in r or (desired in rs and r=={"staff"})
    def contradicts(r,rs):
        # Only explicit opposing customer/staff role is considered contrary.
        # A different rank alone may reflect a job change or a different record.
        return (desired=="customer" and r=={"staff"}) or (desired!="customer" and r=={"customer"})
    hard={d for d,r,rs in mentions if matches(r,rs)}
    compatible={d for d,r,rs in mentions if not contradicts(r,rs)}
    return dict(exact_name=all_docs,hard_role=hard,compatible_role=compatible)

def query_metrics(predictions,gold,ready):
    c=Counter()
    for qid,found in predictions.items():
        target=gold[qid]&ready
        c["queries"]+=1;c["target_documents"]+=len(target);c["candidate_documents"]+=len(found)
        c["tp"]+=len(target&found);c["fp"]+=len(found-target);c["fn"]+=len(target-found)
        c["answerable"]+=bool(target);c["answerable_blocked"]+=bool(target and not found)
        c["complete"]+=bool(target and target<=found)
    out=dict(c)
    out.update(recall=c["tp"]/c["target_documents"] if c["target_documents"] else None,
               candidate_precision=c["tp"]/c["candidate_documents"] if c["candidate_documents"] else None)
    return out

def self_test():
    a=("A",0,3);b=("B",0,3);c=("C",0,3)
    labels={a:("same","customer"),b:("same","staff"),c:("other","")}
    assert len(partition([{a,b,c}],labels,"existing"))==1
    assert {frozenset(g) for g in partition([{a,b,c}],labels,"exact_name")}=={frozenset({a,b}),frozenset({c})}
    assert len(partition([{a,b,c}],labels,"role_conflict"))==3
    assert partition([{a,c}],labels,"role_conflict")==[{a,c}]
    mentions=[("A",{"customer"},set()),("B",{"staff"},{"과장"}),("C",set(),set())]
    assert role_sets(mentions,"customer")==dict(exact_name={"A","B","C"},hard_role={"A"},compatible_role={"A","C"})
    assert role_sets(mentions,"과장")["compatible_role"]=={"B","C"}
    assert query_metrics({"Q":{"A","C"}},{"Q":{"A","B"}},{"A","B","C"})["recall"]==.5
    print("V7_IDENTITY_POLICY_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    from .v7_person_profile import profile
    from .v7_conversation import known_subjects,person_request_scope
    documents=E.EVAL/"holdout_labeled.jsonl"
    persons=E.EVAL/"holdout_persons_gold.jsonl"
    E.require(E.sha(documents)==E.DOC_SHA,"SOURCE_HASH")
    rows,key,ready=read_detected(documents)
    groups,links,tokens=E.read_baseline(ready)
    detected=set();attrs={};labels={};by_name=defaultdict(list)
    for doc,text,es in rows:
        for e in es:
            lab,s,t=e["label"],e["start"],e["end"]
            tok,norm=make_hmac_token(key,lab,text[s:t])
            if lab=="person":
                m=(doc,s,t);detected.add(m)
                z=profile(text,s,t);role=z["role"][0] if len(z["role"])==1 else ""
                labels[m]=(norm,role)
                by_name[norm].append((doc,set(z["role"]),set(z["rank"])))
            else:attrs[(doc,lab,s,t)]=(lab,tok)
    E.require(all(attrs.get(v)==(v[1],t) for v,t in tokens.items()),"BASELINE_TOKEN_DRIFT")
    variants={mode:partition(groups,labels,mode) for mode in ("existing","exact_name","role_conflict")}
    for gs in variants.values():E.validate(gs,links,detected,attrs)
    # Only evaluate exact dictionary name matches and explicit role conditions.
    # No query gold or answer content used for the policy decision.
    predictions={mode:{} for mode in ("exact_name","hard_role","compatible_role")}
    for row in E.jsonl(E.EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        E.require(vals and len(set(vals))==1,"QUERY_FORMAT")
        text=vals[0].strip();names=known_subjects(text,by_name)
        if len(names)!=1:continue
        role,_=person_request_scope([text],list(names))
        if not role:continue
        sets=role_sets(by_name[next(iter(names))],role)
        for mode,found in sets.items():predictions[mode][row["qid"]]=found
    # Gold access starts here. Reuse the existing historical scorer and references.
    E.require(E.sha(persons)==E.PERSON_SHA,"PERSON_GOLD_HASH")
    pg={str(x["id"]):x["persons"] for x in E.jsonl(persons)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    try:ref_path=E.locate_reference(None)
    except RuntimeError as exc:
        if str(exc)!="OWNERSHIP_REFERENCE_NOT_FOUND_USE_REFERENCE":raise
        ref_path=None
    owner={};gold_attrs={};identity={}
    if ref_path:
        ref=json.loads(ref_path.read_text())
        E.require(ref["document_sha256"]==E.DOC_SHA and ref["person_gold_sha256"]==E.PERSON_SHA,"REFERENCE_SOURCE")
        refs={str(x["doc_id"]):x["attributes"] for x in ref["rows"]}
        texts={d:t for d,t,_ in rows}
        for doc in ready:
            local={(e["start"],e["end"]):e["person_id"] for e in pg[doc]}
            for e in refs[doc]:
                v=(doc,e["label"],e["start"],e["end"]);st=e["status"]
                E.require(st in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REFERENCE_STATUS")
                ps={local[tuple(m)] for m in e["owner_mentions"]} if st=="PERSON_ASSOCIATED" else set()
                E.require(st!="PERSON_ASSOCIATED" or len(ps)==1,"REFERENCE_OWNER")
                owner[v]=next(iter(ps)) if ps else None
                gold_attrs[v]=(v[1],make_hmac_token(key,v[1],texts[doc][v[2]:v[3]])[0])
        identity={mode:E.score(gs,links,truth,owner,attrs,gold_attrs) for mode,gs in variants.items()}
    else:
        true_groups=defaultdict(set)
        for m,pid in truth.items():true_groups[pid].add(m)
        for mode,gs in variants.items():
            out={"groups":len(gs),"mixed_groups":sum(len({truth[m] for m in g if m in truth})>1 for g in gs)}
            for cross in (False,True):
                g=E.pairs(true_groups.values(),cross);pred=E.pairs(gs,cross)
                out["identity_cross_doc" if cross else "identity_all"]=E.metric(len(g&pred),len(pred-g),len(g-pred))
            identity[mode]=out
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in E.jsonl(E.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    for pred in predictions.values():E.require(set(pred)<=set(gold),"QUERY_GOLD_SCOPE")
    eligibility={mode:query_metrics(pred,gold,set(ready)) for mode,pred in predictions.items()}
    report=dict(schema="v7_identity_policy_eval_v1",scope="historical_READY_development",
                documents=len(ready),mentions=len(detected),ownership_reference_available=bool(ref_path),
                identity=identity,role_eligibility=eligibility,
                role_eligibility_scope="exact_name_and_explicit_role_only; raw_source_profile; no rank or generation; not full gate",
                db_writes=False,external_calls=False,independent_test=False)
    out=E.AUDIT/"e2e_runtime"/("identity_policy_"+str(time.time_ns())+".json")
    out.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(report,f,ensure_ascii=False,indent=2)
    print("V7_IDENTITY_POLICY_RESULT",json.dumps(report,ensure_ascii=False),flush=True)
    print("V7_IDENTITY_POLICY_COMPLETE",json.dumps(dict(report=str(out),db_writes=False,external_calls=False)),flush=True)

if __name__=="__main__":main()
