"""Read-only, post-inference Holdout2 diagnosis. No DB, model or HCX access.
Only aggregate statistics are emitted. Do not use gold for serving decisions."""
import argparse
from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import statistics
from .v7_holdout2_baseline import ROOT,FILES,digest,read_jsonl,span_set,need

def rate(a,b):return a/b if b else None
def percentile(values,p):
    s=sorted(values)
    if not s:return None
    i=(len(s)-1)*p;lo=math.floor(i);hi=math.ceil(i)
    return s[lo]+(s[hi]-s[lo])*(i-lo)

def latency(rows):
    ts=[r["seconds"] for r in rows]
    return dict(n=len(ts),mean=statistics.mean(ts) if ts else None,
        p50=percentile(ts,.5),p95=percentile(ts,.95),p99=percentile(ts,.99),
        max=max(ts,default=None),ce_pairs=sum(r.get("ce_pairs",0) for r in rows))

def query_metrics(rows):
    count=Counter();recall=[];ready_recall=[];ceiling=[];sel=[];ready_hits=[]
    for g,r,available in rows:
        rel=set(g["relevant_doc_ids"]);neutral=set(g.get("neutral_doc_ids",[]))
        ranked=[x for x in r["ranked_doc_ids"] if x not in neutral]
        selected=[x for x in r["selected_doc_ids"] if x not in neutral]
        rg=rel&available
        count["queries"]+=1;count["gold_pairs"]+=len(rel);count["ready_gold_pairs"]+=len(rg)
        count["all_gold_ready"]+=rg==rel;count["any_gold_ready"]+=bool(rg)
        count["selected_pairs"]+=len(set(selected));count["selected_tp"]+=len(rel&set(selected))
        ceiling.append(rate(len(rg),len(rel)))
        recall.append(rate(len(rel&set(ranked[:5])),len(rel)))
        sel.append(rate(len(rel&set(selected)),len(rel)))
        count["hit1"]+=bool(rel&set(ranked[:1]));count["hit5"]+=bool(rel&set(ranked[:5]))
        count["hit10"]+=bool(rel&set(ranked[:10]))
        if rg:
            ready_recall.append(rate(len(rg&set(ranked[:5])),len(rg)))
            ready_hits.append(bool(rg&set(ranked[:5])))
        # Exclusive first-failure categories for full rank Hit@5.
        if rel&set(ranked[:5]):
            count["hit5_success"]+=1
            if not rel&set(selected[:5]):count["hit5_lost_in_selection"]+=1
        elif not rg:count["no_ready_gold"]+=1
        elif not ranked:count["query_no_rank"]+=1
        elif not rg&set(ranked):count["candidate_miss"]+=1
        else:count["rank_below5"]+=1
        if not rel&set(selected) and rg&set(ranked):count["lost_all_gold_in_selection"]+=1
    return dict(count,availability_ceiling_hit=rate(count["any_gold_ready"],count["queries"]),
        availability_ceiling_macro_recall=statistics.mean(ceiling) if ceiling else None,
        ready_conditioned_hit5=statistics.mean(ready_hits) if ready_hits else None,
        ready_conditioned_recall5=statistics.mean(ready_recall) if ready_recall else None,
        macro_recall5=statistics.mean(recall) if recall else None,
        macro_selected_recall=statistics.mean(sel) if sel else None,
        micro_selected_precision=rate(count["selected_tp"],count["selected_pairs"]),
        micro_selected_recall=rate(count["selected_tp"],count["gold_pairs"]))

def relation(a,b):return a[1]<b[2] and b[1]<a[2]
def classify(e,other):
    if e in other:return "exact"
    if any(relation(e,o) and e[0]==o[0] for o in other):return "same_label_boundary_overlap"
    if any(relation(e,o) for o in other):return "different_label_overlap"
    return "no_overlap"

