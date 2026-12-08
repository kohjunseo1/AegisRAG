"""Durable, idempotent manual review jobs for isolated team integration staging.

A separate worker owns the expensive approval call. No raw text, cookie,
password or model output is stored in this table or returned by job status.
The existing production startup guard remains in force. New-document jobs
require a separately verified protected source store; this module does not
silently move raw documents into job payloads.
"""
import argparse
import os
import re
import time
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from . import config
from .v7_ranking import require,emit
from .v7_er_final_policy import scoped
from .v7_rebuild_store import connect,guard
from .v7_rebuild_review_ui import Approval,auth_row,permitted

router=APIRouter()
WORKER_LOCK=709168417200101
JOB_COLS=("job_id,actor_id,actor_login,actor_version,data_version,doc_id,source_hash,"
          "request_hmac,choices,state,attempt,error_code,relation_status,created_at,updated_at")
ACTIVE=("QUEUED","RUNNING")


def enabled():
    return os.getenv("AEGIS_V7_REVIEW_JOBS")=="1"


class Submit(BaseModel):
    request_id:str
    document:Approval


def normalized(body):
    from .v7_document_review import LABEL_COL
    require(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}",body.doc_id)) and
            bool(re.fullmatch(r"[0-9a-f]{64}",body.source_hash)) and body.confirmed,
            "V7_JOB_DOCUMENT")
    require(isinstance(body.choices,dict) and 0<len(body.choices)<=2000,"V7_JOB_CHOICES")
    choices={}
    for k,v in body.choices.items():
        require(isinstance(k,str) and bool(re.fullmatch(r"[1-9][0-9]{0,5}",k))
                and isinstance(v,dict) and set(v)=={"start","end","label"},"V7_JOB_CHOICE")
        require(type(v["start"]) is int and type(v["end"]) is int
                and 0<=v["start"]<v["end"]<=20000
                and isinstance(v["label"],str) and v["label"] in {*LABEL_COL,"NOT_PII","MASK"},
                "V7_JOB_SPAN")
        choices[k]=dict(start=v["start"],end=v["end"],label=v["label"])
    return dict(doc_id=body.doc_id,source_hash=body.source_hash,confirmed=True,choices=choices)


def safe_job(row):
    return dict(job_id=row["job_id"],doc_id=row["doc_id"],state=row["state"],
                attempt=row["attempt"],error=row["error_code"],
                relation_status=row["relation_status"],created_at=row["created_at"].isoformat(),
                updated_at=row["updated_at"].isoformat())


def actor_request(request):
    from . import v7_rebuild_review_backend as rb,business_admin as ba
    if not enabled():raise HTTPException(404,"V7_JOB_DISABLED")
    ctx=rb.context()
    if ctx["read_only"]:raise HTTPException(409,"V7_JOB_READ_ONLY")
    who=rb.actor(request,ctx)
    with ba.connection() as c:
        user,_=ba.current(request,c,manager=True)
        require(user["user_id"]==who[1] and user["login_id"]==who[0],"V7_JOB_ACTOR_DRIFT")
        version=str(user["updated_at"])
    return ctx,who,version


@router.post("/api/v7-review-jobs",status_code=202)
def submit(body:Submit,request:Request):
    ctx,who,version=actor_request(request)
    try:
        require(bool(re.fullmatch(r"[0-9a-f]{32}",body.request_id)),"V7_JOB_ID")
        doc=normalized(body.document)
    except RuntimeError as e:raise HTTPException(400,str(e)) from None
    digest=scoped(ctx["key"],"v7_review_job_v1",[who[1],version,config.DATA_VERSION,doc])
    with connect(ctx["env"]) as c,c.cursor() as cur:
        guard(cur)
        cur.row_factory=dict_row
        cur.execute("SELECT "+JOB_COLS+" FROM vault.v7_review_job WHERE job_id=%s",(body.request_id,))
        existing=cur.fetchone()
        if existing:
            if existing["actor_id"]!=who[1] or existing["request_hmac"]!=digest:
                raise HTTPException(409,"V7_JOB_ID_CONFLICT")
            return JSONResponse(safe_job(existing),status_code=202,headers={"Cache-Control":"no-store"})
        cur.execute("SELECT privacy_status,source_hash FROM rag.document_info WHERE document_id=%s",(doc["doc_id"],))
        state=cur.fetchone()
        if not state or state["privacy_status"]!="REVIEW_REQUIRED" or state["source_hash"]!=doc["source_hash"]:
            raise HTTPException(409,"APPEND_NOT_PENDING")
        cur.execute("""INSERT INTO vault.v7_review_job
            (job_id,actor_id,actor_login,actor_version,data_version,doc_id,source_hash,request_hmac,choices,state)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED')
            ON CONFLICT DO NOTHING RETURNING """+JOB_COLS,
            (body.request_id,who[1],who[0],version,config.DATA_VERSION,doc["doc_id"],
             doc["source_hash"],digest,Jsonb(doc["choices"])))
        row=cur.fetchone()
        if row is None:
            cur.execute("SELECT "+JOB_COLS+" FROM vault.v7_review_job WHERE job_id=%s OR (doc_id=%s AND state IN ('QUEUED','RUNNING')) ORDER BY created_at LIMIT 1",
                        (body.request_id,doc["doc_id"]))
            row=cur.fetchone()
            if not row or row["actor_id"]!=who[1] or row["request_hmac"]!=digest:
                raise HTTPException(409,"V7_JOB_ALREADY_ACTIVE")
    return JSONResponse(safe_job(row),status_code=202,headers={"Cache-Control":"no-store"})


