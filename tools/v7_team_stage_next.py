"""Real team staging auth/ACL and incremental writer acceptance.

Only the dedicated 5549 DB created by v7_team_stage.py initial.
No live server, provider, Gold, production credentials, or reset.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from types import SimpleNamespace

from v7_team_stage import (
    ROOT, PRIVATE, DOCS, H1, DB, need, private_file, write_once,
    runtime_env, prepare, wait_db, run,
)

AUTH_DIR = PRIVATE / "auth_state"
CREDENTIALS = PRIVATE / "stage_fixture_credentials.json"
TEAM_A, TEAM_B = "V7STAGE_A", "V7STAGE_B"
EMP_A, EMP_B, EMP_C = "V7STAGE_E1", "V7STAGE_E2", "V7STAGE_E3"
STAFF = "v7stage_staff"
ADMIN = "businessadmin"
ORIGIN = "http://127.0.0.1:8080"


def init_guard():
    from starter import config
    from starter.v7_acl_runtime import target_guard
    from starter.v7_rebuild_store import connect, guard
    need(config.V7_TEAM_STAGING and config.DB_NAME == DB and config.DB_PORT == 5549,
         "STAGE_NEXT_PROFILE")
    env = target_guard()
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        guard(cur)
        cur.execute("SELECT count(*) FROM vault.v7_f2_meta")
        need(cur.fetchone()[0]==1,"STAGE_NEXT_INITIAL_REQUIRED")
    return env,bytes.fromhex(env["HMAC_KEY"])


def fixture_creds():
    if not CREDENTIALS.exists():
        write_once(CREDENTIALS,json.dumps({
            ADMIN:secrets.token_urlsafe(32), STAFF:secrets.token_urlsafe(32)
        }).encode())
    private_file(CREDENTIALS)
    v=json.loads(CREDENTIALS.read_text())
    need(set(v)=={ADMIN,STAFF} and all(isinstance(x,str) and len(x)>=14 for x in v.values()),
         "STAGE_FIXTURE_CREDENTIALS")
    return v


def seed_auth(env,creds):
    from starter import business_admin as ba
    from starter.v7_rebuild_store import connect,guard
    from starter.v7_raw_ingestion import read_source
    with connect(env) as c,c.cursor() as cur:
        guard(cur)
        cur.execute("SELECT pg_advisory_xact_lock(%s)",(ba.LOCK_ID,))
        cur.execute("SELECT login_id FROM auth.user_info WHERE status='ACTIVE'")
        need({x[0] for x in cur.fetchall()} <= {ADMIN,STAFF},"STAGE_UNKNOWN_ACTIVE_ACCOUNTS")
        for t in (TEAM_A,TEAM_B):
            cur.execute("INSERT INTO auth.team_info(team_id,team_name) VALUES (%s,%s) ON CONFLICT(team_id) DO NOTHING",(t,t))
        for emp,t in ((EMP_A,TEAM_A),(EMP_B,TEAM_A),(EMP_C,TEAM_B)):
            cur.execute("""INSERT INTO auth.employee_info(employee_id,team_id,position_code,verification_status)
                VALUES (%s,%s,'사원','CONFIRMED') ON CONFLICT(employee_id) DO NOTHING""",(emp,t))
        for login,role,emp,review in ((ADMIN,"ADMIN",None,True),(STAFF,"STAFF",EMP_A,False)):
            cur.execute("""INSERT INTO auth.user_info(login_id,password_hash,employee_id,role_code,status,
                must_change_password,can_review_persons) VALUES (%s,%s,%s,%s,'ACTIVE',false,%s)
                ON CONFLICT(login_id) DO NOTHING""",(login,ba.password_hash(creds[login]),emp,role,review))
            cur.execute("""SELECT password_hash,employee_id,role_code,status,must_change_password,can_review_persons
                FROM auth.user_info WHERE login_id=%s""",(login,))
            r=cur.fetchone()
            need(r and r[1:]==(emp,role,"ACTIVE",False,review) and ba.password_matches(creds[login],r[0]),
                 "STAGE_FIXTURE_ACCOUNT_DRIFT")
        ids=sorted(read_source(DOCS))[:3]
        need(len(ids)==3,"STAGE_FIXTURE_DOCS")
        for doc,emp,t in zip(ids,(EMP_A,EMP_B,EMP_C),(TEAM_A,TEAM_A,TEAM_B)):
            cur.execute("""UPDATE rag.document_info SET owner_employee_id=%s,team_id=%s,metadata_status='CONFIRMED'
                WHERE document_id=%s AND privacy_status='READY' AND
                ((metadata_status='PENDING' AND owner_employee_id IS NULL AND team_id IS NULL)
                 OR (metadata_status='CONFIRMED' AND owner_employee_id=%s AND team_id=%s))""",
                (emp,t,doc,emp,t))
            need(cur.rowcount==1,"STAGE_FIXTURE_ASSIGNMENT")
        cur.execute("""INSERT INTO auth.team_position_policy(team_id,position_code,search_scope,can_restore)
            VALUES (%s,'사원','NONE',false) ON CONFLICT(team_id,position_code) DO NOTHING""",(TEAM_A,))
    ba.prepare()
    return ids


def request(cookie=None,csrf=None,method="GET"):
    from starlette.requests import Request
    from starter import business_admin as ba
    headers=[(b"origin",ORIGIN.encode())]
    if cookie:headers.append((b"cookie",(ba.COOKIE+"="+cookie).encode()))
    if csrf:headers.append((b"x-csrf-token",csrf.encode()))
    return Request(dict(type="http",method=method,path="/stage",headers=headers,
                        client=("127.0.0.1",12345),scheme="http",server=("127.0.0.1",8080),
                        query_string=b""))


def login(name,password):
    from http.cookies import SimpleCookie
    from starter import business_admin as ba
    r=ba.login(ba.Login(login_id=name,password=password),request(method="POST"))
    need(r.status_code==200,"STAGE_LOGIN")
    cookie=SimpleCookie();cookie.load(r.headers["set-cookie"])
    value=cookie[ba.COOKIE].value
    me=ba.me(request(value))
    need(me["login_id"]==name and not me["must_change_password"],"STAGE_SESSION")
    return value,me


def denied(fn,status):
    from fastapi import HTTPException
    try:fn()
    except HTTPException as exc:
        need(exc.status_code==status,"STAGE_DENIAL_STATUS")
    else:raise RuntimeError("STAGE_DENIAL_MISSING")


def auth_checks(env):
    from starter import business_admin as ba
    from starter.db import rag_conn,vault_conn
    from starter.v7_acl_runtime import ready_scope
    creds=fixture_creds();ids=seed_auth(env,creds)
    admin,am=login(ADMIN,creds[ADMIN]);staff,sm=login(STAFF,creds[STAFF])
    need(am["can_manage_users"] and not am["synthetic_admin_preview"]
         and not sm["can_manage_users"] and not sm["synthetic_admin_preview"],"STAGE_ROLE")
    def current(req,**kw):
        with ba.connection() as c:return ba.current(req,c,**kw)
    denied(lambda:current(request()),401)
    denied(lambda:current(request(staff),manager=True),403)
    denied(lambda:current(request(admin,method="POST"),manager=True),403)
    current(request(admin,am["csrf"],"POST"),manager=True)
    with ba.connection() as c:
        row=c.execute("SELECT current_database() AS db,current_user AS role,has_schema_privilege(current_user,'vault','USAGE') AS vault").fetchone()
        need(row==dict(db=DB,role="auth_user",vault=False),"STAGE_AUTH_ROLE")
    for factory,role,table,forbidden in ((rag_conn,"rag_user","rag.chunks","vault"),
                                        (vault_conn,"vault_user","vault.token_map","rag")):
        with factory() as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT current_database(),current_user,has_schema_privilege(current_user,%s,'USAGE')",(forbidden,))
            need(cur.fetchone()==(DB,role,False),"STAGE_DB_ROLE_"+role)
            cur.execute("SELECT count(*) FROM "+table)
            need(cur.fetchone()[0]>0,"STAGE_ROLE_DATA")
    expected={"OWN":{ids[0]},"TEAM":set(ids[:2]),"ALL":set(ids),"NONE":set()}
    try:
        for scope,want in expected.items():
            levels=ba.checked_restore({"person":"FULL"} if scope!="NONE" else {},scope)
            with ba.connection() as c:
                ba.write_policy(c,TEAM_A,"사원",scope,scope!="NONE",levels,True)
            user,allowed=ba.chat_access(request(staff))
            with rag_conn() as c,c.cursor() as cur:
                got=ready_scope(cur,user,allowed)
            need(got==want and set(allowed)==want,"STAGE_ACL_"+scope)
            need(ba.restore_of(user)["person"]==("NONE" if scope=="NONE" else "FULL"),"STAGE_RESTORE_POLICY")
            print("TEAM_STAGE_REAL_ACL_PASS",scope,"documents="+str(len(got)),flush=True)
        denied(lambda:ba.checked_restore({"account":"FULL"},"OWN"),400)
    finally:
        with ba.connection() as c:
            ba.write_policy(c,TEAM_A,"사원","NONE",False,ba.checked_restore({},"NONE"),True)
    for cookie,me in ((staff,sm),(admin,am)):
        need(ba.logout(request(cookie,me["csrf"],"POST")).status_code==200,"STAGE_LOGOUT")
    print("TEAM_STAGE_REAL_AUTH_PASS signed_session=true csrf=true least_privilege=true synthetic_admin=false provider_calls=0",flush=True)


def append_checks(env,key):
    from starter import v7_reer_bridge as J
    from starter.v7_relation_assets import RELATION_SOURCE,relation_payload
    from starter.v7_gb_store import DEFAULT_ARTIFACT
    from starter.v7_rebuild_store import connect,guard
    from starter.v7_rebuild_review_ui import state
    from starter.v7_rebuild_writer_rehearsal import old_storage
    from starter.v7_rebuild_auto_ingest import ingest_rows
    from starter.v7_rebuild_sources import read_sources,boundary_fixtures
    from starter.v7_raw_ingestion import read_source
    a=SimpleNamespace(documents=DOCS,source=RELATION_SOURCE,data=relation_payload(),
        checkpoint=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123",
        cache=J.AUDIT/"epr17/epr18c3_cpu_scores",
        root=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47",
        gb_artifact=DEFAULT_ARTIFACT,model_dir=None,threads=4,batch=4,allow_download=False)
    os.environ.update(TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",
                      PII_SPANS_FALLBACK="0",PII_SPANS_FILTER="0",PII_NUM_THREADS="4")
    # One previously unseen short H1 record, one long fictional source,
    # and an explicit reserved-token block case. Gate outcomes are observed,
    # not manufactured. The same exact IDs/text are safe to retry.
    base=read_source(DOCS);raw=read_source(H1)
    available=sorted(d for d,v in raw.items() if d not in base and 60<=len(v["text"])<=240)
    need(bool(available),"STAGE_APPEND_SOURCE")
    short=raw[available[0]]
    submitted=[dict(id="STAGE_APPEND_SHORT",text=short["text"],doc_type=short["doc_type"])]
    extra=boundary_fixtures()
    submitted += [dict(extra[-2],id="STAGE_APPEND_LONG"),dict(extra[-1],id="STAGE_APPEND_BLOCK")]
    # Independent acceptance cases, fixed before running the models.
    # Keep the original three IDs and their exact content for safe retry.
    # A review outcome is valid; never choose a label to force READY.
    submitted += [
        dict(id="STAGE_APPEND_GENERAL",doc_type="합성 업무공지",
             text="업무 처리 절차를 검토했습니다. 접수된 요청은 내부 기준에 따라 분류하며, 검토 결과는 다음 회의에서 공유합니다."),
        dict(extra[0],id="STAGE_APPEND_RELATION_A"),
        dict(extra[1],id="STAGE_APPEND_RELATION_B"),
        dict(extra[2],id="STAGE_APPEND_LONG_RELATION"),
    ]
    ids={x["id"] for x in submitted}
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        before=state(cur,a,key)
        existing={d for d,*_ in before[7]}
        need(existing<=set(base)|ids,"STAGE_APPEND_UNEXPECTED_DOCUMENT")
        old=old_storage(cur,before[4])
        old_records=before[5]["records"]
    result=ingest_rows(a,env,key,submitted)
    need(result["failed"]==0,"STAGE_APPEND_ITEM_FAILED")
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        after=state(cur,a,key)
        need(old_storage(cur,before[4])==old,"STAGE_APPEND_OLD_STORAGE_DRIFT")
        need(all(after[4].get(d)==h for d,h in before[4].items()),"STAGE_APPEND_READY_DRIFT")
        need([r for r in after[5]["records"] if r["occurrence"][0] in before[4]]==old_records,
             "STAGE_APPEND_OLD_F2_DRIFT")
        cur.execute("SELECT document_id,privacy_status FROM rag.document_info WHERE document_id=ANY(%s)",(sorted(ids),))
        statuses=dict(cur.fetchall())
        need(set(statuses)==ids and statuses["STAGE_APPEND_BLOCK"]=="BLOCKED","STAGE_APPEND_SCOPE")
        need("READY" in statuses.values(),"STAGE_APPEND_NO_READY")
        need(statuses["STAGE_APPEND_SHORT"]=="REVIEW_REQUIRED","STAGE_INDEPENDENT_REVIEW_REGRESSION")
        cur.execute("SELECT privacy_reason FROM rag.document_info WHERE document_id='STAGE_APPEND_SHORT'")
        need(cur.fetchone()[0]=="supplemental_detector_review","STAGE_INDEPENDENT_REVIEW_REASON")
        cur.execute("SELECT count(*) FROM vault.v7_f2_score WHERE doc_id=ANY(%s)",(sorted(ids),))
        append_f2=cur.fetchone()[0]
        cur.execute("SELECT doc_id,count(*) FROM rag.chunks WHERE doc_id=ANY(%s) GROUP BY doc_id",(sorted(ids),))
        append_chunks=dict(cur.fetchall())
        for table in ("rag.chunks","rag.v7_embedding","vault.person_mention","vault.v7_f2_score"):
            cur.execute("SELECT count(*) FROM "+table+" t JOIN rag.document_info d ON d.document_id=t.doc_id WHERE d.privacy_status<>'READY'")
            need(cur.fetchone()[0]==0,"STAGE_APPEND_NONREADY_INDEX")
        stored=read_sources(cur,DOCS,key)
        need("STAGE_APPEND_BLOCK" not in stored,"STAGE_BLOCK_RAW_STORED")
        need(all(d in stored for d,s in statuses.items() if s=="REVIEW_REQUIRED"),"STAGE_REVIEW_SOURCE_MISSING")
    # Duplicate submission must not run the models or change the committed DB.
    retry=ingest_rows(a,env,key,submitted)
    need(retry["skipped"]==len(submitted) and retry["failed"]==0
         and not retry["db_writes"],"STAGE_APPEND_RETRY_DRIFT")
    print("TEAM_STAGE_APPEND_COVERAGE",json.dumps(dict(f2_rows=append_f2,chunks=append_chunks,
          f2_append_exercised=append_f2>0,multi_chunk_ready_exercised=any(v>1 for v in append_chunks.values()),
          duplicate_retry_pass=True),ensure_ascii=False),flush=True)
    print("TEAM_STAGE_APPEND_PASS",json.dumps(dict(statuses=statuses,old_storage_unchanged=True,
          old_f2_unchanged=True,old_f2_inference=0,old_embedding_inference=0),ensure_ascii=False),flush=True)


def main():
    if len(sys.argv)!=2 or sys.argv[1] not in ("auth","append","_auth","_append"):
        raise SystemExit("Usage: python tools/v7_team_stage_next.py {auth|append}")
    mode=sys.argv[1]
    if mode.startswith("_"):
        sys.path.insert(0,str(ROOT))
        env,key=init_guard()
        if mode=="_auth":auth_checks(env)
        else:append_checks(env,key)
        return
    env=runtime_env();cfg=prepare(env);wait_db(cfg)
    env["SERVER_ADMIN_STATE_DIR"]=str(AUTH_DIR)
    run([sys.executable,"-u","tools/v7_team_stage_next.py","_"+mode],env)


if __name__=="__main__":
    try:main()
    except subprocess.CalledProcessError as exc:
        print("TEAM_STAGE_CHILD_FAILED", "exit="+str(exc.returncode),flush=True)
        raise SystemExit(exc.returncode or 1) from None
    except (RuntimeError,AssertionError) as exc:
        print("TEAM_STAGE_NEXT_FAILED",str(exc),flush=True)
        raise SystemExit(1) from None