def analyze(d):
    seal=json.loads((d/"inference_frozen.json").read_text())
    for field,name in (("predictions_sha256","detection_predictions.jsonl"),("retrieval_sha256","retrieval_run.jsonl"),("queries_sha256","queries_only.jsonl")):
        need(seal[field]==digest(d/name),"H2_DIAG_INFERENCE_DRIFT")
    ingest=json.loads((d/"ingestion_complete.json").read_text())
    need(ingest["candidate_sha256"]==digest(d/"candidate.json"),"H2_DIAG_CANDIDATE_DRIFT")
    manifest=json.loads((d/"manifest.json").read_text())
    need(manifest["public_sha256"]==digest(d/FILES[0]),"H2_DIAG_PUBLIC_DRIFT")
    preds=read_jsonl(d/"detection_predictions.jsonl")
    gold=read_jsonl(d/"gold"/FILES[1])
    pub=read_jsonl(d/FILES[0]);gq=read_jsonl(d/"gold"/FILES[2])
    run=read_jsonl(d/"retrieval_run.jsonl")
    candidate=json.loads((d/"candidate.json").read_text())
    ready={x["doc_id"] for x in candidate["ingestion"]["documents"]}
    states={str(r["id"]):r["gate_status"] for r in preds}
    need(ready=={k for k,v in states.items() if v=="READY"},"H2_DIAG_READY_DRIFT")
    gd={str(r["id"]):span_set(r) for r in gold}
    texts={str(r["id"]):r["text"] for r in pub}
    need(set(gd)==set(states)==set(texts) and len(gd)==756,"H2_DIAG_DOC_SCOPE")
    rm={r["qid"]:r for r in run}
    need(set(rm)=={g["qid"] for g in gq} and len(rm)==len(run)==len(gq)==155,"H2_DIAG_QUERY_SCOPE")
    need(all(set(g["relevant_doc_ids"])<=set(states) and g["relevant_doc_ids"] for g in gq),"H2_DIAG_GOLD_SCOPE")
    triples=[(g,rm[g["qid"]],ready) for g in gq]
    bytype=defaultdict(list)
    for item in triples:bytype[item[0]["type"]].append(item)
    route=defaultdict(list)
    for r in run:route[str(r.get("route"))].append(r)
    fp=Counter();fn=Counter();review=Counter();blocked=Counter()
    for p in preds:
        did=str(p["id"]);gs=gd[did];ps=span_set(p)
        for e in ps-gs:fp[(e[0],classify(e,gs))]+=1
        for e in gs-ps:fn[(e[0],classify(e,ps))]+=1
        for e in p.get("review_events",[]):
            lab=e.get("label");a=e.get("start");b=e.get("end")
            if isinstance(lab,str) and type(a) is int and type(b) is int and 0<=a<b<=len(texts[did]):
                review[(lab,str(e.get("source")),classify((lab,a,b),gs))]+=1
            else:review[(str(lab),str(e.get("source")),"offset_unavailable")]+=1
        if states[did]=="BLOCKED":
            reason=p["gate_reason"];blocked[(reason,"documents")]+=1
            # Diagnose canonicalization failures using the existing function
            # locally. Values and offsets are not written into the report.
            from .s2_pseudonymizer import canonicalize
            for lab,a,b in ps:
                try:canonicalize(lab,texts[did][a:b])
                except Exception:
                    blocked[(reason,lab,classify((lab,a,b),gs))]+=1
    def flat(c):return {"|".join(k):v for k,v in sorted(c.items())}
    missing_gold=Counter(states[x] for g in gq for x in set(g["relevant_doc_ids"]) if x not in ready)
    return dict(baseline_commit=manifest["code_commit"],documents=len(states),
        retrieval=query_metrics(triples),retrieval_by_type={k:query_metrics(v) for k,v in sorted(bytype.items())},
        excluded_gold_pairs_by_state=dict(missing_gold),latency=latency(run),
        latency_by_route={k:latency(v) for k,v in sorted(route.items())},
        latency_by_type={k:latency([r for _,r,_ in v]) for k,v in sorted(bytype.items())},
        query_identity_states=dict(Counter(str(r.get("identity_state")) for r in run)),
        detection_fp=flat(fp),detection_fn=flat(fn),review_event_gold_overlap=flat(review),
        blocked_canonicalization=flat(blocked),no_inference=True,no_db_writes=True,
        masking_character_recall_measured=False,identity_accuracy_measured=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",default="baseline_v2")
    a=p.parse_args();need(a.run.isascii() and a.run.replace("_","").replace("-","").isalnum(),"H2_DIAG_RUN")
    os.umask(0o077);d=ROOT/a.run
    result=analyze(d);out=d/"diagnostics_summary.json"
    with out.open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2);f.write("\n")
    print("H2_DIAGNOSTICS_COMPLETE",json.dumps(dict(path=str(out),retrieval=result["retrieval"],latency=result["latency"]),ensure_ascii=False),flush=True)
if __name__=="__main__":main()
