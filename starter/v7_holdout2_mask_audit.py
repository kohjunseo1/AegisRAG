"""Post-inference audit of stored masked text, without model or DB writes.
Exact source offsets for typed tokens are sealed in the candidate. Align
residual/role masks to the raw text only when the alignment is unique.
Ambiguous documents are reported, never counted as completely protected.
Gold is read for evaluation only. No raw values or document IDs are emitted.
"""
import argparse,json,os,re
from collections import Counter,defaultdict
from functools import lru_cache
from . import v7_holdout2_baseline as H
from .v7_ingestion_stage import TOKEN
from .v7_holdout2_diagnostics import classify

MASK=re.compile(r"(?:\[REDACTED_UNCLASSIFIED\]|\[ROLE_REFERENCE\])+")
def gap(raw,masked):
    parts=MASK.split(masked)
    if len(parts)==1:return [] if raw==masked else None
    if not raw.startswith(parts[0]):return None
    @lru_cache(None)
    def walk(i,pos):
        literal=parts[i]
        if i==len(parts)-1:
            end=len(raw)-len(literal)
            return (((pos,end),),) if end>pos and raw[end:]==literal else ()
        out=[];at=raw.find(literal,pos+1)
        while at>=0:
            for rest in walk(i+1,at+len(literal)):
                out.append(((pos,at),)+rest)
                if len(out)>=2:return tuple(out)
            at=raw.find(literal,at+1)
        return tuple(out)
    solutions=walk(1,len(parts[0]))
    return list(solutions[0]) if len(solutions)==1 else None

def protected(raw,doc):
    masked=doc["index_text"];matches=list(TOKEN.finditer(masked))
    records=doc["records"]
    H.need([m.group() for m in matches]==[r["value_token"] for r in records],"H2_AUDIT_TOKEN_ORDER")
    spans=[];p=q=0
    for m,r in zip(matches,records):
        a,b=r["start"],r["end"]
        H.need(type(a) is int and type(b) is int and p<=a<b<=len(raw),"H2_AUDIT_TOKEN_OFFSETS")
        section=gap(raw[p:a],masked[q:m.start()])
        if section is None:return None
        spans.extend((p+x,p+y) for x,y in section)
        spans.append((a,b));p=b;q=m.end()
    section=gap(raw[p:],masked[q:])
    if section is None:return None
    spans.extend((p+x,p+y) for x,y in section)
    return {i for a,b in spans for i in range(a,b)}

def self_test():
    H.need(gap("abc123def","abc[REDACTED_UNCLASSIFIED]def")==[(3,6)],"H2_AUDIT_GAP")
    # Two placements of literal X, both require nonempty surrounding masks.
    H.need(gap("ab1X2X3d","ab[REDACTED_UNCLASSIFIED]X[ROLE_REFERENCE]d") is None,"H2_AUDIT_AMBIGUOUS")
    H.need(gap("a123b456c","a[REDACTED_UNCLASSIFIED]b[ROLE_REFERENCE]c")==[(1,4),(5,8)],"H2_AUDIT_MULTI")
    H.need(gap("raw","changed") is None,"H2_AUDIT_UNEXPECTED_CHANGE")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    # Check the basic unique-alignment and ambiguity contracts.
    self_test()
    if a.self_test:print("H2_MASK_AUDIT_SELF_TEST_PASS",flush=True);return
    os.umask(0o077);d=H.ROOT/"improved_v1"
    seal=json.loads((d/"ingestion_complete.json").read_text())
    manifest=json.loads((d/"manifest.json").read_text())
    H.need(seal["candidate_sha256"]==H.digest(d/"candidate.json") and seal["prediction_sha256"]==H.digest(d/"detection_predictions.jsonl") and manifest["public_sha256"]==H.digest(d/H.FILES[0]),"H2_AUDIT_INPUT_DRIFT")
    cand=json.loads((d/"candidate.json").read_text())
    raw={r["id"]:r["text"] for r in H.read_jsonl(d/H.FILES[0])}
    gold={r["id"]:H.span_set(r) for r in H.read_jsonl(d/"gold"/H.FILES[1])}
    pred={r["id"]:r for r in H.read_jsonl(d/"detection_predictions.jsonl")}
    ready={r["doc_id"]:r for r in cand["ingestion"]["documents"]}
    H.need(len(raw)==756 and set(raw)==set(gold)==set(pred) and set(ready)=={k for k,v in pred.items() if v["gate_status"]=="READY"},"H2_AUDIT_SCOPE")
    counts=defaultdict(Counter);errors=Counter();bylabel=defaultdict(Counter)
    for did,text in raw.items():
        ps=H.span_set(pred[did]);gs=gold[did];state=pred[did]["gate_status"]
        cohort=("restricted_ready" if pred[did]["gate_reason"]=="restricted_mask_ready" else "ordinary_ready") if did in ready else state
        groups=[counts["ALL_INPUT"],counts[cohort]]
        if did in ready:groups.append(counts["ALL_READY"])
        for c in groups:
            c["documents"]+=1;c["tp"]+=len(ps&gs);c["fp"]+=len(ps-gs);c["fn"]+=len(gs-ps)
        for name,items,other in (("fp",ps-gs,gs),("fn",gs-ps,ps)):
            for e in items:errors[(cohort,e[0],name,classify(e,other))]+=1
        if did not in ready:
            if state=="BLOCKED":H.need(not text.strip() and pred[did]["gate_reason"]=="invalid_text","H2_AUDIT_BLOCKED_CHANGED")
            continue
        wanted={i for _,x,y in gs for i in range(x,y)}
        mask=protected(text,ready[did])
        for c in (counts[cohort],counts["ALL_READY"]):
            c["gold_characters"]+=len(wanted)
            if mask is None:c["unverified_documents"]+=1;c["unverified_gold_characters"]+=len(wanted)
            else:
                c["verified_documents"]+=1
                c["protected_gold_characters"]+=len(wanted&mask)
                c["uncovered_gold_characters"]+=len(wanted-mask)
                c["documents_with_uncovered_gold"]+=bool(wanted-mask)
                c["masked_non_gold_characters"]+=len(mask-wanted)
        if mask is not None:
            for label,x,y in gs:
                v=set(range(x,y));bylabel[label]["gold_characters"]+=len(v);bylabel[label]["protected_characters"]+=len(v&mask)
    result={}
    for k,c in counts.items():
        r=dict(c);r.update(H.metrics(c["tp"],c["fp"],c["fn"]))
        if k in ("ALL_READY","ordinary_ready","restricted_ready"):
            n=c["gold_characters"];known=n-c["unverified_gold_characters"]
            r.update(mask_recall_verified=c["protected_gold_characters"]/known if known else None,
                mask_recall_conservative_lower_bound=c["protected_gold_characters"]/n if n else None,
                all_documents_verified=c["unverified_documents"]==0)
        result[k]=r
    out=dict(cohorts=result,detection_errors={"|".join(k):v for k,v in sorted(errors.items())},verified_mask_by_label={k:dict(v) for k,v in sorted(bylabel.items())},
        method="sealed candidate exact source-offset and unique residual-mask alignment",db_access=False,model_inference=False,
        caveat="storage protection only; not authorization or external LLM leakage test")
    path=d/"full_mask_audit.json"
    H.jsonout(path,out)
    print("H2_FULL_MASK_AUDIT_COMPLETE",json.dumps(dict(path=str(path),ready=result["ALL_READY"]),ensure_ascii=False),flush=True)
if __name__=="__main__":main()
