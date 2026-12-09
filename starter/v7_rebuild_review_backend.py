"""Existing team admin review API adapter for isolated 5546 validation.

Uses the existing signed login session, CSRF and administrator UI on 5545.
Only document review reads/writes target 5546. No new frontend or login UI.
"""
import hashlib
import os
import time
from collections import OrderedDict
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from fastapi import HTTPException
from psycopg.rows import dict_row
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard,DB,PORT
from .v7_rebuild_review_ui import state,auth_row,permitted,build_approval_backend
from .v7_gb_store import DEFAULT_ARTIFACT
from .v7_raw_ingestion import read_source,load_detector
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_ranking import require,emit

_CONTEXT=None
_LOCK=RLock()


def enabled():
    return os.getenv("AEGIS_V7_REBUILD_REVIEW")=="1"


def preload(*,worker=False):
    global _CONTEXT,_LOCK
    from . import config
    manual_h2=os.getenv("AEGIS_V7_HOLDOUT2_MANUAL_REVIEW")=="1"
    if manual_h2:
        require(config.V7_HOLDOUT2_FINAL and config.V7_REBUILD_E2E
            and os.getenv("AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO")=="1"
            and os.getenv("AEGIS_V7_AUTO_REVIEW")!="1","H2_MANUAL_REVIEW_FLAGS")
    manual_stage=os.getenv("AEGIS_V7_TEAM_STAGE_MANUAL_REVIEW")=="1"
    if manual_stage:
        require(config.V7_TEAM_STAGING and config.V7_REBUILD_E2E
            and not config.V7_HOLDOUT2 and not manual_h2
            and os.getenv("AEGIS_V7_REVIEW_JOBS")=="1"
            and os.getenv("AEGIS_V7_AUTO_REVIEW")!="1"
            and os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")!="1"
            and os.getenv("AEGIS_V7_FINAL_SEND_SYNTHETIC")!="1",
            "TEAM_STAGE_MANUAL_REVIEW_FLAGS")
        target_guard()
    read_only=config.V7_HOLDOUT2 and not manual_h2
    require(enabled() and os.getenv("AEGIS_V7_SYNTHETIC_UI")=="1"
            and os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1"
            and (read_only or manual_h2 or manual_stage or os.getenv("AEGIS_V7_AUTO_REVIEW")=="1"),"REBUILD_REVIEW_FLAGS")
    native=config.V7_REBUILD_E2E
    require(native or (os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")!="1"
            and os.getenv("AEGIS_V7_FINAL_SEND_SYNTHETIC")!="1"),"REBUILD_REVIEW_EXTERNAL_GUARD")
    a=SimpleNamespace(documents=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl",
        source=RELATION_SOURCE,data=relation_payload(),
        checkpoint=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123",
        cache=J.AUDIT/"epr17/epr18c3_cpu_scores",
        root=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47",
        gb_artifact=DEFAULT_ARTIFACT,model_dir=None,threads=int(os.getenv("AEGIS_V7_THREADS","4")),
        batch=8,allow_download=False)
    if config.V7_HOLDOUT2:
        a.documents=J.HOME/"aegis_private_audit"/"holdout2"/("improved_v1" if config.V7_HOLDOUT2_FINAL else "baseline_v2")/"holdout2_public.jsonl"
    from .v7_team_paths import configure_paths
    configure_paths(a,relation=True)
    require(1<=a.threads<=8,"APPEND_ARGS")
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if read_only:guard(cur)
        else:
            base,_,_,_,ready,payload,_,docs=state(cur,a,key)
            if manual_h2:
                # Existing sealed F2 scores and registry provenance are mandatory.
                import tempfile
                from .v7_rebuild_append_preflight import identity
                with tempfile.TemporaryDirectory(prefix="v7-h2-review-preflight-") as td:
                    J.install_imports(a.source,Path(td))
                    import benchmark_a187_scope as S
                    require(payload["meta"]==identity(a,S,base,payload["meta"]["state_fingerprint"]),"H2_MANUAL_REVIEW_F2_META_DRIFT")
                emit("V7_H2_MANUAL_REVIEW_PREFLIGHT",ready=len(ready),pending=sum(r[1]=="REVIEW_REQUIRED" for r in docs),db_writes=False)
        require(permitted(auth_row(cur,"businessadmin")),"REBUILD_ADMIN_REQUIRED_RUN_IMPORT_ADMINS")
    t=time.perf_counter()
    if native and not worker:
        from . import v7_final_ui_preview as final
        require(final.RUNTIME is not None,"REBUILD_FINAL_RUNTIME_REQUIRED")
        det=final.RUNTIME["detector"];_LOCK=final.LOCK
    else:
        from .v7_email_boundary import EmailBoundaryDetector
        det=EmailBoundaryDetector(load_detector(a))
    from .v7_rebuild_sources import read_sources
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        raw=read_sources(cur,a.documents,key)
    cache=OrderedDict()
    def detect(doc):
        from .v7_document_review import detector_protection
        text=raw[doc]["text"];rev=hashlib.sha256(text.encode()).hexdigest()
        k=(doc,rev)
        t0=time.perf_counter();hit=k in cache
        if not hit:
            typed,masks,events=detector_protection(text,det)
            with connect(env) as c,c.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY");guard(cur)
                cur.execute("SELECT privacy_reason FROM rag.document_info WHERE document_id=%s AND privacy_status='REVIEW_REQUIRED' AND source_hash=%s",(doc,rev))
                reasons=cur.fetchall()
            require(len(reasons)==1,"APPEND_NOT_PENDING")
            if reasons[0][0]=="supplemental_residual_review":
                from .v7_document_review import prepare_document,review_items
                extra=[]
                try:prepare_document(doc,raw[doc],typed,[],det,key,original_protection=masks,residual_review=extra)
                except RuntimeError as exc:
                    require(str(exc)=="REVIEW_RESIDUAL_RESCAN_PROTECTION_SPANS" and bool(extra),"RESIDUAL_REVIEW_NOT_REPRODUCIBLE")
                else:raise RuntimeError("RESIDUAL_REVIEW_NOT_REPRODUCIBLE")
                masks=masks+extra;events=events+extra
                require(bool(review_items(text,typed,masks,events)),"RESIDUAL_REVIEW_EMPTY")
                emit("V7_REBUILD_RESIDUAL_REVIEW_REPRODUCED",doc_id=doc,raw_spans=len(extra))
            cache[k]=(typed,masks,events)
        cache.move_to_end(k)
        while len(cache)>128:cache.popitem(last=False)
        emit("V7_REBUILD_REVIEW_DETECTION",doc_id=doc,cache_hit=hit,seconds=round(time.perf_counter()-t0,4))
        return cache[k]
    if read_only:approve=batch=None
    else:
        approve,batch=build_approval_backend(a,env,key,shared_detector=det,detect_document=detect,with_batch=True,shared_raw=raw,
            shared_dense=final.RUNTIME["dense"] if native and not worker else None)
    _CONTEXT=dict(a=a,env=env,key=key,raw=raw,detect=detect,approve=approve,batch=batch,cache=cache,read_only=read_only)
    emit("V7_REBUILD_REVIEW_PRELOAD",ner_seconds=round(time.perf_counter()-t,3),cache_capacity=128)
    emit("V7_REBUILD_EXISTING_REVIEW_READY",db=DB,port=PORT,existing_ui=True,existing_login=True,
         review_only=True,read_only=read_only,manual_h2=manual_h2,manual_stage=manual_stage,db_writes=False)


