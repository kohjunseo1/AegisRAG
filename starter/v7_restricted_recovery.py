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
    require(all(_covered(x,masks) for x in spans+events),"RECOVERY_MASK_COVERAGE")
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
