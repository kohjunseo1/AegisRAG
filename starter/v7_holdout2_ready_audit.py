"""Measure READY-only retrieval and actual packet evidence under a fixed
20-document budget. Reads sealed results only. No model/DB/provider calls."""
import argparse,json,os,statistics
from collections import defaultdict
from . import v7_holdout2_baseline as H

def mean(xs):return statistics.mean(xs) if xs else None
def metrics(rows):
    available=[(g,r,rg) for g,r,rg in rows if rg]
    n=len(available);den=sum(len(rg) for _,_,rg in available)
    out=dict(queries=len(rows),queries_with_ready_gold=n,ready_gold_pairs=den,
        unavailable_gold_pairs=sum(len(set(g["relevant_doc_ids"])-rg) for g,_,rg in rows))
    for field in ("ranked_doc_ids","selected_doc_ids","evidence_doc_ids"):
        tp=total=cap_oracle=budget_oracle=0;rs=[];os20=[];osbudget=[];hits={k:[] for k in (1,5,10,20)}
        for g,r,rg in available:
            neutral=set(g.get("neutral_doc_ids",[]));rank=[d for d in r[field] if d not in neutral]
            t=len(rg&set(rank));tp+=t;total+=len(set(rank))
            cap_oracle+=min(20,len(rg));budget_oracle+=min(len(r[field]),len(rg))
            rs.append(t/len(rg));os20.append(min(20,len(rg))/len(rg));osbudget.append(min(len(r[field]),len(rg))/len(rg))
            for k in hits:hits[k].append(bool(rg&set(rank[:k])))
        m=dict(tp=tp,returned_pairs=total,micro_recall=tp/den if den else None,
            precision_conditioned=tp/total if total else None,macro_recall=mean(rs),
            **{f"hit_at_{k}":mean(v) for k,v in hits.items()})
        if field!="ranked_doc_ids":
            m.update(cap20_oracle_pairs=cap_oracle,cap20_unavoidable_pairs=den-cap_oracle,
                cap20_oracle_macro_recall=mean(os20),current_budget_oracle_macro_recall=mean(osbudget),
                current_budget_oracle_pairs=budget_oracle,
                recoverable_with_cap20=cap_oracle-tp,
                current_budget_ranking_loss_pairs=budget_oracle-tp,
                extra_budget_opportunity_pairs=cap_oracle-budget_oracle,
                cap20_utilization=tp/cap_oracle if cap_oracle else None)
        out[field]=m
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs",nargs="+",default=["semantic_v6","evidence_v7"])
    a=p.parse_args();os.umask(0o077)
    H.need(len(set(a.runs))==len(a.runs) and all(x.isascii() and x.replace("_","").replace("-","").isalnum() for x in a.runs),"H2_READY_AUDIT_RUN")
    origin=H.ROOT/"improved_v1";gold=H.read_jsonl(origin/"gold"/H.FILES[2])
    ready={r["doc_id"] for r in json.loads((origin/"candidate.json").read_text())["ingestion"]["documents"]}
    out={}
    for name in a.runs:
        d=H.ROOT/name;seal=json.loads((d/"inference_frozen.json").read_text())
        H.need(seal["retrieval_sha256"]==H.digest(d/"retrieval_run.jsonl")
            and H.digest(d/"candidate.json")==H.digest(origin/"candidate.json")
            and H.digest(d/"gold"/H.FILES[2])==H.digest(origin/"gold"/H.FILES[2]),"H2_READY_AUDIT_DRIFT")
        rr=H.read_jsonl(d/"retrieval_run.jsonl");r={v["qid"]:v for v in rr}
        H.need(len(rr)==len(r)==len(gold)==155 and set(r)=={g["qid"] for g in gold},"H2_READY_AUDIT_SCOPE")
        triples=[];groups=defaultdict(list);fail=[]
        for g in gold:
            x=r[g["qid"]];rg=set(g["relevant_doc_ids"])&ready
            H.need(set(x["ranked_doc_ids"]+x["selected_doc_ids"]+x["evidence_doc_ids"])<=ready,"H2_READY_AUDIT_ACL")
            H.need(len(x["evidence_doc_ids"])<=20 and len(x["selected_doc_ids"])<=20,"H2_READY_AUDIT_CAP")
            t=(g,x,rg);triples.append(t);groups[g["type"]].append(t)
            if rg and not (rg&set(x["evidence_doc_ids"][:1])):
                rank=[d for d in x["ranked_doc_ids"] if d not in set(g.get("neutral_doc_ids",[]))]
                ev=x["evidence_doc_ids"]
                fail.append(dict(qid=g["qid"],type=g["type"],route=x.get("route"),gate_reason=x.get("query_gate_reason"),
                    ready_gold=len(rg),candidate_gold=len(rg&set(rank)),selected_gold=len(rg&set(x["selected_doc_ids"])),
                    evidence_gold=len(rg&set(ev)),first_gold_rank=next((i for i,d in enumerate(rank,1) if d in rg),None),
                    evidence_count=len(ev)))
        out[name]=dict(all=metrics(triples),by_type={k:metrics(v) for k,v in sorted(groups.items())},
            failures=fail,errors=sum(bool(x.get("error")) for x in rr),
            mean_seconds=mean([x["seconds"] for x in rr]),ce_pairs=sum(x.get("ce_pairs",0) for x in rr),
            evidence_v7_pruned=sum(x.get("evidence_v7_pruned",0) for x in rr))
    path=H.ROOT/(a.runs[-1]+"_ready_audit.json")
    H.jsonout(path,out)
    print("H2_READY_AUDIT_COMPLETE",json.dumps(dict(path=str(path),runs={k:dict(all=v["all"],errors=v["errors"],mean_seconds=v["mean_seconds"]) for k,v in out.items()}),ensure_ascii=False),flush=True)
if __name__=="__main__":main()
