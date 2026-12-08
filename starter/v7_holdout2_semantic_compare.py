"""Compare semantic discovery variants from a sealed run. Offline only.
Measures both the real semantic route and its pure no-PII gold subset.
Nonsemantic routes and rejected queries retain original selected evidence.
No model/DB calls, no gold in retrieval, no output of query text."""
import argparse,json
from . import v7_holdout2_baseline as H

OPTIONS=("dense_rank60","hybrid_rank60","dense_adaptive","hybrid_adaptive")
def metrics(rows,option):
    tp=total=den=hits=0;macro=0.
    for g,r in rows:
        gold=set(g["relevant_doc_ids"]);neutral=set(g.get("neutral_doc_ids",[]))
        opts=r.get("semantic_options",{})
        ranked=r["selected_doc_ids"] if option=="evidence" or not opts else opts[option]
        got=set(ranked)-neutral
        n=len(gold&got);tp+=n;total+=len(got);den+=len(gold)
        hits+=bool(n);macro+=n/len(gold)
    n=len(rows)
    return dict(queries=n,selected_pairs=total,tp=tp,fp=total-tp,fn=den-tp,
        micro_precision=tp/total if total else None,micro_recall=tp/den if den else None,
        macro_recall=macro/n if n else None,hit=hits/n if n else None,mean_docs=total/n if n else None)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",default="semantic_v6")
    a=p.parse_args()
    H.need(a.run.isascii() and a.run.replace("_","").replace("-","").isalnum(),"H2_SEMANTIC_RUN")
    d=H.ROOT/a.run
    seal=json.loads((d/"inference_frozen.json").read_text())
    H.need(seal["retrieval_sha256"]==H.digest(d/"retrieval_run.jsonl"),"H2_SEMANTIC_DRIFT")
    gold=H.read_jsonl(d/"gold"/H.FILES[2]);rows=H.read_jsonl(d/"retrieval_run.jsonl");byid={r["qid"]:r for r in rows}
    H.need(len(gold)==len(rows)==len(byid)==155 and set(byid)=={g["qid"] for g in gold},"H2_SEMANTIC_SCOPE")
    pairs=[(g,byid[g["qid"]]) for g in gold]
    for _,r in pairs:
        opts=r.get("semantic_options",{})
        if opts:H.need(r["route"]=="semantic" and set(opts)==set(OPTIONS),"H2_SEMANTIC_OPTIONS")
    groups={"all_queries":pairs,"gold_semantic_no_pii":[(g,r) for g,r in pairs if g["type"]=="semantic_no_pii"],
        "semantic_route":[(g,r) for g,r in pairs if r["route"]=="semantic"],
        "semantic_route_other_gold_types":[(g,r) for g,r in pairs if r["route"]=="semantic" and g["type"]!="semantic_no_pii"]}
    result=dict(discovery_is_not_evidence=True,discovery_is_not_ui_result=True,
        options_applied=sum(bool(r.get("semantic_options")) for r in rows),
        groups={name:{k:metrics(group,k) for k in ("evidence",*OPTIONS)} for name,group in groups.items()})
    H.jsonout(d/"semantic_discovery_summary.json",result)
    print("H2_SEMANTIC_DISCOVERY_COMPLETE",json.dumps(result,ensure_ascii=False),flush=True)
if __name__=="__main__":main()
