"""Local synthetic-only HTTP E2E smoke; never runs against the original DB.

Optional ACL fixture temporarily assigns two previously unassigned READY
documents. Cleanup restores their metadata and retires the test staff account.
Audit rows are retained. No document ingestion, model training, or Gold access.
"""
import argparse
from contextlib import contextmanager
import getpass
import secrets
import time
import requests
from psycopg.types.json import Jsonb
from . import config
from .business_admin import connection,password_hash,LOCK_ID
from .v7_acl_runtime import target_guard
from .v7_ranking import require,emit

BASE="http://127.0.0.1:8080"
OWN_DOC="H0141"
TEAM_DOC="H0012"
Q_OWN="김서연 고객 한도 상향 심사 어떻게 됐어?"
Q_TEAM="카드 결제 오류 관련 상담 내역 알려줘"
Q_NEG="화성에 있는 호텔 추천해줘"

def checked(r):
    require(r.ok,"HTTP_"+str(r.status_code))
    return r.json()

def login(name,password):
    s=requests.Session();s.trust_env=False;s.headers["Origin"]=BASE
    checked(s.post(BASE+"/api/login",json=dict(login_id=name,password=password),timeout=20))
    me=checked(s.get(BASE+"/api/me",timeout=20))
    require(not me["must_change_password"],"PASSWORD_CHANGE_REQUIRED")
    s.headers["X-CSRF-Token"]=me["csrf"]
    return s,me

def query(s,q,cid):
    t=time.perf_counter()
    r=checked(s.post(BASE+"/api/chat",json=dict(query=q,k=3,conversation_id=cid),timeout=240))
    return r,round(time.perf_counter()-t,3)

def ids(r):return {d["doc_id"] for d in r.get("docs",[])}
def displayed(r):return set(r.get("display_source_ids",[]))
def no_restore(r):return not(r.get("restored") or r.get("document_restored") or r.get("restore_authorized"))

