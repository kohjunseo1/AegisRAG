"""Loopback-only synthetic 5546 review UI; no production ACL or external calls.

Separate from the legacy 5545 UI. Actual administrator decisions are required.
The verified writer commits one document atomically; restart the 5546 query
smoke process afterwards. Do not run this maintenance UI on a public host.
"""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import RLock
import time
from collections import deque
from fastapi import FastAPI,HTTPException,Request,Depends
from fastapi.security import HTTPBasic,HTTPBasicCredentials
from fastapi.responses import FileResponse
from pydantic import BaseModel
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard,LOCK,DB,PORT,encode_inputs,vector_meta
from .v7_rebuild_runtime import read_base,read_detected
from .v7_rebuild_append_preflight import identity
from .v7_rebuild_append_lab import read_scores,rehearse
from .v7_gb_store import DEFAULT_ARTIFACT,load
from .v7_raw_ingestion import read_source,load_detector
from .v7_review_registry import committed_snapshot,source_index,validate_transition
from .v7_rebuild_writer_rehearsal import fingerprint,old_storage,storage_plan,write_candidate,verify_candidate
from .v7_document_review import detector_protection,review_items,review_choices,prepare_document
from .v7_retrieval_final_v3 import Dense,plain,passage_views
from .v7_ranking import require,emit
from .business_admin import password_hash,password_matches

HOST="127.0.0.1"
WEB_PORT=8770
ORIGIN=f"http://{HOST}:{WEB_PORT}"


def auth_row(cur,login):
    cur.execute("""SELECT u.user_id,u.password_hash,u.status,u.must_change_password,
        u.can_review_persons,r.can_manage_users,u.role_code FROM auth.user_info u
        JOIN auth.role_info r USING(role_code) WHERE u.login_id=%s""",(login,))
    return cur.fetchone()


def permitted(r):
    return bool(r and r[2:]==("ACTIVE",False,True,True,"ADMIN"))


def init_admin(env):
    # Explicit local setup only when this isolated database has no users.
    with connect(env) as c,c.cursor() as cur:
        guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        cur.execute("SELECT count(*) FROM auth.user_info")
        require(cur.fetchone()[0]==0,"REBUILD_ADMIN_ALREADY_EXISTS")
        login=input("5546 관리자 ID: ").strip()
        require(1<=len(login)<=100,"ADMIN_LOGIN")
        pw=getpass.getpass("새 비밀번호 (14자 이상): ")
        require(14<=len(pw)<=256 and pw==getpass.getpass("비밀번호 확인: "),"ADMIN_PASSWORD")
        cur.execute("""INSERT INTO auth.role_info(role_code,role_name,search_scope,can_manage_users)
            VALUES ('ADMIN','격리 리뷰 관리자','NONE',true) ON CONFLICT(role_code) DO NOTHING""")
        cur.execute("SELECT can_manage_users FROM auth.role_info WHERE role_code='ADMIN'")
        require(cur.fetchall()==[(True,)],"ADMIN_ROLE_PERMISSION")
        cur.execute("""INSERT INTO auth.user_info(login_id,password_hash,role_code,status,
            must_change_password,can_review_persons) VALUES (%s,%s,'ADMIN','ACTIVE',false,true)""",
            (login,password_hash(pw)))
    emit("V7_REBUILD_REVIEW_ADMIN_CREATED",db=DB,port=PORT,restore_enabled=False)