def context():
    require(_CONTEXT is not None,"REBUILD_REVIEW_NOT_READY")
    return _CONTEXT


def refresh_sources(ctx):
    from .v7_rebuild_sources import read_sources
    with connect(ctx["env"]) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY");guard(cur)
        fresh=read_sources(cur,ctx["a"].documents,ctx["key"])
    ctx["raw"].clear();ctx["raw"].update(fresh)


def actor(request,ctx):
    from .business_admin import connection
    from .v7_document_review import authorize
    # Keep the original signed session, CSRF, loopback and synthetic-admin
    # checks. Match to the already imported target reviewer by login and
    # unchanged hash; never take a principal or credentials from the browser.
    with connection() as c:
        user=authorize(request,c)
        if user["login_id"]!="businessadmin":raise HTTPException(403,"격리 검증 관리자 전용입니다.")
        source=c.execute("SELECT password_hash FROM auth.user_info WHERE user_id=%s",
                         (user["user_id"],)).fetchone()
    with connect(ctx["env"]) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY");guard(cur)
        r=auth_row(cur,user["login_id"])
        require(permitted(r) and source is not None and r[1]==source["password_hash"],"APPEND_ADMIN_MAPPING")
    return user["login_id"],r[0],r[1]


def inventory(request):
    from .v7_document_review import review_inventory
    ctx=context()
    with _LOCK:
        actor(request,ctx);refresh_sources(ctx)
        with connect(ctx["env"]) as c:
            c.row_factory=dict_row
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            from .v7_review_jobs import enabled as jobs_enabled
            queued=jobs_enabled()
            return {"items":review_inventory(c),"batch_supported":not ctx["read_only"] and not queued,
                    "read_only":ctx["read_only"],"jobs_enabled":queued and not ctx["read_only"]}


