"""Existing team document-management API, backed only by the V7 engine.

Synthetic local integration candidate. No legacy ingestion or restoration
fallback. Production enablement requires the deployment gates in
INTEGRATION_GUIDE.md (shared authorized source storage and runtime policy).
"""
import os
from collections import Counter
from uuid import uuid4
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from . import business_admin as ba
from .v7_ranking import require

router=APIRouter()


class NewDocument(BaseModel):
    document_type: str=Field(min_length=1,max_length=50)
    text: str=Field(min_length=1,max_length=20000)
    team_id: str=Field(min_length=1,max_length=100)
    owner_employee_id: str=Field(min_length=1,max_length=100)
    reason: str=Field(min_length=3,max_length=200)


def check_owner(conn,team,owner):
    employee=conn.execute("""SELECT e.team_id,e.verification_status,t.is_active
        FROM auth.employee_info e LEFT JOIN auth.team_info t USING(team_id)
        WHERE employee_id=%s""",(owner,)).fetchone()
    if not employee or employee["verification_status"]!="CONFIRMED" or not employee["is_active"] or employee["team_id"]!=team:
        raise HTTPException(400,"확정된 담당 직원과 해당 직원의 사용 중인 팀을 선택하세요.")


def ready_runtime(request):
    from . import v7_final_ui_preview as final
    if os.getenv("AEGIS_V7_FINAL_UI")!="1" or final.RUNTIME is None:
        raise HTTPException(503,"V7 검색 엔진이 준비되지 않았습니다.")
    with ba.connection() as conn:ba.current(request,conn,manager=True)
    root=final.refresh_runtime()
    state=final.access(request,root,details=True)
    root["verify_current"]()
    return root,state


def doc_view(root,doc,levels,*,admin_full=False):
    """Exact source-token mapping, never an inferred identity merge."""
    from .v7_ingestion_stage import TOKEN
    from .v7_restore import KINDS
    from .restore import PARTIAL_ONLY,partial
    mapping=root["mapping"];restored={};tokens=set();counts=Counter();labels={}
    def render(m):
        token=m.group()
        require(token in mapping,"ADMIN_DOC_TOKEN_SCOPE")
        label,value=mapping[token];kind=KINDS[label]
        prefix="P" if kind=="person" else "V"
        counts[prefix]+=1
        alias=f"[D1_{prefix}{counts[prefix]}]"
        labels[alias]=kind
        level=levels.get(kind,"NONE")
        if kind in PARTIAL_ONLY and level=="FULL" and not admin_full:level="PARTIAL"
        if level in ("FULL","PARTIAL") and isinstance(value,str) and value.strip():
            shown=value if level=="FULL" else partial(kind,value,value)
            if shown:
                restored[alias]=dict(kind=kind,level=level,value=shown);tokens.add(token)
        return alias
    text=TOKEN.sub(render,root["corpus"].text[doc])
    return text,restored,tokens,labels


@router.get("/api/admin/documents/{doc_id}/content")
def document_content(doc_id:str,request:Request):
    from . import v7_final_ui_preview as final
    from .restore import PARTIAL_ONLY
    from psycopg.types.json import Jsonb
    with final.LOCK:
        root,state=ready_runtime(request)
        if doc_id not in state["allowed"]:
            raise HTTPException(403,"현재 검색 권한으로 볼 수 있는 적재 완료 문서가 아닙니다.")
        with ba.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(ba.LOCK_ID,))
            actor,_=ba.current(request,conn,manager=True)
            now=final.access(request,root,state["user_id"],details=True)
            if now!=state:raise HTTPException(409,"접근 권한이 변경되었습니다.")
            root["verify_current"]()
            levels=now["levels"] if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")=="1" else {}
            text,restored,tokens,labels=doc_view(root,doc_id,levels,admin_full=now['admin'])
            if restored:
                conn.execute("""INSERT INTO auth.restore_log
                    (user_id,team_id,position_code,doc_ids,tokens,levels)
                    VALUES (%s,%s,%s,%s,%s,%s)""",(actor["user_id"],actor["team_id"],actor["position_code"],
                    [doc_id],sorted(tokens),Jsonb({v["kind"]:v["level"] for v in restored.values()})))
        return dict(document_id=doc_id,masked_text=text,restored=restored,alias_labels=labels,
            restore_note="권한에 따른 복원" if restored else "가명처리된 문서",
            privacy_status="READY")


