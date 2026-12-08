"""Conservative local document recovery. No gold, automatic human approval,
unmasking, or guessed canonical values. The original protection union is
retained; disputed or invalid entities become irreversible residual masks."""
from .s2_pseudonymizer import (READY, REVIEW, BLOCKED, Prepared, PseudonymizationError,
    prepare_from_detection, canonicalize, pseudonymize_local, _spans, _merge_intervals, _covered, _no_overlaps)
from .v7_answer_replay import SECRET
from .v7_ranking import require

VALUE_ERRORS={"invalid_phone_value","invalid_email_value","invalid_account_value","invalid_number_value","empty_canonical_value"}
def overlaps(a,b):return a["start"]<b["end"] and b["start"]<a["end"]

def recover(doc,row,typed,meta,detector,key):
    from .v7_document_review import prepare_document,review_items
    text=row["text"]
    first=prepare_from_detection(text,typed,meta,hmac_key=key)
    if first.decision==READY:return first.output,dict(reason="ordinary_ready",dropped=0,rescan_extra=0)
    if SECRET.search(text) or not text.strip() or not (first.decision==REVIEW and first.reason=="detector_review" or first.decision==BLOCKED and first.reason in VALUE_ERRORS):
        return None,dict(reason=first.reason)
    if meta.get("unmapped_non_o_uncovered_tokens")!=0:return None,dict(reason="unmapped")
    # Validate the existing contract before any recovery. No field is
    # relabeled and no protection interval is removed.
    spans=_spans(typed,len(text),labeled=True,name="typed")
    masks=_merge_intervals(_spans(meta["mask_intervals"],len(text),labeled=False,name="masks"))
    events=_spans(meta["review_events"],len(text),labeled=False,name="review")
    require(_no_overlaps(spans),"RECOVERY_TYPED_OVERLAP")
    require(all(_covered(x,masks) for x in spans),"RECOVERY_MASK_COVERAGE")
    # Some review offsets extend beyond the detector mask union. Their
    # validated offsets are themselves protection obligations; add them,
    # never remove them or claim the uncertain label is correct.
    masks=_merge_intervals(masks+events)
    for k in ("raw_spans","core_mask_intervals","uncertainty_candidates"):
        require(all(_covered(x,masks) for x in _spans(meta[k],len(text),labeled=False,name=k)),"RECOVERY_PROTECTION")
    uncertain=[dict(start=x["start"],end=x["end"]) for x in review_items(text,spans,masks,events)]
    retained=[]
    for e in spans:
        if any(overlaps(e,x) for x in uncertain):continue
        try:canonicalize(e["label"],text[e["start"]:e["end"]])
        except PseudonymizationError:continue
        retained.append(e)
    extra=[];added=0
    # Use the same residual alias scanner as the authenticated review path.
    # Allow only additional masking, never a fabricated reviewer choice.
    for attempt in range(3):
        residual=[]
        try:
            prepare_document(doc,row,retained,extra,detector,key,original_protection=masks,residual_review=residual)
        except RuntimeError as e:
            if str(e)!="REVIEW_RESIDUAL_RESCAN_PROTECTION_SPANS" or not residual or attempt==2:
                return None,dict(reason="residual_scan_rejected")
            extra.extend(residual);added+=len(residual)
            retained=[e for e in retained if not any(overlaps(e,x) for x in residual)]
            continue
        all_masks=_merge_intervals(masks+extra+retained)
        out=pseudonymize_local(text,dict(decision=READY,entities=retained,entities_for_pseudonymization=retained,
            mask_intervals=all_masks,redaction_intervals=[]),hmac_key=key)
        require(all(_covered(x,_merge_intervals(list(out.replacement_intervals))) for x in masks),"RECOVERY_LOST_PROTECTION")
        return out,dict(reason="restricted_mask_ready",dropped=len(spans)-len(retained),rescan_extra=added)
    return None,dict(reason="residual_scan_rejected")


def self_test():
    from .s2_pseudonymizer import V7_POLICY
    key=b"T"*32
    def metadata(typed,masks,events):
        return dict(policy=V7_POLICY,source="v7_context_validated",deployment_approved=False,
            entities=typed,mask_intervals=masks,raw_spans=typed,core_mask_intervals=masks,
            uncertainty_candidates=events,review_events=events,review=events,audit_events=[],
            unmapped_non_o_uncovered_tokens=0,status=REVIEW if events else READY)
    class CleanDetector:
        def detect(self,text):return [],metadata([],[],[])
    text="업무 처리 기록\n연락처: 010-****-1234\n처리 완료"
    a=text.index("010");b=a+len("010-****-1234")
    typed=[dict(label="phone_number",start=a,end=b)];row=dict(text=text,doc_type="test")
    m=metadata(typed,typed,[])
    out,info=recover("SYNTH",row,typed,m,CleanDetector(),key)
    require(out is not None and info["dropped"]==1 and not out.safe_token_manifest
            and text[a:b] not in out.sanitized_text and "[REDACTED_UNCLASSIFIED]" in out.sanitized_text,
            "RECOVERY_INVALID_VALUE_TEST")
    out,_=recover("SYNTH",row,typed,{**m,"unmapped_non_o_uncovered_tokens":1},CleanDetector(),key)
    require(out is None,"RECOVERY_UNMAPPED_TEST")
    text="업무 담당 가상민 검토 완료";a=text.index("가상민");b=a+3
    e=dict(label="person",start=a,end=b);m=metadata([e],[e],[e])
    out,_=recover("SYNTH",dict(text=text,doc_type="test"),[e],m,CleanDetector(),key)
    require(out is not None and not out.safe_token_manifest and "가상민" not in out.sanitized_text,
            "RECOVERY_REVIEW_NO_TOKEN_TEST")
    print("V7_RESTRICTED_RECOVERY_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