def import_admins(env):
    """Reuse the existing businessadmin for the isolated synthetic UI.

    The old synthetic admin-preview path did not require can_review_persons.
    Preserve the existing password hash and active/manager checks, granting
    the review flag only in the isolated target. Never alter the source.
    """
    import psycopg
    try:
        with psycopg.connect(host="127.0.0.1",port=5545,
                dbname="aegisrag_v7_e2e",user="migration_user",
                password=env["MIGRATION_PASSWORD"],connect_timeout=5) as src,src.cursor() as sc:
            sc.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            sc.execute("SELECT current_database(),current_user")
            require(sc.fetchone()==("aegisrag_v7_e2e","migration_user"),"ADMIN_IMPORT_SOURCE_DB")
            sc.execute("SELECT version_num FROM public.alembic_version")
            require(sc.fetchall()==[("0008",)],"ADMIN_IMPORT_SOURCE_SCHEMA")
            sc.execute("SELECT count(*) FROM auth.user_info")
            source_count=sc.fetchone()[0]
            sc.execute("""SELECT u.login_id,u.password_hash,u.status,u.must_change_password,
                u.can_review_persons,r.can_manage_users,u.role_code
                FROM auth.user_info u JOIN auth.role_info r USING(role_code)
                WHERE u.login_id='businessadmin'""")
            accounts=sc.fetchall()
            emit("V7_REBUILD_ADMIN_SOURCE_CHECK",source_port=5545,
                 total_accounts=source_count,businessadmin_found=len(accounts)==1,
                 active=len(accounts)==1 and accounts[0][2]=="ACTIVE",
                 must_change_password=accounts[0][3] if len(accounts)==1 else None,
                 can_review_persons=accounts[0][4] if len(accounts)==1 else None,
                 can_manage_users=accounts[0][5] if len(accounts)==1 else None,
                 role_code=accounts[0][6] if len(accounts)==1 else None,
                 source_db_writes=False)
        require(len(accounts)==1,"ADMIN_IMPORT_BUSINESSADMIN_NOT_FOUND")
        r=accounts[0]
        require(bool(r[1]) and r[2]=="ACTIVE" and r[3] is False
                and r[5] is True and r[6]=="ADMIN","ADMIN_IMPORT_SOURCE_NOT_ACTIVE_MANAGER")
        expected=[(r[0],r[1],"ACTIVE",False,True,True,"ADMIN")]
        with connect(env) as dst,dst.cursor() as cur:
            guard(cur)
            cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            cur.execute("LOCK TABLE auth.user_info IN SHARE ROW EXCLUSIVE MODE")
            cur.execute("""SELECT u.login_id,u.password_hash,u.status,u.must_change_password,
                u.can_review_persons,r.can_manage_users,u.role_code
                FROM auth.user_info u JOIN auth.role_info r USING(role_code)
                ORDER BY u.login_id""")
            existing=cur.fetchall()
            if existing:
                require(existing==expected,"ADMIN_IMPORT_TARGET_NOT_EMPTY_OR_DIFFERENT")
                created=0
            else:
                cur.execute("""INSERT INTO auth.role_info(role_code,role_name,search_scope,can_manage_users)
                    VALUES ('ADMIN','격리 리뷰 관리자','NONE',true)
                    ON CONFLICT(role_code) DO NOTHING""")
                cur.execute("SELECT can_manage_users FROM auth.role_info WHERE role_code='ADMIN'")
                require(cur.fetchall()==[(True,)],"ADMIN_IMPORT_TARGET_ROLE")
                cur.execute("""INSERT INTO auth.user_info(login_id,password_hash,role_code,
                    status,must_change_password,can_review_persons)
                    VALUES (%s,%s,'ADMIN','ACTIVE',false,true)""",(r[0],r[1]))
                created=1
            cur.execute("""SELECT u.login_id,u.password_hash,u.status,u.must_change_password,
                u.can_review_persons,r.can_manage_users,u.role_code
                FROM auth.user_info u JOIN auth.role_info r USING(role_code)
                ORDER BY u.login_id""")
            require(cur.fetchall()==expected,"ADMIN_IMPORT_READBACK")
    except psycopg.Error as e:
        emit("V7_REBUILD_ADMIN_IMPORT_FAILED",error_type=type(e).__name__,sqlstate=e.sqlstate)
        raise RuntimeError("ADMIN_IMPORT_DATABASE_ERROR") from None
    emit("V7_REBUILD_REVIEW_ADMINS_IMPORTED",source_port=5545,target_port=PORT,
         accounts=1,created=created,existing_passwords_preserved=True,
         target_review_permission=True,synthetic_only=True,
         source_db_writes=False,document_state_changed=False)


