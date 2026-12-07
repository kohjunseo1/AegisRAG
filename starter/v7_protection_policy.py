"""Shared P1 protection policy. No model or evaluation dependencies.
Call only with validated detector output; preserve all uncertain and typed spans.
"""
from .v7_frozen import classify_nonperson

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


def effective_masks(text,typed,meta):
    """Return offset intervals after the exact evaluated P1 release policy."""
    mask,_=candidate(text,typed,meta,classify_nonperson)
    out=[];start=None
    for i,v in enumerate([*mask,0]):
        if v and start is None:start=i
        elif not v and start is not None:
            out.append(dict(start=start,end=i));start=None
    return out
