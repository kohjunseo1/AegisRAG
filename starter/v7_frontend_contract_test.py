"""Model-free tests for actual P1 pseudonymization and empty input boundaries."""
from .v7_preservation_eval import self_test as policy_test
from .v7_protection_policy import effective_masks
from .s2_pseudonymizer import prepare,prepare_from_detection,V7_POLICY,READY,BLOCKED
from .s2_query_controller import from_detector
from .v7_context_validated import ContextValidatedOnepass

def main():
    policy_test()
    class Never:
        def detect(self,text):raise AssertionError("MODEL_MUST_NOT_RUN")
    key=b"x"*32
    for text in (""," \t\n",None):
        p=prepare(text,Never(),hmac_key=key)
        assert p.decision==BLOCKED and p.reason=="invalid_text"
        assert from_detector(text,Never(),key=key,lookup=lambda _:False).status=="INVALID_INPUT"
    det=object.__new__(ContextValidatedOnepass)
    for text in (""," \r\n\t"):
        typed,meta=det.detect(text)
        assert typed==[] and meta["forward_calls"]==0 and not meta["mask_intervals"]
    text="결제 알림 미수신"
    a=text.index("미수신");b=len(text)
    e=dict(start=a,end=b,label="person")
    meta=dict(policy=V7_POLICY,source="v7_context_validated",deployment_approved=False,
              status=READY,entities=[],raw_spans=[e],mask_intervals=[e],
              core_mask_intervals=[e],uncertainty_candidates=[],review_events=[],review=[],
              audit_events=[],guard_events=[dict(e,reason="event_status_nominal")],
              unmapped_non_o_uncovered_tokens=0)
    assert effective_masks(text,[],meta)==[]
    p=prepare_from_detection(text,[],meta,hmac_key=key)
    assert p.decision==READY and p.output.sanitized_text==text
    p=prepare_from_detection(text,[],dict(meta,guard_events=[]),hmac_key=key)
    assert p.decision==READY and "미수신" not in p.output.sanitized_text
    p=prepare_from_detection(text,[],dict(meta,mask_intervals=[]),hmac_key=key)
    assert p.decision==BLOCKED and p.reason=="lost_detector_protection"
    print("V7_FRONTEND_CONTRACT_SELF_TEST_PASS",flush=True)

if __name__=="__main__":main()