@router.get("/api/v7-review-jobs")
def jobs(request:Request):
    ctx,who,_=actor_request(request)
    with connect(ctx["env"]) as c,c.cursor() as cur:
        guard(cur);cur.row_factory=dict_row
        cur.execute("SELECT "+JOB_COLS+" FROM vault.v7_review_job WHERE actor_id=%s AND data_version=%s ORDER BY (state IN ('QUEUED','RUNNING')) DESC,created_at DESC LIMIT 200",(who[1],config.DATA_VERSION))
        rows=cur.fetchall()
    return JSONResponse({"jobs":[safe_job(r) for r in rows]},headers={"Cache-Control":"no-store"})


def principal(cur,row):
    require(row["data_version"]==config.DATA_VERSION,"V7_JOB_VERSION")
    who=auth_row(cur,row["actor_login"])
    require(permitted(who) and who[0]==row["actor_id"],"V7_JOB_PERMISSION")
    cur.execute("SELECT updated_at FROM auth.user_info WHERE user_id=%s",(row["actor_id"],))
    record=cur.fetchone()
    require(record is not None and str(record[0])==row["actor_version"],"V7_JOB_ACTOR_CHANGED")
    return row["actor_login"],who[0],who[1]


def verify_job(key,row):
    doc=dict(doc_id=row["doc_id"],source_hash=row["source_hash"],confirmed=True,choices=row["choices"])
    doc=normalized(Approval(**doc))
    require(row["request_hmac"]==scoped(key,"v7_review_job_v1",
            [row["actor_id"],row["actor_version"],row["data_version"],doc]),"V7_JOB_INPUT_DRIFT")
    return Approval(**doc)


def committed(cur,row):
    """Recover a commit even if the worker exited before acknowledging it."""
    cur.execute("SELECT privacy_status,source_hash,privacy_reason FROM rag.document_info WHERE document_id=%s",
                (row["doc_id"],))
    found=cur.fetchone()
    require(found and found[1]==row["source_hash"],"V7_JOB_SOURCE_DRIFT")
    if found[0]=="REVIEW_REQUIRED":return None
    require(found[0]=="READY" and isinstance(found[2],str) and
            bool(re.fullmatch(r"manual_review_validated:[0-9]+",found[2])),"V7_JOB_DOCUMENT_STATE")
    cur.execute("SELECT actor_user_id,after_value FROM auth.permission_change_log WHERE log_id=%s AND action='V7_DOCUMENT_REVIEW_APPROVE'",
                (int(found[2].split(":")[-1]),))
    audit=cur.fetchone()
    require(audit and audit[0]==row["actor_id"] and audit[1]["doc_id"]==row["doc_id"]
            and audit[1]["source_hash"]==row["source_hash"] and audit[1]["choices"]==row["choices"]
            and audit[1]["confirmed"] is True and audit[1]["rollback_rehearsal_only"] is False,
            "V7_JOB_OTHER_APPROVAL")
    cur.execute("SELECT count(*), count(*) FILTER (WHERE jsonb_typeof(probabilities)='object') FROM vault.v7_f2_score WHERE doc_id=%s",
                (row["doc_id"],))
    total,held=cur.fetchone()
    return ("UNRESOLVED_LONG_DOCUMENT" if held==total else "PARTIAL_LONG_RELATIONS") if held else "EVALUATED"


