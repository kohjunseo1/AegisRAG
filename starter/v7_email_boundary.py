"""Conservative email boundary candidate, not enabled in the frozen detector.

Expand only a partially detected typed email inside a valid common ASCII
dot-atom address and DNS-style domain. Do not add unanchored regex-only
entities, shrink spans, merge different types, or clear review events.
Internationalized/quoted addresses are outside this candidate's coverage.
"""
import re
from .v7_validated import cover,require
from .v7_frozen import validate_spans

ATOM=r"[A-Za-z0-9!#$%&'*+/=?^_\x60{|}~-]+"
LOCAL=ATOM+r"(?:\."+ATOM+r")*"
DOMAIN_LABEL=r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL=re.compile(r"(?<![A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~@-])(?P<local>"+LOCAL+r")@(?P<domain>(?:"+DOMAIN_LABEL+r"\.)+[A-Za-z]{2,63})(?![A-Za-z0-9_@-]|\.[A-Za-z0-9-])")
def overlap(a,b,e):return a<e["end"] and e["start"]<b

def union(intervals):
    out=[]
    for a,b in sorted((e["start"],e["end"]) for e in intervals):
        if out and a<=out[-1]["end"]:out[-1]["end"]=max(b,out[-1]["end"])
        else:out.append(dict(start=a,end=b))
    return out

def repair(text,typed,meta):
    result=[dict(e) for e in typed];masks=list(meta["mask_intervals"]);audit=list(meta["audit_events"])
    for m in EMAIL.finditer(text):
        a,b=m.span()
        if len(m["local"])>64 or b-a>254:continue
        hits=[i for i,e in enumerate(result) if overlap(a,b,e)]
        if len(hits)!=1:continue
        i=hits[0];e=result[i]
        if e["label"]!="email" or not (a<=e["start"]<e["end"]<=b) or (a,b)==(e["start"],e["end"]):continue
        # Do not change an unresolved classification or an independently typed conflict.
        if any(overlap(a,b,x) and x.get("label") not in ("email",None)
               for key in ("raw_spans","review_events","uncertainty_candidates")
               for x in meta.get(key,[])):continue
        result[i]=dict(label="email",start=a,end=b)
        masks.append(dict(start=a,end=b))
        audit.append(dict(label="email",start=a,end=b,previous_start=e["start"],previous_end=e["end"],
                          source="email_boundary_candidate_v1",action="expanded_typed_boundary"))
    result=validate_spans(text,result);masks=union(masks)
    require(all(not x or y for x,y in zip(cover(meta["mask_intervals"],len(text)),cover(masks,len(text)))),"EMAIL_PROTECTION_REGRESSION")
    return result,dict(meta,entities=result,mask_intervals=masks,audit_events=audit)

class EmailBoundaryDetector:
    """Apply the development-validated refinement at new inference boundaries.
    Persisted detections and the frozen base model are not rewritten.
    """
    def __init__(self,detector):self.detector=detector
    def detect(self,text):
        typed,meta=self.detector.detect(text)
        return repair(text,typed,meta)


def self_test():
    samples=["a.b+tag@sub.example.com","alpha-beta@work.example.invalid","abc_12@dept.example.co.kr","ops@xn--test.example"]
    for address in samples:
        text="이메일: "+address+" 입니다."
        a=text.index(address);b=a+len(address)
        e=dict(label="email",start=a,end=b-2)
        meta=dict(mask_intervals=[e],audit_events=[],raw_spans=[e],review_events=[],uncertainty_candidates=[])
        got,m=repair(text,[e],meta)
        assert got==[dict(label="email",start=a,end=b)]
        assert m["mask_intervals"]==[dict(start=a,end=b)]
        assert repair(text,[],dict(meta,mask_intervals=[]))[0]==[]
        assert repair(text,[dict(e,label="person")],meta)[0]==[dict(e,label="person")]
        conflict=dict(label="phone_number",start=b-2,end=b)
        assert repair(text,[e,conflict],meta)[0]==[e,conflict]
        assert repair(text,got,m)[0]==got
    print("V7_EMAIL_BOUNDARY_SELF_TEST_PASS",flush=True)

def audit(a):
    import json,os,time
    from collections import Counter
    from .v7_raw_ingestion import read_source,load_detector
    from .v7_protection_policy import effective_masks
    from .v7_preservation_eval import entities,score,metrics
    from .s2_pseudonymizer import prepare_from_detection
    from .v7_ranking import emit
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false",
        PII_NUM_THREADS=str(a.threads))
    import torch
    torch.set_num_threads(a.threads)
    raw=read_source(a.documents);detector=load_detector(a);out={}
    gate_transitions=Counter();changes=0;t=time.perf_counter()
    # All model and policy decisions precede reading evaluation annotations.
    for i,(d,row) in enumerate(sorted(raw.items()),1):
        text=row["text"];before,meta=detector.detect(text)
        after,newmeta=repair(text,before,meta)
        oldmask=cover(effective_masks(text,before,meta),len(text))
        newmask=cover(effective_masks(text,after,newmeta),len(text))
        require(all(not x or y for x,y in zip(oldmask,newmask)),"EMAIL_EFFECTIVE_PROTECTION_REGRESSION")
        require([e for e in before if e["label"]!="email"]==[e for e in after if e["label"]!="email"],"EMAIL_OTHER_LABEL_DRIFT")
        oldgate=prepare_from_detection(text,before,meta,hmac_key=b"synthetic-audit-only-key-32-bytes")
        newgate=prepare_from_detection(text,after,newmeta,hmac_key=b"synthetic-audit-only-key-32-bytes")
        gate_transitions[oldgate.decision+"->"+newgate.decision]+=1
        if before!=after:
            changes+=1
            emit("V7_EMAIL_AUDIT_CHANGE",doc_id=d,old=[(e["start"],e["end"]) for e in before if e["label"]=="email"],
                 new=[(e["start"],e["end"]) for e in after if e["label"]=="email"],
                 gate_before=oldgate.decision,gate_after=newgate.decision,raw_values_logged=False)
        out[d]=(before,after,oldmask,newmask)
        if i%25==0:emit("V7_EMAIL_AUDIT_PROGRESS",done=i,total=len(raw))
    oldstats=Counter();newstats=Counter();seen=set()
    for line in a.documents.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        row=json.loads(line);d=str(row["id"]);text=row["text"]
        require(d not in seen and d in out and raw[d]["text"]==text,"EMAIL_GOLD_SCOPE");seen.add(d)
        gold=entities(row);before,after,oldmask,newmask=out[d]
        score(oldstats,gold,before,oldmask,text);score(newstats,gold,after,newmask,text)
    require(seen==set(out),"EMAIL_GOLD_SCOPE")
    emit("V7_EMAIL_AUDIT_COMPLETE",changed_docs=changes,gate_transitions=dict(gate_transitions),
         baseline=metrics(oldstats),candidate=metrics(newstats),
         seconds=round(time.perf_counter()-t,3),db_writes=False,production_enabled=False)


def main():
    import argparse
    from pathlib import Path
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audit",action="store_true")
    p.add_argument("--documents",type=Path,default=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4)
    a=p.parse_args();require(1<=a.threads<=8,"EMAIL_AUDIT_ARGS")
    self_test()
    if a.audit:audit(a)


if __name__=="__main__":main()
