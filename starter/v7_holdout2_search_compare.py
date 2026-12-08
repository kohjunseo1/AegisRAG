"""Compare sealed Holdout2 runs without DB, model or provider calls."""
import argparse,json,os
from collections import Counter,defaultdict
from . import v7_holdout2_baseline as H
from .v7_holdout2_diagnostics import query_metrics,latency
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs",nargs="+",default=["improved_search_v3","region_only_v1","local_prior_v4"])
    a=p.parse_args();os.umask(0o077)
    H.need(len(set(a.runs))==len(a.runs) and all(n.isascii() and n.replace("_","").replace("-","").isalnum() for n in a.runs),"H2_COMPARE_NAMES")
    origin=H.ROOT/"improved_v1";candidate=json.loads((origin/"candidate.json").read_text())
    ready={x["doc_id"] for x in candidate["ingestion"]["documents"]}
    g=H.read_jsonl(origin/"gold"/H.FILES[2]);qids={x["qid"] for x in g}
    H.need(len(qids)==len(g)==155,"H2_COMPARE_GOLD")
    reports={};runs={}
    for name in a.runs:
        d=H.ROOT/name
        seal=json.loads((d/"inference_frozen.json").read_text())
        H.need(seal["retrieval_sha256"]==H.digest(d/"retrieval_run.jsonl") and H.digest(d/"candidate.json")==H.digest(origin/"candidate.json") and H.digest(d/"gold"/H.FILES[2])==H.digest(origin/"gold"/H.FILES[2]),"H2_COMPARE_DRIFT")
        rows=H.read_jsonl(d/"retrieval_run.jsonl");r={x["qid"]:x for x in rows}
        H.need(len(rows)==len(r)==155 and set(r)==qids,"H2_COMPARE_SCOPE")
        triples=[(x,r[x["qid"]],ready) for x in g];groups=defaultdict(list)
        for t in triples:groups[t[0]["type"]].append(t)
        report=dict(retrieval=query_metrics(triples),by_type={k:query_metrics(v) for k,v in sorted(groups.items())},latency=latency(rows),
            errors=sum(bool(x["error"]) for x in rows),local_prior_applied=sum(x.get("local_prior_applied",False) for x in rows),
            mean_selected=sum(len(x["selected_doc_ids"]) for x in rows)/len(rows))
        runs[name]=r;reports[name]=report
    ceilings={}
    for typ in ["ALL"]+sorted({x["type"] for x in g}):
        subset=[x for x in g if typ=="ALL" or x["type"]==typ]
        rel=[set(x["relevant_doc_ids"]) for x in subset]
        ceilings[typ]=dict(n=len(rel),mean_gold_docs=sum(map(len,rel))/len(rel),
            **{f"oracle_ready_recall_at_{k}":sum(min(k,len(v&ready))/len(v) for v in rel)/len(rel) for k in (1,5,10,20)})
    first=a.runs[0];changes={}
    for name in a.runs[1:]:
        transitions=Counter();details=[]
        for x in g:
            q=x["qid"];rel=set(x["relevant_doc_ids"]);neutral=set(x.get("neutral_doc_ids",[]))
            old=[v for v in runs[first][q]["ranked_doc_ids"] if v not in neutral]
            new=[v for v in runs[name][q]["ranked_doc_ids"] if v not in neutral]
            for k in (1,5,10):
                a0=bool(rel&set(old[:k]));b0=bool(rel&set(new[:k]))
                if a0!=b0:
                    transitions[f"hit{k}_{'gain' if b0 else 'loss'}"]+=1
                    details.append(dict(qid=q,type=x["type"],k=k,change="gain" if b0 else "loss",ready_gold=len(rel&ready)))
        changes[name]=dict(counts=dict(transitions),cases=details)
    out=dict(runs=reports,oracle_ceilings=ceilings,comparison_reference=first,changes=changes)
    path=H.ROOT/(a.runs[-1]+"_comparison.json")
    H.jsonout(path,out)
    print("H2_SEARCH_COMPARE_COMPLETE",json.dumps(dict(path=str(path),runs={k:dict(retrieval=v["retrieval"],latency=v["latency"],errors=v["errors"]) for k,v in reports.items()},oracle=ceilings["ALL"]),ensure_ascii=False),flush=True)
if __name__=="__main__":main()