def detail(request,doc):
    from .v7_document_review import detector_protection,review_items
    ctx=context();t0=time.perf_counter()
    with _LOCK:
        who=actor(request,ctx);refresh_sources(ctx)
        with connect(ctx["env"]) as c,c.cursor() as cur:
            guard(cur)
            cur.execute("SELECT source_hash,privacy_status FROM rag.document_info WHERE document_id=%s",(doc,))
            r=cur.fetchone()
        if not r or r[1]!="REVIEW_REQUIRED" or doc not in ctx["raw"]:
            raise HTTPException(409,"APPEND_NOT_PENDING")
        text=ctx["raw"][doc]["text"]
        require(hashlib.sha256(text.encode()).hexdigest()==r[0],"REVIEW_SOURCE_DRIFT")
        try:typed,masks,events=ctx["detect"](doc)
        except RuntimeError as exc:
            import re
            code=str(exc) if re.fullmatch(r"[A-Z0-9_]{1,100}",str(exc)) else "REVIEW_DETECTION_FAILED"
            raise HTTPException(409,code) from None
        items=review_items(text,typed,masks,events)
        # Record the same existing view action on the target, without raw data.
        from psycopg.types.json import Jsonb
        with connect(ctx["env"]) as c,c.cursor() as cur:
            guard(cur)
            cur.execute("SELECT privacy_status,source_hash FROM rag.document_info WHERE document_id=%s FOR UPDATE",(doc,))
            require(cur.fetchall()==[("REVIEW_REQUIRED",r[0])],"APPEND_NOT_PENDING")
            require(permitted(auth_row(cur,who[0])),"APPEND_ADMIN_PERMISSION")
            cur.execute("""INSERT INTO auth.permission_change_log(actor_user_id,target_role_code,action,reason,after_value)
                VALUES (%s,'ADMIN','V7_DOCUMENT_REVIEW_VIEW','격리 합성 문서 검토',%s)""",
                (who[1],Jsonb(dict(doc_id=doc,source_hash=r[0]))))
        emit("V7_REBUILD_REVIEW_DETAIL",doc_id=doc,seconds=round(time.perf_counter()-t0,4),review_items=len(items))
        return dict(doc_id=doc,source_hash=r[0],text=text,items=items)


def approve(request,body):
    from .v7_review_jobs import enabled as jobs_enabled
    if jobs_enabled():raise HTTPException(409,"V7_REVIEW_JOB_REQUIRED")
    ctx=context()
    if ctx["read_only"]:raise HTTPException(409,"Holdout2 검토 목록은 읽기 전용입니다. 증분 승인 검증은 기존 환경에서 수행하세요.")
    with _LOCK:
        who=actor(request,ctx);refresh_sources(ctx)
        def revalidate():
            require(actor(request,ctx)==who,"APPEND_AUTH_CHANGED")
        result=ctx["approve"](body,who,revalidate=revalidate)
        ctx["cache"].pop((body.doc_id,body.source_hash),None)
        return result


def approve_batch(request,documents):
    from .v7_review_jobs import enabled as jobs_enabled
    if jobs_enabled():raise HTTPException(409,"V7_REVIEW_JOB_REQUIRED")
    ctx=context()
    if ctx["read_only"]:raise HTTPException(409,"Holdout2 검토 목록은 읽기 전용입니다. 증분 승인 검증은 기존 환경에서 수행하세요.")
    with _LOCK:
        who=actor(request,ctx);refresh_sources(ctx)
        def revalidate():require(actor(request,ctx)==who,"APPEND_AUTH_CHANGED")
        try:results=ctx["batch"](documents,who,revalidate=revalidate)
        except Exception as e:
            import re
            code=str(e) if type(e) is RuntimeError and re.fullmatch(r"[A-Z0-9_]{1,100}",str(e)) else "REVIEW_TRANSACTION_FAILED"
            raise HTTPException(409,code) from None
        for result in results:
            if result.get("indexed"):
                for k in list(ctx["cache"]):
                    if k[0]==result["doc_id"]:ctx["cache"].pop(k,None)
        return {"results":results}
