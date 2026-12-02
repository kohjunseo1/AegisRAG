"""Offline paired evaluation of V7 protection versus context-confirmed status preservation.
Historical development datasets only. No DB, provider calls, model changes or deployment.
Gold is used solely by the scorer after the candidate decision.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

LABELS=("person","phone_number","email","address","resident_registration_number","account_number","card_number")
PROTECTION_KEYS=("mask_intervals","review_events","raw_spans","core_mask_intervals","uncertainty_candidates")

def need(ok,code):
    if not ok:raise RuntimeError(code)

def bounds(e,n):
    a,b=e.get("start"),e.get("end")
    need(type(a) is int and type(b) is int and 0<=a<b<=n,"INVALID_OFFSET")
    return a,b

def covered(spans,n):
    m=bytearray(n)
    for e in spans:
        a,b=bounds(e,n);m[a:b]=b"\x01"*(b-a)
    return m

def protected(typed,meta,n):
    return covered([*typed,*(e for k in PROTECTION_KEYS for e in meta.get(k,[]))],n)

def overlap(a,b,e):
    return a<e["end"] and e["start"]<b

def candidate(text,typed,meta,classify):
    """A narrow candidate; no arbitrary unmasking of PERSON or other labels.
    Require the existing explicit grammatical status guard AND its exact
    PERSON suppression event. Reject independently protected or ambiguous spans.
    """
    original=protected(typed,meta,len(text))
    result=bytearray(original)
    accepted=[]
    if meta.get("unmapped_non_o_uncovered_tokens")!=0:return result,accepted
    for e in meta.get("guard_events",[]):
        if e.get("label")!="person" or e.get("reason")!="event_status_nominal":continue
        a,b=bounds(e,len(text))
        if classify(text,a,b)!="event_status_nominal":continue
        if not all(original[a:b]):continue
        if any(overlap(a,b,x) for x in typed):continue
        if any(overlap(a,b,x) for k in ("review_events","uncertainty_candidates") for x in meta.get(k,[])):continue
        raw=[x for x in meta.get("raw_spans",[]) if overlap(a,b,x)]
        if not raw or any(x.get("label")!="person" or bounds(x,len(text))!=(a,b) for x in raw):continue
        result[a:b]=b"\x00"*(b-a)
        accepted.append((a,b))
    return result,accepted

def entities(row):
    out=set()
    for e in row["entities"]:
        if e["label"] not in LABELS:continue
        a,b=bounds(e,len(row["text"]))
        if "text" in e:need(row["text"][a:b]==e["text"],"GOLD_TEXT_OFFSET_MISMATCH")
        out.add((e["label"],a,b))
    return out

def safe_rate(a,b):
    return a/b if b else None

def score(counter,gold,typed,mask,text):
    actual={(e["label"],*bounds(e,len(text))) for e in typed if e["label"] in LABELS}
    gp=covered([dict(start=a,end=b) for _,a,b in gold],len(text))
    counter["docs"]+=1
    counter["tp"]+=len(actual&gold);counter["fp"]+=len(actual-gold);counter["fn"]+=len(gold-actual)
    for l in LABELS:
        g={e for e in gold if e[0]==l};p={e for e in actual if e[0]==l}
        counter[l+":tp"]+=len(g&p);counter[l+":fp"]+=len(p-g);counter[l+":fn"]+=len(g-p)
        counter[l+":gold_chars"]+=sum(b-a for _,a,b in g)
        counter[l+":leak_chars"]+=sum(sum(not c for c in mask[a:b]) for _,a,b in g)
    counter["gold_chars"]+=sum(gp)
    counter["leak_chars"]+=sum(g and not m for g,m in zip(gp,mask))
    counter["fully_exposed_entities"]+=sum(not any(mask[a:b]) for _,a,b in gold)
    counter["partly_or_fully_exposed_entities"]+=sum(not all(mask[a:b]) for _,a,b in gold)
    counter["nonpii_chars"]+=sum(not g and not c.isspace() for g,c in zip(gp,text))
    counter["overmasked_nonpii_chars"]+=sum(not g and m and not c.isspace() for g,m,c in zip(gp,mask,text))

def metrics(c):
    def prf(prefix=""):
        tp,fp,fn=(c[prefix+k] for k in ("tp","fp","fn"))
        return dict(tp=tp,fp=fp,fn=fn,precision=safe_rate(tp,tp+fp),
                    recall=safe_rate(tp,tp+fn),f1=safe_rate(2*tp,2*tp+fp+fn))
    return dict(documents=c["docs"],entity=prf(),
                pii_char_recall=safe_rate(c["gold_chars"]-c["leak_chars"],c["gold_chars"]),
                leak_chars=c["leak_chars"],fully_exposed_entities=c["fully_exposed_entities"],
                partly_or_fully_exposed_entities=c["partly_or_fully_exposed_entities"],
                nonpii_preservation=safe_rate(c["nonpii_chars"]-c["overmasked_nonpii_chars"],c["nonpii_chars"]),
                overmasked_nonpii_chars=c["overmasked_nonpii_chars"],
                per_type={l:dict(**prf(l+":"),leak_chars=c[l+":leak_chars"],
                          pii_char_recall=safe_rate(c[l+":gold_chars"]-c[l+":leak_chars"],c[l+":gold_chars"])) for l in LABELS})

def self_test():
    from .v7_frozen import classify_nonperson
    t="결제 알림 미수신"
    a,b=t.index("미수신"),len(t)
    e=dict(label="person",start=a,end=b)
    meta=dict(raw_spans=[e],mask_intervals=[e],core_mask_intervals=[e],guard_events=[dict(e,reason="event_status_nominal")],
              review_events=[],uncertainty_candidates=[],unmapped_non_o_uncovered_tokens=0)
    m,ok=candidate(t,[],meta,classify_nonperson)
    assert ok==[(a,b)] and not any(m)
    for changed in (dict(meta,review_events=[e]),dict(meta,raw_spans=[dict(e,label="address")]),
                    dict(meta,unmapped_non_o_uncovered_tokens=1)):
        m,ok=candidate(t,[],changed,classify_nonperson)
        assert not ok and all(m[a:b])
    m,ok=candidate(t,[e],meta,classify_nonperson)
    assert not ok and all(m[a:b])
    # Offsets always belong to the input text, not a different fixture.
    negative="고객명: 미수신"
    na=negative.index("미수신");nb=na+len("미수신")
    ne=dict(label="person",start=na,end=nb)
    nm=dict(meta,raw_spans=[ne],mask_intervals=[ne],core_mask_intervals=[ne],
            guard_events=[dict(ne,reason="event_status_nominal")])
    assert classify_nonperson(negative,na,nb) is None
    m,ok=candidate(negative,[],nm,classify_nonperson)
    assert not ok and all(m[na:nb])
    # Invalid coordinates still fail closed.
    try:covered([dict(start=0,end=len(negative)+1)],len(negative))
    except RuntimeError as exc:assert str(exc)=="INVALID_OFFSET"
    else:raise AssertionError("INVALID_OFFSET_ACCEPTED")
    c=Counter();score(c,{("person",a,b)},[e],covered([e],len(t)),t)
    assert metrics(c)["entity"]["f1"]==1 and metrics(c)["pii_char_recall"]==1
    print("V7_PRESERVATION_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--threads",type=int,default=2)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--include-b171",action="store_true",help="Use previously evaluated historical B171 at its existing local path")
    a=p.parse_args();self_test()
    if a.self_test:return
    from .v7_answer_replay import AUDIT,EVAL,DOC_SHA,load_detector
    from .v7_frozen import classify_nonperson
    path=EVAL/"holdout_labeled.jsonl"
    need(hashlib.sha256(path.read_bytes()).hexdigest()==DOC_SHA,"A187_SOURCE_HASH")
    datasets=[("A187",path,187)]
    if a.include_b171:
        datasets.append(("B171",Path.home()/"Downloads/blind_eval.jsonl",171))
    import torch
    torch.set_num_threads(a.threads);torch.set_num_interop_threads(a.threads)
    detector=load_detector(a)
    reports=[]
    for tag,path,n in datasets:
        rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        need(len(rows)==n and len({r["id"] for r in rows})==n,"DATASET_COUNT")
        baseline=Counter();changed=Counter();diag=Counter();times=[]
        for i,r in enumerate(rows,1):
            text=r["text"];start=time.perf_counter()
            typed,meta=detector.detect(text)
            times.append(time.perf_counter()-start)
            old=protected(typed,meta,len(text))
            new,accepted=candidate(text,typed,meta,classify_nonperson)
            # Gold is not an input to either detector or candidate decision.
            gold=entities(r)
            score(baseline,gold,typed,old,text);score(changed,gold,typed,new,text)
            gp=covered([dict(start=x,end=y) for _,x,y in gold],len(text))
            diag["changed_documents"]+=bool(accepted)
            diag["released_spans"]+=len(accepted)
            diag["newly_exposed_gold_chars"]+=sum(g and o and not m for g,o,m in zip(gp,old,new))
            diag["review_documents"]+=bool(meta.get("review_events"))
            diag["unmapped_tokens"]+=meta.get("unmapped_non_o_uncovered_tokens",0)
            diag["forward_calls"]+=meta.get("forward_calls",0)
            if i%25==0 or i==n:print("V7_PRESERVATION_PROGRESS",json.dumps(dict(dataset=tag,completed=i,total=n)),flush=True)
        t=sorted(times)
        report=dict(dataset=tag,source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    baseline=metrics(baseline),candidate=metrics(changed),diagnostics=dict(diag),
                    detector_seconds=dict(total=sum(times),p50=t[(n-1)//2],p95=t[int(.95*(n-1))]),
                    candidate_safe_on_sample=diag["newly_exposed_gold_chars"]==0,
                    preservation_improved=changed["overmasked_nonpii_chars"]<baseline["overmasked_nonpii_chars"])
        reports.append(report)
        print("V7_PRESERVATION_RESULT",json.dumps(report,ensure_ascii=False),flush=True)
    out=AUDIT/"e2e_runtime"/("preservation_"+str(time.time_ns())+".json")
    out.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(dict(reports=reports,db_writes=False,deployed=False,independent_test=False),f,ensure_ascii=False,indent=2)
    print("V7_PRESERVATION_COMPLETE",json.dumps(dict(report=str(out),datasets=len(reports),db_writes=False,deployed=False)),flush=True)

if __name__=="__main__":main()
