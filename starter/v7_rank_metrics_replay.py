"""Offline rank/evidence metrics for a V7 policy report. No DB/model calls.
Gold is used ONLY for evaluation; provisional fallback is built first.
AP@K denominator is total relevant documents (missing documents score zero).
"""
import argparse
import json
import math
from pathlib import Path
from statistics import mean

def measures(rank, gold, k=None):
    assert gold and len(rank)==len(set(rank))
    hits=[int(d in gold) for d in (rank if k is None else rank[:k])]
    n=len(gold); count=sum(hits)
    ideal=n if k is None else min(n,k)
    dcg=sum(h/math.log2(i+2) for i,h in enumerate(hits))
    idcg=sum(1/math.log2(i+2) for i in range(ideal))
    running=0; ap=0.
    for i,h in enumerate(hits,1):
        running+=h
        if h:ap+=running/i
    return dict(ndcg=dcg/idcg,ap=ap/n,recall=count/n,
                complete=int(count==n),hit=int(count>0),hit1=int(bool(hits) and hits[0]),
                relevant=count,returned=len(hits))

def aggregate(ranks, trace, k=None, multi_only=False):
    rows=[]; conf=0; rprec=[]
    for q,t in trace.items():
        g=set(t["relevant_doc_ids"])
        if multi_only and len(g)<2:continue
        r=ranks[q]; m=measures(r,g,k);rows.append((m,len(g)))
        conf+=len(set(r if k is None else r[:k])&set(t["confusable_doc_ids"]))
        if k is not None and k>=len(g):rprec.append(len(set(r[:len(g)])&g)/len(g))
    assert rows
    tp=sum(m["relevant"] for m,n in rows);total=sum(m["returned"] for m,n in rows)
    den=sum(n for m,n in rows)
    return dict(queries=len(rows),ndcg=mean(m["ndcg"] for m,n in rows),
                map=mean(m["ap"] for m,n in rows),macro_recall=mean(m["recall"] for m,n in rows),
                micro_recall=tp/den,precision=tp/total if total else None,
                micro_f1=2*tp/(total+den),complete=sum(m["complete"] for m,n in rows),
                hit=mean(m["hit"] for m,n in rows),hit1=mean(m["hit1"] for m,n in rows),
                relevant=tp,gold_memberships=den,total_docs=total,mean_docs=total/len(rows),
                confusable=conf,r_precision=mean(rprec) if len(rprec)==len(rows) else None)

def provisional_fallback(report):
    # Diagnostic candidates only. Never mark partial conditions as verified.
    selected=report["selection_trace"]["PERSON_ADAPT:direct:0.30:0.08"]
    result={q:list(r) for q,r in selected.items()}; recovered={}
    for q,r in result.items():
        if r:continue
        t=report["score_trace"][q];docs=t["documents"]
        rank=t["policies"]["PERSON_ADAPT"]["rank"]
        if not rank:continue
        tier=max(tuple(docs[d]["condition"]) for d in rank)
        if not any(tier):continue
        pool=[d for d in rank if tuple(docs[d]["condition"])==tier]
        # Region matching is direct candidate evidence, not exact-address proof.
        if report["query_trace"][q]["route"]=="address" and tier[1]>0:
            candidates=pool
        else:
            best=max(docs[d]["cosine"] for d in pool)
            candidates=[d for d in pool if docs[d]["cosine"]>=.30 and docs[d]["cosine"]>=best-.08]
        result[q]=candidates
        if candidates:recovered[q]=dict(status="PROVISIONAL_ONLY",documents=candidates)
    return result,recovered

def self_test():
    a=measures(["a","x","b"],{"a","b"},3)
    assert abs(a["ap"]-5/6)<1e-12 and a["recall"]==1 and a["complete"]==1
    b=measures([],{"a"},5)
    assert b["ndcg"]==b["ap"]==b["recall"]==0
    assert measures(["a","b"],{"a","b"},2)["ndcg"]==1

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--report",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args();self_test();report=json.loads(a.report.read_text())
    assert report["development_only"] and not report["db_writes"]
    trace=report["query_trace"]
    fallback,recovered=provisional_fallback(report)
    result=dict(development_only=True,db_writes=False,external_model_calls=False,
                rank_metrics={},selection_metrics={},provisional_candidates=recovered)
    for mode in report["metrics"]:
        ranks={q:t["top10"][mode] for q,t in trace.items()}
        result["rank_metrics"][mode]={str(k):dict(all=aggregate(ranks,trace,k),
                   multi=aggregate(ranks,trace,k,True)) for k in (5,10)}
    selections=dict(report["selection_trace"])
    selections["PERSON_ADAPT:PROVISIONAL_FALLBACK_REPLAY"]=fallback
    selections["PERSON_ADAPT:fixed5"]={q:t["top10"]["PERSON_ADAPT"][:5] for q,t in trace.items()}
    for mode,r in selections.items():
        result["selection_metrics"][mode]=dict(all=aggregate(r,trace),multi=aggregate(r,trace,multi_only=True))
    with a.out.open("x") as f:json.dump(result,f,indent=2)
    print("V7_RANK_METRICS_COMPLETE",json.dumps(result["rank_metrics"]),flush=True)

if __name__=="__main__":main()