@router.post("/api/admin/documents/new")
def add_document(body:NewDocument,request:Request):
    from . import v7_final_ui_preview as final,v7_rebuild_review_backend as rb
    from .v7_rebuild_auto_ingest import ingest_rows
    from .v7_review_jobs import enabled as review_jobs_enabled
    from .db import rag_conn
    if review_jobs_enabled():
        raise HTTPException(409,"신규 문서의 비동기 원본 저장 연결을 먼저 검증해야 합니다.")
    if os.getenv("AEGIS_V7_HOLDOUT2_MANUAL_REVIEW")!="1" or not rb.enabled():
        raise HTTPException(409,"V7 신규 적재가 활성화되지 않았습니다.")
    text=body.text.replace("\r\n","\n").replace("\r","\n").strip()
    kind=body.document_type.strip()
    if not text or not kind or len(body.reason.strip())<3:
        raise HTTPException(400,"문서 유형, 본문과 등록 사유를 확인하세요.")
    with final.LOCK:
        root,st=ready_runtime(request);ctx=rb.context()
        if ctx["read_only"]:raise HTTPException(409,"읽기 전용 검증 환경입니다.")
        who=rb.actor(request,ctx)
        def revalidate():
            if rb.actor(request,ctx)!=who:raise HTTPException(409,"관리자 권한이 변경되었습니다.")
            with ba.connection() as conn:
                ba.current(request,conn,manager=True)
                check_owner(conn,body.team_id,body.owner_employee_id)
        revalidate()
        doc="N"+uuid4().hex
        # Gate-based auto writer; review/blocked are never indexed. The UI
        # cannot supply a document ID, source file path, target DB or actor.
        try:
            result=ingest_rows(ctx["a"],ctx["env"],ctx["key"],
                [dict(id=doc,doc_type=kind,text=text)],shared_detector=root["detector"],
                shared_dense=root["dense"],revalidate=revalidate)
        except HTTPException:raise
        except Exception:
            # Commit state may be uncertain. Inspect authoritative metadata,
            # rather than falsely claiming that a write was rolled back.
            result={}
        with ba.connection() as conn:
            actor,_=ba.current(request,conn,manager=True)
            row=conn.execute("SELECT privacy_status,metadata_status FROM rag.document_info WHERE document_id=%s",(doc,)).fetchone()
        if not row:raise HTTPException(409,"V7 문서 처리에 실패했습니다. 적재된 문서는 없습니다.")
        status=row["privacy_status"]
        confirmed=False
        try:
            with ba.connection() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(%s)",(ba.LOCK_ID,))
                actor,_=ba.current(request,conn,manager=True)
                check_owner(conn,body.team_id,body.owner_employee_id)
                metadata="CONFIRMED" if status in ("READY","REVIEW_REQUIRED") else "PENDING"
                updated=conn.execute("""UPDATE rag.document_info SET team_id=%s,owner_employee_id=%s,metadata_status=%s
                    WHERE document_id=%s AND privacy_status=%s AND metadata_status='PENDING'
                    RETURNING document_id""",
                    (body.team_id,body.owner_employee_id,metadata,doc,status)).fetchone()
                require(updated is not None,"ADMIN_DOC_METADATA_CONFLICT")
                ba.log(conn,actor["user_id"],"DOCUMENT_ADDED",body.reason.strip(),None,
                    dict(entity="documents",key=doc,values=dict(document_type=kind,team_id=body.team_id,
                         owner_employee_id=body.owner_employee_id,metadata_status=metadata,privacy_status=status)))
            confirmed=metadata=="CONFIRMED"
        except Exception:
            # Privacy status and committed index are not rewritten to hide
            # metadata assignment failure. The existing admin form can fix it.
            confirmed=False
        chunks=0;preview="";entities={};preview_truncated=False;runtime_ready=False
        if status=="READY":
            try:
                fresh=final.refresh_runtime()
                fresh["verify_current"]()
                now=final.access(request,fresh,st["user_id"],details=True)
                require(doc in now["allowed"],"ADMIN_DOC_REFRESH_SCOPE")
                masked,_,_,_=doc_view(fresh,doc,{})
                with rag_conn() as c,c.cursor() as cur:
                    cur.execute("SELECT count(*) FROM rag.chunks WHERE doc_id=%s",(doc,))
                    chunks=cur.fetchone()[0]
                entities=dict(Counter(e["label"] for d,_,es in fresh["detected"] if d==doc for e in es))
                preview=masked[:3000];preview_truncated=len(masked)>3000
                runtime_ready=True
            except Exception:
                preview="";entities={}
        return dict(document_id=doc,document_type=kind,privacy_status=status,confirmed=confirmed,runtime_ready=runtime_ready,
            chunks=chunks,characters=len(text),entities=entities,masked_preview=preview,
            preview_truncated=preview_truncated,review=int(status=="REVIEW_REQUIRED"))
