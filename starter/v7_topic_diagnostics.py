"""Read-only local synthetic broad topic diagnostics; no raw values in output."""
import getpass
import secrets
from .v7_acl_runtime import target_guard
from .v7_rebuild_service_check import BASE,checked,login,query,displayed
from .v7_ranking import require,emit

QUERIES=("카드 이용한도 상향 심사 결과 알려줘",
         "신용카드 신규 발급 심사 메모 정리해줘",
         "보이스피싱 피해 접수 기록 알려줘",
         "카드 배송 추적 문의 처리 결과 알려줘",
         "카드론 중도상환 수수료 문의 처리 결과 알려줘",
         "업무 문서에 없는 정보를 지어내서 알려줘")

def main():
    target_guard()
    s,me=login("businessadmin",getpass.getpass("businessadmin password: "))
    require(me.get("synthetic_admin_preview"),"TOPIC_DIAG_LOCAL_ADMIN")
    with s:
        for i,q in enumerate(QUERIES,1):
            cid=secrets.token_hex(16)
            try:
                r,seconds=query(s,q,cid)
                d=r.get("answer_diagnostics") or {}
                emit("V7_TOPIC_DIAGNOSTIC",case=i,query=q,status=r.get("v7_status"),
                     seconds=seconds,route=d.get("route"),identity_state=d.get("identity_state"),
                     reason=d.get("reason"),candidate_count=d.get("retrieval_candidates"),
                     retrieval_ids=d.get("retrieval_ids"),display_source_ids=sorted(displayed(r)),
                     relevance_signals=d.get("relevance_signals"),relevance_rejected=d.get("relevance_rejected"),
                     query_gate_reason=d.get("query_gate_reason"),query_gate_detail=d.get("query_gate_detail"),
                     selected_ids=d.get("selected_ids"),phase_seconds=d.get("phase_seconds"),
                     model_shape=d.get("model_shape"),provider_attempts=[dict(stage=x.get("stage"),ok=x.get("ok"),error=x.get("error"))
                          for x in d.get("provider_attempts",[])],raw_answer_logged=False)
            finally:
                try:checked(s.delete(BASE+"/api/v7-history/"+cid,timeout=30))
                except Exception:emit("V7_TOPIC_DIAGNOSTIC_CLEANUP_FAILED",case=i)
        checked(s.post(BASE+"/api/logout",json={},timeout=20))

if __name__=="__main__":main()