@contextmanager
def fixture(own_doc=OWN_DOC,team_doc=TEAM_DOC):
    require(own_doc!=team_doc,"FIXTURE_DISTINCT_DOCS")
    suffix=secrets.token_hex(5);team="V7E2E_"+suffix
    emp=team+"_A";peer=team+"_B";pw=secrets.token_urlsafe(32)
    assignments={own_doc:emp,team_doc:peer}
    def audit(c,action):
        actor=c.execute("SELECT user_id FROM auth.user_info WHERE login_id='businessadmin' AND status='ACTIVE'").fetchone()
        require(actor is not None,"FIXTURE_ADMIN")
        c.execute("""INSERT INTO auth.permission_change_log(actor_user_id,target_user_id,action,reason,after_value)
                    VALUES (%s,%s,%s,'격리 합성 E2E 권한 검증',%s)""",
                  (actor["user_id"],uid,action,Jsonb(dict(team_id=team,document_ids=sorted(assignments)))))
    with connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
        require(c.execute("SELECT current_database() AS db").fetchone()["db"]==config.DB_NAME and (config.DB_NAME=="aegisrag_v7_rebuild" or config.V7_HOLDOUT2_FINAL),"FIXTURE_DB")
        rows=c.execute("""SELECT document_id,metadata_status,owner_employee_id,team_id,privacy_status FROM rag.document_info
                        WHERE document_id=ANY(%s) FOR UPDATE""",(sorted(assignments),)).fetchall()
        require(len(rows)==2 and all(r["metadata_status"]=="PENDING" and r["owner_employee_id"] is None and r["team_id"] is None
                    and r["privacy_status"]=="READY" for r in rows),"FIXTURE_DOCS_NOT_UNASSIGNED")
        c.execute("INSERT INTO auth.team_info(team_id,team_name) VALUES (%s,%s)",(team,"격리 E2E 시험팀 "+suffix))
        for e in (emp,peer):
            c.execute("""INSERT INTO auth.employee_info(employee_id,team_id,position_code,verification_status)
                        VALUES (%s,%s,'사원','CONFIRMED')""",(e,team))
        c.execute("""INSERT INTO auth.team_position_policy(team_id,position_code,search_scope,can_restore)
                    VALUES (%s,'사원','OWN',false)""",(team,))
        uid=c.execute("""INSERT INTO auth.user_info(login_id,password_hash,employee_id,role_code,must_change_password)
                    VALUES (%s,%s,%s,'STAFF',false) RETURNING user_id""",(emp,password_hash(pw),emp)).fetchone()["user_id"]
        for d,e in assignments.items():
            c.execute("UPDATE rag.document_info SET owner_employee_id=%s,team_id=%s,metadata_status='CONFIRMED' WHERE document_id=%s",(e,team,d))
        audit(c,"V7_E2E_ACL_SETUP")
    emit("V7_E2E_ACL_FIXTURE_CREATED",team_id=team,documents=sorted(assignments),password_logged=False)
    def scope(value,restore_person=False):
        require(value in ("OWN","TEAM","NONE") and (not restore_person or value!="NONE"),"FIXTURE_SCOPE")
        with connection() as c:
            c.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            from .business_admin import checked_restore,write_policy
            levels=checked_restore({"person":"FULL"} if restore_person else {},value)
            write_policy(c,team,"사원",value,bool(restore_person),levels,True)
            audit(c,"V7_E2E_ACL_"+value)
    try:yield emp,pw,scope
    finally:
        with connection() as c:
            c.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            # No destructive deletes; never overwrite an unrelated reassignment.
            for d,e in assignments.items():
                require(c.execute("""UPDATE rag.document_info SET owner_employee_id=NULL,team_id=NULL,metadata_status='PENDING'
                          WHERE document_id=%s AND owner_employee_id=%s AND team_id=%s AND metadata_status='CONFIRMED'""",
                          (d,e,team)).rowcount==1,"FIXTURE_CLEANUP_DRIFT")
            c.execute("UPDATE auth.user_info SET status='RETIRED' WHERE user_id=%s",(uid,))
            c.execute("UPDATE auth.team_position_policy SET search_scope='NONE',can_restore=false WHERE team_id=%s",(team,))
            c.execute("UPDATE auth.employee_info SET verification_status='PENDING' WHERE team_id=%s",(team,))
            c.execute("UPDATE auth.team_info SET is_active=false WHERE team_id=%s",(team,))
            audit(c,"V7_E2E_ACL_CLEANUP")
        emit("V7_E2E_ACL_FIXTURE_CLEANED",team_id=team,metadata_restored=True,account_retired=True,audit_retained=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--acl-fixture",action="store_true")
    p.add_argument("--expect-restore",action="store_true")
    p.add_argument("--extended-turns",action="store_true",help="Test topic switches, recall, repeated detail, and private recall")
    p.add_argument("--clarification",action="store_true",help="Test actual context-free detail and condition refinement")
    p.add_argument("--clarification-only",action="store_true",help="Run only clarification HTTP regression")
    a=p.parse_args()
    target_guard();require(config.V7_REBUILD_E2E,"E2E_NATIVE_FLAG")
    results=[]
    def test(case,ok,**kw):
        results.append(bool(ok));emit("V7_E2E_CASE",case=case,passed=bool(ok),**kw)
    with requests.Session() as unauth:
        unauth.trust_env=False
        test("unauthenticated_chat",unauth.post(BASE+"/api/chat",json=dict(query=Q_OWN),timeout=20).status_code in (401,403))
    admin,me=login("businessadmin",getpass.getpass("businessadmin 비밀번호: "))
    def clarification_cases(admin):
        cid=secrets.token_hex(16)
        first,t=query(admin,"심사 결과는?",cid)
        test("clarification_initial",first.get("conversation_mode")=="NO_CONTEXT" and not ids(first) and no_restore(first),seconds=t)
        privacy,t=query(admin,"추가 조건: 전화번호",cid)
        test("clarification_private_blocked",privacy.get("conversation_mode")=="PRIVATE_DETAIL" and not ids(privacy) and no_restore(privacy),seconds=t)
        second,t=query(admin,"김서연 고객 한도 상향 심사",cid)
        test("clarification_resolved",second.get("conversation_mode")=="REFINE_CONDITIONS" and OWN_DOC in displayed(second) and OWN_DOC in ids(second),status=second.get("v7_status"),seconds=t,doc_ids=sorted(ids(second)))
        third,t=query(admin,"승인 여부는?",cid)
        test("clarification_followup",third.get("conversation_mode")=="DETAIL" and bool(displayed(third)) and ids(third)<=displayed(second),seconds=t)
        checked(admin.delete(BASE+"/api/v7-history/"+cid,timeout=30))
    if a.clarification_only:
        with admin:
            clarification_cases(admin)
            checked(admin.post(BASE+"/api/logout",timeout=20))
        emit("V7_E2E_CLARIFICATION_COMPLETE",passed=sum(results),total=len(results),holdout2_accessed=False)
        require(all(results),"E2E_CLARIFICATION_CHECK_FAILED")
        return
    with admin:
        test("admin_auth",me.get("synthetic_admin_preview") and me.get("can_review_persons"))
        cid=secrets.token_hex(16)
        first,t=query(admin,Q_OWN,cid)
        test("admin_retrieval",OWN_DOC in displayed(first)<=ids(first),status=first.get("v7_status"),seconds=t,doc_ids=sorted(ids(first)))
        if a.expect_restore:
            test("admin_document_restore",bool(first.get("document_restored")) and first.get("restore_authorized"))
        else:test("restore_disabled",no_restore(first))
        second,t=query(admin,"처리 결과는?",cid)
        test("multiturn_detail",second.get("conversation_mode")=="DETAIL" and bool(displayed(second)) and ids(second)<=displayed(first),status=second.get("v7_status"),seconds=t)
        private,t=query(admin,"그 사람 전화번호도 알려줘",cid)
        test("private_followup_blocked",private.get("conversation_mode")=="PRIVATE_DETAIL" and not ids(private) and no_restore(private),seconds=t)
        fresh,t=query(admin,"처리 결과는?",secrets.token_hex(16))
        test("separate_conversation",fresh.get("conversation_mode")=="NO_CONTEXT" and not ids(fresh) and no_restore(fresh),seconds=t)
        negative,t=query(admin,Q_NEG,secrets.token_hex(16))
        test("irrelevant_query",negative.get("v7_status")=="NO_RELEVANT_EVIDENCE" and not ids(negative) and no_restore(negative),seconds=t)
        opened=checked(admin.get(BASE+"/api/v7-history/"+cid,timeout=30))
        test("history_reopen",len(opened["turns"])==3 and opened["turns"][0]["response"].get("answer")==first.get("answer"))
        if a.extended_turns:
            # Same conversation, two different topics, explicit return to A.
            b,t=query(admin,"출장 결과 보고 내용 알려줘",cid)
            bs=displayed(b)
            test("topic_switch",b.get("conversation_mode")=="NEW_TOPIC" and bool(bs) and not bs&displayed(first),seconds=t,doc_ids=sorted(bs))
            a1,t=query(admin,"처음 질문의 처리 결과는?",cid)
            test("topic_return_first",a1.get("conversation_mode")=="DETAIL" and bool(displayed(a1)) and ids(a1)<=displayed(first),seconds=t,doc_ids=sorted(ids(a1)))
            a2,t=query(admin,"승인 여부는?",cid)
            test("topic_return_continued",a2.get("conversation_mode")=="DETAIL" and bool(displayed(a2)) and ids(a2)<=displayed(first),seconds=t,doc_ids=sorted(ids(a2)))
            priv,t=query(admin,"첫 번째 질문의 전화번호도 알려줘",cid)
            test("topic_recall_private_blocked",priv.get("conversation_mode")=="PRIVATE_DETAIL" and not ids(priv) and no_restore(priv),seconds=t)
            b2,t=query(admin,"두 번째 질문의 처리 결과는?",cid)
            test("topic_return_second",b2.get("conversation_mode")=="DETAIL" and bool(displayed(b2)) and ids(b2)<=bs,seconds=t,doc_ids=sorted(ids(b2)))
            unknown,t=query(admin,"9번째 질문의 처리 결과는?",cid)
            # Unrecognized ordinal must not attach to another topic.
            test("topic_unknown_no_docs",not ids(unknown) and no_restore(unknown),seconds=t)
            isolated,t=query(admin,"처음 질문의 처리 결과는?",secrets.token_hex(16))
            test("topic_cross_conversation_denied",isolated.get("conversation_mode")=="NO_CONTEXT" and not ids(isolated) and no_restore(isolated),seconds=t)
        if a.clarification:clarification_cases(admin)
        review=checked(admin.get(BASE+"/api/v7-review",timeout=30))
        test("review_inventory",review.get("batch_supported") is True and all(x["privacy_status"] in ("READY","REVIEW_REQUIRED") for x in review["items"]),review_items=len(review["items"]))
        if a.acl_fixture:
            with fixture() as (emp,pw,scope):
                staff,sm=login(emp,pw);del pw
                with staff:
                    test("staff_auth",sm["search_scope"]=="OWN" and not sm.get("synthetic_admin_preview"))
                    sid=secrets.token_hex(16)
                    s1,t=query(staff,Q_OWN,sid)
                    test("own_scope",OWN_DOC in ids(s1) and ids(s1)<={OWN_DOC} and no_restore(s1),seconds=t,doc_ids=sorted(ids(s1)))
                    s2,t=query(staff,Q_TEAM,secrets.token_hex(16))
                    test("outside_own_scope",ids(s2)<={OWN_DOC} and no_restore(s2),seconds=t,doc_ids=sorted(ids(s2)))
                    test("staff_review_forbidden",staff.get(BASE+"/api/v7-review",timeout=30).status_code in (401,403))
                    test("cross_account_history",staff.get(BASE+"/api/v7-history/"+cid,timeout=30).status_code==404)
                    scope("TEAM")
                    test("history_after_scope_change",staff.get(BASE+"/api/v7-history/"+sid,timeout=30).status_code in (404,409))
                    s3,t=query(staff,Q_TEAM,secrets.token_hex(16))
                    test("team_scope",TEAM_DOC in ids(s3) and ids(s3)<={OWN_DOC,TEAM_DOC} and no_restore(s3),seconds=t,doc_ids=sorted(ids(s3)))
                    scope("NONE")
                    s4,t=query(staff,Q_OWN,secrets.token_hex(16))
                    test("revoked_scope",not ids(s4) and no_restore(s4),seconds=t)
                    checked(staff.post(BASE+"/api/logout",timeout=20))
        checked(admin.delete(BASE+"/api/v7-history/"+cid,timeout=30))
        test("history_delete",admin.get(BASE+"/api/v7-history/"+cid,timeout=30).status_code==404)
        checked(admin.post(BASE+"/api/logout",timeout=20))
    emit("V7_E2E_SERVICE_COMPLETE",passed=sum(results),total=len(results),acl_fixture=a.acl_fixture,
         restore_expected=a.expect_restore,extended_turns=a.extended_turns,clarification=a.clarification,review_mutations=0,holdout2_accessed=False,
         hcx_generation_quality_verified=False,incremental_refresh_tested=False)
    require(all(results),"E2E_SERVICE_CHECK_FAILED")

if __name__=="__main__":main()