def claim(ctx):
    with connect(ctx["env"]) as c,c.cursor() as cur:
        guard(cur);cur.row_factory=dict_row
        cur.execute("SELECT "+JOB_COLS+" FROM vault.v7_review_job WHERE state IN ('QUEUED','RUNNING') AND data_version=%s ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED",(config.DATA_VERSION,))
        row=cur.fetchone()
        if row is None:return None
        cur.execute("""UPDATE vault.v7_review_job SET state='RUNNING',attempt=attempt+1,updated_at=now()
            WHERE job_id=%s RETURNING """+JOB_COLS,(row["job_id"],))
        return cur.fetchone()


def finish(ctx,row,state,*,error=None,relation=None):
    require(state in ("SUCCEEDED","FAILED"),"V7_JOB_FINISH_STATE")
    with connect(ctx["env"]) as c,c.cursor() as cur:
        guard(cur)
        cur.execute("""UPDATE vault.v7_review_job SET state=%s,error_code=%s,relation_status=%s,
            finished_at=now(),updated_at=now() WHERE job_id=%s AND state='RUNNING' AND attempt=%s""",
            (state,error,relation,row["job_id"],row["attempt"]))
        require(cur.rowcount==1,"V7_JOB_LEASE_LOST")
    emit("V7_REVIEW_JOB_TERMINAL",job_id=row["job_id"],doc_id=row["doc_id"],
         state=state,error=error,relation_status=relation,attempt=row["attempt"])


def run_one(ctx,lock_conn):
    from . import v7_rebuild_review_backend as rb
    row=claim(ctx)
    if row is None:return False
    try:
        body=verify_job(ctx["key"],row)
        # Confirm commit provenance first on restart. No new access or write
        # occurs if permission was subsequently revoked after a valid commit.
        with connect(ctx["env"]) as c,c.cursor() as cur:
            guard(cur);relation=committed(cur,row)
            if relation is None:who=principal(cur,row)
        if relation is not None:
            finish(ctx,row,"SUCCEEDED",relation=relation);return True
        require(row["attempt"]<=2,"V7_JOB_RESTART_LIMIT")
        def revalidate():
            # A disconnected lock session may never authorize a later commit.
            lock_conn.execute("SELECT 1").fetchone()
            with connect(ctx["env"]) as c,c.cursor() as cur:
                guard(cur);require(principal(cur,row)==who,"V7_JOB_ACTOR_CHANGED")
        revalidate();rb.refresh_sources(ctx)
        result=ctx["approve"](body,who,revalidate=revalidate)
        require(result.get("indexed"),"V7_JOB_NOT_INDEXED")
        with connect(ctx["env"]) as c,c.cursor() as cur:
            guard(cur);relation=committed(cur,row)
            require(relation is not None,"V7_JOB_COMMIT_NOT_FOUND")
        finish(ctx,row,"SUCCEEDED",relation=relation)
    except Exception as e:
        # Reconcile from authoritative DB, including a lost HTTP/DB response.
        # Do not turn a successful write into a reported failure.
        lock_conn.execute("SELECT 1").fetchone()
        try:
            with connect(ctx["env"]) as c,c.cursor() as cur:
                guard(cur);relation=committed(cur,row)
        except RuntimeError:relation=None
        if relation is not None:
            finish(ctx,row,"SUCCEEDED",relation=relation)
        else:
            code=e.detail if isinstance(e,HTTPException) else str(e) if type(e) is RuntimeError else ""
            code=code if isinstance(code,str) and re.fullmatch(r"[A-Z0-9_]{1,100}",code) else "V7_JOB_FAILED"
            finish(ctx,row,"FAILED",error=code)
    return True


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--once",action="store_true")
    a=p.parse_args()
    require(enabled(),"V7_JOB_DISABLED")
    from . import v7_rebuild_review_backend as rb
    rb.preload(worker=True)
    ctx=rb.context()
    require(not ctx["read_only"],"V7_JOB_READ_ONLY")
    # A session advisory lock serializes writers across both staging nodes.
    # On process death PostgreSQL releases the lock; RUNNING is recoverable.
    with connect(ctx["env"]) as c:
        c.autocommit=True
        with c.cursor() as cur:guard(cur)
        require(c.execute("SELECT pg_try_advisory_lock(%s)",(WORKER_LOCK,)).fetchone()[0],"V7_JOB_WORKER_ALREADY_ACTIVE")
        emit("V7_REVIEW_WORKER_READY",separate_process=True)
        while True:
            found=run_one(ctx,c)
            if a.once:return
            if not found:time.sleep(2)


if __name__=="__main__":main()
