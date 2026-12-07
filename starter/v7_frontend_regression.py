"""A187 actual local pseudonymization + rendered evidence rescan regression.
Gold is consulted only after predictions. No DB access, HCX, or raw-text logging.
One original detector pass per document, then the actual residual scanner.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import time

def need(ok,code):
    if not ok:raise RuntimeError(code)

def source_mask(jobs,n):
    bits=bytearray(n)
    for e in jobs:
        a,b=e["start"],e["end"]
        need(type(a) is int and type(b) is int and 0<=a<b<=n,"BAD_JOB")
        bits[a:b]=b"\1"*(b-a)
    return bits

def rendered(text,out):
    from .v7_evidence_gate import render_doc
    from .s2_pseudonymizer import canonicalize
    manifest={(e["start"],e["end"]):e for e in out.safe_token_manifest}
    mapping={};mentions={};parts=[];spec=[];cursor=0
    for i,j in enumerate(out.replacement_intervals,1):
        a,b=j["start"],j["end"];need(cursor<=a,"JOB_ORDER")
        parts.append(text[cursor:a])
        if j["kind"]=="hmac":
            e=manifest[a,b];lab=e["label"];tok=e["token"]
            if lab=="person":
                tok="<PERSON_"+format(i,"032x")+">"
                mentions[tok]=("D","local",canonicalize(lab,text[a:b]))
            else:mapping[tok]=(lab,canonicalize(lab,text[a:b]))
        elif j["kind"]=="residual":tok="[REDACTED_UNCLASSIFIED]"
        elif j["kind"]=="role":tok="[ROLE_REFERENCE]"
        else:raise RuntimeError("JOB_KIND")
        parts.append(tok);spec.append((cursor,a,b,tok));cursor=b
    parts.append(text[cursor:])
    view="".join(parts)
    body,aliases,_=render_doc("D",view,SimpleNamespace(mentions=mentions),mapping,1)
    positions=[];reconstructed=[]
    for left,a,b,tok in spec:
        positions.extend(range(left,a));reconstructed.append(text[left:a])
        replacement=aliases[tok][0]+"("+aliases[tok][1]+")" if tok in aliases else tok
        reconstructed.append(replacement);positions.extend([None]*len(replacement))
    reconstructed.append(text[cursor:]);positions.extend(range(cursor,len(text)))
    need(body=="".join(reconstructed) and len(body)==len(positions),"RENDER_ALIGNMENT")
    return body,positions

def rescan(body,positions,detector):
    # Track the exact source positions removed by the existing sanitizer, not
    # a guessed text diff. Only direct calls to the real scanner are wrapped.
    from . import v7_answer_replay as A
    original=A.inspect_scan;current=body;pos=list(positions);removed=set()
    def tracked(text,det):
        nonlocal current,pos
        need(text==current and len(pos)==len(text),"RESCAN_ALIGNMENT")
        clean,spans,report=original(text,det)
        if not clean and spans and report["reason"]=="PROTECTION_SPANS":
            for a,b in reversed(spans):
                removed.update(i for i in pos[a:b] if i is not None)
                tag="[REDACTED_UNCLASSIFIED]"
                current=current[:a]+tag+current[b:]
                pos=pos[:a]+[None]*len(tag)+pos[b:]
        return clean,spans,report
    with patch.object(A,"inspect_scan",tracked):
        final,reports=A.sanitize_again(body,detector)
    if final is not None:need(final==current,"FINAL_ALIGNMENT")
    return final is not None,removed,reports[-1]["reason"],len(reports)

def runs(bits):
    a=None
    for i,b in enumerate([*bits,0]):
        if b and a is None:a=i
        elif not b and a is not None:yield a,i;a=None

def category(a,b,typed,meta):
    def hits(e):return e["start"]<b and a<e["end"]
    labs=sorted({e["label"] for e in typed if hits(e)})
    if labs:return "typed:"+",".join(labs)
    events=sorted({str(e.get("reason") or e.get("source") or "unknown")
                  for k in ("guard_events","review_events","audit_events","structural_events")
                  for e in meta.get(k,[]) if hits(e)})
    return "residual:"+",".join(events) if events else "residual:raw_or_boundary"

def self_test():
    from .s2_pseudonymizer import READY,pseudonymize_local
    text="가상민 고객 업무"
    e=dict(start=0,end=3,label="person")
    out=pseudonymize_local(text,dict(decision=READY,entities=[e],entities_for_pseudonymization=[e],
                                   mask_intervals=[e],redaction_intervals=[]),hmac_key=b"x"*32)
    body,pos=rendered(text,out)
    assert body=="[D1_P1](인물) 고객 업무"
    assert [p for p in pos if p is not None]==list(range(3,len(text)))
    assert list(runs(bytearray([0,1,1,0,1])))==[(1,3),(4,5)]
    print("V7_FRONTEND_REGRESSION_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--threads",type=int,default=2)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--include-b171",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    from .v7_answer_replay import EVAL,AUDIT,DOC_SHA,load_detector
    from .v7_preservation_eval import entities
    from .v7_protection_policy import protected
    from .s2_pseudonymizer import prepare_from_detection,READY
    from .s2_project_projection import project
    from .v7_frontend_contract_test import main as contract_test
    contract_test()
    path=EVAL/"holdout_labeled.jsonl"
    need(hashlib.sha256(path.read_bytes()).hexdigest()==DOC_SHA,"A187_SOURCE_HASH")
    datasets=[("A187",path,187)]
    if a.include_b171:datasets.append(("B171",Path.home()/"Downloads/blind_eval.jsonl",171))
    import torch
    torch.set_num_threads(a.threads);torch.set_num_interop_threads(a.threads)
    det=load_detector(a);key=b"x"*32 # isolated audit only; never use for storage
    reports=[]
    for name,path,n in datasets:
        rows=[json.loads(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        need(len(rows)==n and len({r["id"] for r in rows})==n,"DATASET_COUNT")
        totals=Counter();reasons=Counter();remaining=Counter();remasked=Counter();start=time.perf_counter()
        for i,row in enumerate(rows,1):
            text=row["text"];typed,meta=det.detect(text)
            baseline=protected(typed,meta,len(text))
            prep=prepare_from_detection(text,typed,meta,hmac_key=key)
            reasons["prepare:"+prep.decision+":"+prep.reason]+=1
            results={}
            if prep.decision==READY:
                strict=prep.output
                local=project(text,strict,meta,key=key,query=False).search
                for mode,out in (("strict",strict),("local_projection",local)):
                    bits=source_mask(out.replacement_intervals,len(text))
                    body,pos=rendered(text,out)
                    # Equal rendered text has identical detector input. Share results.
                    if mode=="local_projection" and body==results["strict"][4]:
                        ok,removed,why,passes=results["strict"][1:4]+(results["strict"][5],)
                    else:ok,removed,why,passes=rescan(body,pos,det)
                    results[mode]=(bits,ok,removed,why,body,passes)
            # Gold only after every prediction for this document.
            gold=entities(row);gp=source_mask([dict(start=s,end=t) for _,s,t in gold],len(text))
            totals["documents"]+=1
            totals["ready"]+=prep.decision==READY
            totals["original_gold_chars"]+=sum(gp)
            if prep.decision==READY:
                for mode,(bits,ok,removed,why,body,passes) in results.items():
                    totals[mode+"_gold_chars"]+=sum(gp)
                    totals[mode+"_ingress_leak_chars"]+=sum(g and not m for g,m in zip(gp,bits))
                    totals[mode+"_newly_exposed_gold_chars"]+=sum(g and old and not new for g,old,new in zip(gp,baseline,bits))
                    totals[mode+"_nonpii_masked_chars"]+=sum(not g and m and not c.isspace() for g,m,c in zip(gp,bits,text))
                    totals[mode+"_rescans_passed"]+=ok
                    totals[mode+"_scan_passes"]+=passes
                    reasons[mode+"_rescan:"+why]+=1
                    released={j for j,(old,new) in enumerate(zip(baseline,bits)) if old and not new}
                    totals[mode+"_released_chars"]+=len(released)
                    totals[mode+"_released_chars_remasked"]+=len(released&removed)
                    totals[mode+"_release_docs_blocked"]+=bool(released and not ok)
                    if ok:
                        totals[mode+"_final_gold_chars"]+=sum(gp)
                        totals[mode+"_final_leak_chars"]+=sum(g and not m and j not in removed for j,(g,m) in enumerate(zip(gp,bits)))
                        totals[mode+"_additional_nonpii_remasked_chars"]+=sum(not gp[j] and not text[j].isspace() for j in removed)
                    if mode=="strict":
                        extra=[m and not g and not c.isspace() for m,g,c in zip(bits,gp,text)]
                        for s,t in runs(extra):remaining[category(s,t,typed,meta)]+=t-s
                        for s,t in runs([j in removed and not gp[j] for j in range(len(text))]):remasked[category(s,t,typed,meta)]+=t-s
            if i%20==0 or i==n:print("V7_FRONTEND_REGRESSION_PROGRESS",json.dumps(dict(dataset=name,done=i,total=n)),flush=True)
        report=dict(dataset=name,counts=dict(totals),prepare_and_scan_status=dict(reasons),
                    remaining_strict_overmask_by_source=dict(remaining),rescan_overmask_by_source=dict(remasked),
                    seconds=round(time.perf_counter()-start,2),db_writes=False,external_calls=0,
                    scope="automatic_READY_only_no_manual_review_rebuild",
                    independent_test=False)
        reports.append(report);print("V7_FRONTEND_REGRESSION_RESULT",json.dumps(report,ensure_ascii=False),flush=True)
    out=AUDIT/"e2e_runtime"/("frontend_regression_"+str(time.time_ns())+".json")
    out.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(reports,f,ensure_ascii=False,indent=2)
    print("V7_FRONTEND_REGRESSION_COMPLETE",json.dumps(dict(report=str(out),db_writes=False,external_calls=0)),flush=True)

if __name__=="__main__":main()