def state(cur,a,key):
    base,meta,_=read_base(cur,a.documents,key)
    rows,ready=read_detected(cur,a.documents,key)
    snap=committed_snapshot(cur,base,rows,key,ready)
    payload,digest=read_scores(cur,key)
    require(all(r["occurrence"][0] in ready for r in payload["records"]),"APPEND_F2_SCOPE")
    cur.execute("SELECT document_id,privacy_status,source_hash,privacy_reason FROM rag.document_info ORDER BY document_id")
    docs=cur.fetchall()
    return base,snap,meta,rows,ready,payload,digest,docs


class Approval(BaseModel):
    doc_id:str
    source_hash:str
    choices:dict
    confirmed:bool=False


def build_approval_backend(a,env,key,*,shared_detector=None,detect_document=None,with_batch=False,shared_raw=None,shared_dense=None):
    """Shared 5546 writer. No HTTP routes or authentication implementation."""
    from .v7_rebuild_sources import read_sources
    if shared_raw is None:
        with connect(env) as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            raw=read_sources(cur,a.documents,key)
    else:raw=shared_raw
    lock=RLock();models={}
    if shared_dense is not None:models["dense"]=shared_dense
    if shared_detector is not None:models["detector"]=shared_detector
    def detector():
        if "detector" not in models:models["detector"]=load_detector(a)
        return models["detector"]

    def prepare(body):
        doc=body.doc_id
        require(body.confirmed and doc in raw,"APPEND_NOT_PENDING")
        row=raw[doc];text=row["text"];rev=hashlib.sha256(text.encode()).hexdigest()
        require(rev==body.source_hash,"APPEND_SOURCE_DRIFT")
        det=detector()
        orig,masks,events=detect_document(doc) if detect_document is not None else detector_protection(text,det)
        typed,excluded=review_choices(text,orig,masks,events,body.choices)
        _,initial,mapping,_=prepare_document(doc,row,typed,[],det,key,excluded=excluded,original_protection=masks)
        return row,text,rev,typed,excluded,initial,mapping

    def vector_inputs(doc,chunks,mapping):
        mp={t:(l,n) for t,(l,n,_) in mapping.items()}
        masked="\n".join(c[4] for c in sorted(chunks,key=lambda c:c[2]))
        return [(doc,"document",0,plain(masked))]+[(doc,"passage",i,t)
            for i,(t,_) in enumerate(passage_views(masked,mp))]

    def encoder(meta):
        if "dense" not in models:models["dense"]=Dense(a.batch,a.threads)
        dense=models["dense"]
        require(vector_meta(dense)==meta,"APPEND_ENCODER_DRIFT")
        return dense

    def approve(body,actor,revalidate=lambda:None,*,prepared=None,precomputed=None,batch_vectors=None,batch_fit=None):
        if not body.confirmed:raise HTTPException(400,"원문 전체 검토 확인이 필요합니다.")
        doc=body.doc_id
        try:
            with lock:
                t0=time.perf_counter()
                with connect(env) as c,c.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    base,prior,meta,rows,ready,payload,f2hash,docs=state(cur,a,key)
                    before=fingerprint(cur);old=old_storage(cur,ready)
                    current=auth_row(cur,actor[0])
                    require(permitted(current) and current[:2]==(actor[1],actor[2]),"APPEND_ADMIN_PERMISSION")
                read_seconds=time.perf_counter()-t0;t1=time.perf_counter()
                require(doc in raw and any(d==doc and s=="REVIEW_REQUIRED" and h==body.source_hash for d,s,h,_ in docs),"APPEND_NOT_PENDING")
                row,text,rev,typed,excluded,initial,_=prepared if prepared is not None else prepare(body)
                require(rev==body.source_hash,"APPEND_SOURCE_DRIFT")
                with tempfile.TemporaryDirectory(prefix="v7-actual-review-") as td:
                    J.install_imports(a.source,Path(td))
                    import benchmark_a187_scope as S
                    import benchmark_a187_finish as Z
                    fit=load(a,key,S) if batch_fit is None else batch_fit
                    # Initial scope fingerprint is immutable provenance; current
                    # READY coverage and each score input are checked in rehearse.
                    fp=payload["meta"]["state_fingerprint"]
                    require(payload["meta"]==identity(a,S,base,fp),"APPEND_F2_META_DRIFT")
                    snap,new_records=rehearse(a,key,S,Z,fit,prior,rows,ready,payload["records"],
                        [(doc,text,typed)],single=True,precomputed=precomputed)
                relation_seconds=time.perf_counter()-t1;t2=time.perf_counter()
                validate_transition(prior,snap,sorted(rows+[(doc,text,typed)]),key,doc)
                chunks,mapping,mentions,_=storage_plan(doc,row,typed,initial,snap,key)
                inputs=vector_inputs(doc,chunks,mapping)
                dense=encoder(meta)
                if batch_vectors is None:vectors=encode_inputs(dense,inputs,chunks)
                else:
                    require(all(t in batch_vectors for _,_,_,t in inputs)
                            and all(plain(c[4]) in batch_vectors for c in chunks),"APPEND_BATCH_VECTOR_INPUT_DRIFT")
                    vectors=batch_vectors
                plan_seconds=time.perf_counter()-t2;t3=time.perf_counter()
                revalidate()
                with connect(env) as c,c.cursor() as cur:
                    guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
                    require(fingerprint(cur)==before,"APPEND_TRANSACTION_CAS")
                    require(read_scores(cur,key)==(payload,f2hash),"APPEND_F2_CAS")
                    cur.execute("SELECT user_id,password_hash FROM auth.user_info WHERE user_id=%s FOR UPDATE",(actor[1],))
                    require(cur.fetchall()==[(actor[1],actor[2])],"APPEND_AUTH_CHANGED")
                    combined=write_candidate(cur,doc,rev,typed,body.choices,excluded,prior,snap,
                        chunks,mapping,mentions,inputs,vectors,meta,payload,new_records,key,actor_id=actor[1])
                    verify_candidate(cur,a,key,base,snap,ready,doc,dense,meta,old,payload,new_records,combined,persistent=True)
                emit("V7_REBUILD_REVIEW_TIMING",doc_id=doc,db_read_seconds=round(read_seconds,4),
                    prepare_and_relation_seconds=round(relation_seconds,4),storage_plan_seconds=round(plan_seconds,4),
                    commit_and_verify_seconds=round(time.perf_counter()-t3,4),gb_fit_reused=batch_fit is not None)
                from .v7_rebuild_append_preflight import deferred_occurrences
                held=len(deferred_occurrences(new_records))
                relation_status=("UNRESOLVED_LONG_DOCUMENT" if held==len(new_records) else
                                 "PARTIAL_LONG_RELATIONS") if held else "EVALUATED"
                emit("V7_REBUILD_REVIEW_COMMITTED",doc_id=doc,ready=len(ready)+1,
                     new_f2_rows=len(new_records),new_f2_scored_rows=len(new_records)-held,
                     new_f2_deferred_rows=held,relation_status=relation_status,
                     old_f2_inference=0,old_embedding_inference=0,
                     gb_training=False,db=DB,port=PORT)
                return dict(doc_id=doc,privacy_status="READY",approved=True,indexed=True,
                            relation_status=relation_status)
        except HTTPException:raise
        except Exception as e:
            import re
            code=str(e) if type(e) is RuntimeError and re.fullmatch(r"[A-Z0-9_]{1,100}",str(e)) else "REVIEW_TRANSACTION_FAILED"
            emit("V7_REBUILD_REVIEW_FAILED",code=code,error_type=type(e).__name__)
            raise HTTPException(409,code) from None
    def approve_batch(bodies,actor,revalidate=lambda:None):
        import re
        def failure(doc,e):
            raw_code=e.detail if isinstance(e,HTTPException) else str(e)
            code=raw_code if isinstance(raw_code,str) and re.fullmatch(r"[A-Z0-9_]{1,100}",raw_code) else "REVIEW_TRANSACTION_FAILED"
            emit("V7_REBUILD_REVIEW_BATCH_ITEM_FAILED",doc_id=doc,code=code)
            return dict(doc_id=doc,indexed=False,error=code)
        with lock:
            require(1<=len(bodies)<=16 and len({b.doc_id for b in bodies})==len(bodies),"APPEND_BATCH_SCOPE")
            start=time.perf_counter();prepared={};results={}
            with connect(env) as c,c.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                base,prior,meta,rows,ready,payload,_,docs=state(cur,a,key)
                current=auth_row(cur,actor[0])
                require(permitted(current) and current[:2]==(actor[1],actor[2]),"APPEND_ADMIN_PERMISSION")
            for b in bodies:
                try:
                    require(any(d==b.doc_id and s=="REVIEW_REQUIRED" and h==b.source_hash for d,s,h,_ in docs),"APPEND_NOT_PENDING")
                    prepared[b.doc_id]=prepare(b)
                except Exception as e:results[b.doc_id]=failure(b.doc_id,e)
            eligible=[b for b in bodies if b.doc_id in prepared]
            if eligible:
                try:
                    revalidate()
                    extra=[(b.doc_id,prepared[b.doc_id][1],prepared[b.doc_id][3]) for b in eligible]
                    with tempfile.TemporaryDirectory(prefix="v7-review-batch-") as td:
                        J.install_imports(a.source,Path(td))
                        import benchmark_a187_scope as S
                        import benchmark_a187_finish as Z
                        fit=load(a,key,S)
                        require(payload["meta"]==identity(a,S,base,payload["meta"]["state_fingerprint"]),"APPEND_F2_META_DRIFT")
                        records=rehearse(a,key,S,Z,fit,prior,rows,ready,payload["records"],extra,score_only=True)
                    all_inputs=[];all_chunks=[]
                    for b in eligible:
                        initial=prepared[b.doc_id][5];mapping=prepared[b.doc_id][6]
                        all_inputs.extend(vector_inputs(b.doc_id,initial,mapping));all_chunks.extend(initial)
                    vectors=encode_inputs(encoder(meta),all_inputs,all_chunks)
                    emit("V7_REBUILD_REVIEW_BATCH_PREPARED",documents=len(eligible),f2_rows=len(records),
                         unique_embedding_inputs=len(vectors),f2_batches_invoked=1,
                         seconds=round(time.perf_counter()-start,3))
                except Exception as e:
                    for b in eligible:results[b.doc_id]=failure(b.doc_id,e)
                    eligible=[]
                for b in eligible:
                    try:
                        doc_records=[r for r in records if r["occurrence"][0]==b.doc_id]
                        results[b.doc_id]=approve(b,actor,revalidate=revalidate,prepared=prepared[b.doc_id],
                            precomputed=doc_records,batch_vectors=vectors,batch_fit=fit)
                    except Exception as e:results[b.doc_id]=failure(b.doc_id,e)
            emit("V7_REBUILD_REVIEW_BATCH_COMPLETE",documents=len(bodies),
                 committed=sum(bool(r.get("indexed")) for r in results.values()),seconds=round(time.perf_counter()-start,3),
                 commit_mode="sequential_per_document",old_f2_inference=0,old_embedding_inference=0)
            return [results[b.doc_id] for b in bodies]
    return (approve,approve_batch) if with_batch else approve


def make_app(a,env,key):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    lock=RLock();basic=HTTPBasic(auto_error=False);failures=deque()
    raw=read_source(a.documents);models={}
    backend_approve=build_approval_backend(a,env,key)

    @app.middleware("http")
    async def local_only(request,call_next):
        from fastapi.responses import JSONResponse
        if (request.client is None or request.client.host!=HOST or
            request.headers.get("host")!=f"{HOST}:{WEB_PORT}"):
            return JSONResponse({"detail":"LOCAL_ONLY"},status_code=403)
        if request.method not in ("GET","HEAD") and (
            request.headers.get("origin")!=ORIGIN or request.headers.get("x-review-request")!="1"):
            return JSONResponse({"detail":"REVIEW_ORIGIN"},status_code=403)
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Frame-Options"]="DENY"
        response.headers["Referrer-Policy"]="no-referrer"
        return response

    def authenticate(credentials:HTTPBasicCredentials|None=Depends(basic)):
        with lock:
            now=time.monotonic()
            while failures and failures[0]<now-900:failures.popleft()
            if len(failures)>=5:raise HTTPException(429,"인증 시도가 많습니다. 15분 후 다시 시도하세요.")
            if credentials is not None:
                with connect(env) as c,c.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY");guard(cur)
                    r=auth_row(cur,credentials.username)
                if permitted(r) and password_matches(credentials.password,r[1]):
                    failures.clear()
                    return credentials.username,r[0],r[1]
                failures.append(now)
            raise HTTPException(401,"5546 관리자 인증 필요",headers={"WWW-Authenticate":'Basic realm="V7 rebuild review"'})

    def detector():
        if "detector" not in models:models["detector"]=load_detector(a)
        return models["detector"]

    @app.get("/")
    def page(actor=Depends(authenticate)):
        return FileResponse(Path(__file__).resolve().parents[1]/"web/v7_rebuild_review.html")

    @app.get("/api/list")
    def inventory(actor=Depends(authenticate)):
        with connect(env) as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            *_,docs=state(cur,a,key)
        return {"items":[dict(doc_id=d,status=s) for d,s,h,r in docs if
            s=="REVIEW_REQUIRED" or (s=="READY" and (r or "").startswith("manual_review_validated:"))]}

    @app.get("/api/detail/{doc}")
    def detail(doc:str,actor=Depends(authenticate)):
        with lock:
            with connect(env) as c,c.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY");guard(cur)
                cur.execute("SELECT source_hash,privacy_status FROM rag.document_info WHERE document_id=%s",(doc,))
                r=cur.fetchone()
            if not r or r[1]!="REVIEW_REQUIRED" or doc not in raw:raise HTTPException(409,"APPEND_NOT_PENDING")
            text=raw[doc]["text"]
            require(hashlib.sha256(text.encode()).hexdigest()==r[0],"REVIEW_SOURCE_DRIFT")
            typed,masks,events=detector_protection(text,detector())
            return dict(doc_id=doc,source_hash=r[0],text=text,items=review_items(text,typed,masks,events),
                        typed=typed,masks=masks,events=events)

    @app.post("/api/approve")
    def approve(body:Approval,actor=Depends(authenticate)):
        return backend_approve(body,actor)
    return app


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--init-admin",action="store_true")
    g.add_argument("--import-admins",action="store_true")
    g.add_argument("--serve",action="store_true")
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();require(1<=a.threads<=8 and 1<=a.batch<=16,"APPEND_ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        state(cur,a,key)
        cur.execute("SELECT count(*) FROM auth.user_info")
        n=cur.fetchone()[0]
    if a.import_admins:import_admins(env);return
    if a.init_admin:init_admin(env);return
    require(n>0,"REBUILD_ADMIN_REQUIRED_RUN_IMPORT_ADMINS")
    import uvicorn
    emit("V7_REBUILD_REVIEW_UI_READY",url=ORIGIN,db=DB,port=PORT,synthetic_only=True)
    uvicorn.run(make_app(a,env,key),host=HOST,port=WEB_PORT,access_log=False,proxy_headers=False)


if __name__=="__main__":main()
