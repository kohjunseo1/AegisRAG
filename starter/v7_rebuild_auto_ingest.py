"""Explicit local synthetic incremental ingestion through the real privacy gate.

No manual approval is forged. Automatic READY commits use a locked non-login
service actor and distinct audit provenance. REVIEW_REQUIRED is metadata-only.
BLOCKED stores metadata only, never raw text or index rows. Existing base source and rows are immutable.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_acl_runtime import target_guard
from .v7_raw_ingestion import load_detector,detect_source
from .v7_rebuild_sources import fixtures,boundary_fixtures,validate,path_for,read_sources
from .v7_gb_store import DEFAULT_ARTIFACT,load,read_private,write_new
from .v7_rebuild_store import connect,guard,LOCK,canonical,sha,encode_inputs,vector_meta
from .v7_rebuild_review_ui import state
from .v7_rebuild_writer_rehearsal import fingerprint,old_storage,storage_plan,write_candidate,verify_candidate
from .v7_rebuild_append_preflight import identity
from .v7_rebuild_append_lab import read_scores,rehearse
from .v7_review_registry import AUTO_LOGIN,validate_transition
from .v7_document_review import detector_protection,review_items,prepare_document
from .v7_ingestion_stage import POLICY,TOKEN
from .v7_retrieval_final_v3 import Dense,plain,passage_views
from .v7_ranking import require,emit


def source_file(row):
    data=canonical(row);d=sha(data);p=path_for(d)
    if p.exists():require(read_private(p)==data,"SOURCE_EXISTING_FILE_DRIFT")
    else:write_new(p,data)
    return d


def register(cur,row,digest,reason):
    cur.execute("""CREATE TABLE IF NOT EXISTS vault.v7_source_append (
        doc_id text PRIMARY KEY REFERENCES rag.document_info(document_id),
        source_hash text NOT NULL,file_sha256 text NOT NULL)""")
    h=sha(row["text"].encode());doc=row["id"]
    cur.execute("""INSERT INTO rag.document_info(document_id,document_type,metadata_status,
        privacy_status,source_hash,pipeline_version,privacy_reason)
        VALUES (%s,%s,'PENDING','REVIEW_REQUIRED',%s,%s,%s)""",
        (doc,row["doc_type"],h,POLICY,reason))
    cur.execute("INSERT INTO vault.v7_source_append VALUES (%s,%s,%s)",(doc,h,digest))


def service_actor(cur):
    # Not a human or an accessible login. No review rights; the service
    # audit action is distinct from a human approval and always gate-derived.
    cur.execute("SELECT user_id,status,must_change_password,can_review_persons,role_code,password_hash FROM auth.user_info WHERE login_id=%s FOR UPDATE",(AUTO_LOGIN,))
    r=cur.fetchone()
    if r is None:
        cur.execute("""INSERT INTO auth.user_info(login_id,password_hash,role_code,status,
            must_change_password,can_review_persons) VALUES (%s,'DISABLED_SERVICE_ONLY','ADMIN','LOCKED',true,false)
            RETURNING user_id""",(AUTO_LOGIN,))
        return cur.fetchone()[0]
    require(r[1:]==("LOCKED",True,False,"ADMIN","DISABLED_SERVICE_ONLY"),"AUTO_SERVICE_ACTOR")
    return r[0]


def vector_inputs(doc,chunks,mapping):
    mp={t:(l,n) for t,(l,n,_) in mapping.items()}
    masked="\n".join(c[4] for c in sorted(chunks,key=lambda c:c[2]))
    return [(doc,"document",0,plain(masked))]+[(doc,"passage",i,t)
        for i,(t,_) in enumerate(passage_views(masked,mp))]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--fixtures",action="store_true")
    g.add_argument("--boundary-fixtures",action="store_true")
    g.add_argument("--input",type=Path)
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();require(1<=a.threads<=8 and 1<=a.batch<=16,"AUTO_ARGS")
    a.allow_download=False;os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"]);t0=time.perf_counter()
    submitted=boundary_fixtures() if a.boundary_fixtures else fixtures() if a.fixtures else [json.loads(l) for l in a.input.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    return ingest_rows(a,env,key,submitted)


def ingest_rows(a,env,key,submitted,*,shared_detector=None,shared_dense=None,revalidate=lambda:None):
    """One shared engine for CLI and authenticated document-add UI.

    The caller supplies already validated runtime settings, never an HTTP DB
    target or raw source path. Existing READY records are not re-inferred.
    """
    t0=time.perf_counter()
    submitted=[validate(r) for r in submitted]
    require(1<=len(submitted)<=16 and len({r["id"] for r in submitted})==len(submitted),"AUTO_BATCH_SCOPE")
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        base,prior,meta,rows,ready,payload,fd,docs=state(cur,a,key)
        existing=read_sources(cur,a.documents,key)
        cur.execute("SELECT document_id,source_hash,document_type,privacy_status FROM rag.document_info")
        registered={d:(h,k,s) for d,h,k,s in cur.fetchall()}
        cur.execute("SELECT count(*) FROM rag.chunks");old_chunks=cur.fetchone()[0]
    pending=[];skipped=0
    for r in submitted:
        d=r["id"]
        if d in registered:
            h,k,s=registered[d]
            require(h==sha(r["text"].encode()) and k==r["doc_type"],"SOURCE_DUPLICATE_CONFLICT")
            if d in existing:require(existing[d]==dict(text=r["text"],doc_type=r["doc_type"]),"SOURCE_DUPLICATE_CONFLICT")
            else:require(s=="BLOCKED","SOURCE_DUPLICATE_CONFLICT")
            emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="ALREADY_REGISTERED",db_writes=False)
            skipped+=1
        else:pending.append(r)
    if not pending:
        result=dict(committed=0,review_staged=0,blocked=0,failed=0,skipped=skipped,db_writes=False)
        emit("V7_REBUILD_AUTO_COMPLETE",**result)
        return result
    raw={r["id"]:dict(text=r["text"],doc_type=r["doc_type"]) for r in pending}
    from .v7_email_boundary import EmailBoundaryDetector
    detector=shared_detector if shared_detector is not None else EmailBoundaryDetector(load_detector(a))
    emit("V7_EMAIL_BOUNDARY_ACTIVE",scope="new_ingestion",existing_rows_rewritten=False)
    detected,projected,excluded,states=detect_source(raw,detector,key)
    emit("V7_REBUILD_AUTO_GATE",status_counts=states,db_writes=False)
    original={r["id"]:r for r in pending}
    # Review items are registered without indexing; do not invent decisions.
    reviews=[];blocked_rows=[];blocked=0;failed=0;plans={}
    for e in excluded:
        d=e["doc_id"]
        if e["status"]=="BLOCKED":
            blocked+=1
            blocked_rows.append((original[d],e["reason"]))
            emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="BLOCKED",reason=e["reason"],db_writes=False)
            continue
        try:
            text=raw[d]["text"];typed,masks,events=detector_protection(text,detector)
            require(bool(review_items(text,typed,masks,events)),"REVIEW_NO_SUSPECT_SPANS")
            reviews.append((original[d],"supplemental_detector_review"))
        except Exception:
            failed+=1
            emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="REVIEW_NEEDS_DIAGNOSTIC",db_writes=False)
    for d,text,typed in detected:
        residual=[];orig=None
        try:
            # Recheck with the independent review residual scanner; no human
            # clear offsets or mask overrides are allowed on the automatic path.
            orig,masks,events=detector_protection(text,detector)
            items=review_items(text,orig,masks,events)
            if items:
                # READY from the first gate is provisional until the
                # independent review scan agrees. Preserve the protected
                # original for real adjudication, never index or auto-clear.
                reviews.append((original[d],"supplemental_detector_review"))
                emit("V7_REBUILD_AUTO_REVIEW_STAGED_CANDIDATE",doc_id=d,
                     review_items=len(items),reason="independent_review_scan",db_writes=False)
                continue
            _,chunks,mapping,_=prepare_document(d,raw[d],typed,[],detector,key,original_protection=masks,residual_review=residual)
            # Ensure the independently prepared index matches the frozen gate
            # projection, modulo retrieval-only whitespace at chunk boundaries.
            joined="\n".join(c[4] for c in chunks)
            # Whitespace-only differences can occur when a long indivisible
            # word is split; never allow a changed non-whitespace character.
            norm=lambda x:"".join(x.split())
            require(norm(joined)==norm(projected[d].sanitized_text),"AUTO_GATE_RENDER_DRIFT")
            require(all(max(len(c[4]),len(c[6]))<=600 for c in chunks),"AUTO_CHUNK_SIZE")
            plans[d]=(text,typed,chunks,mapping)
            emit("V7_REBUILD_AUTO_PREPARED",doc_id=d,characters=len(text),chunks=len(chunks),
                typed_spans=len(typed),review_items=0,db_writes=False)
        except Exception as exc:
            code=str(exc) if type(exc) is RuntimeError and str(exc).replace("_","").isalnum() else type(exc).__name__
            if code=="REVIEW_RESIDUAL_RESCAN_PROTECTION_SPANS" and residual and orig==typed:
                reviews.append((original[d],"supplemental_residual_review"))
                emit("V7_REBUILD_RESIDUAL_REVIEW_STAGED_CANDIDATE",doc_id=d,raw_spans=len(residual),db_writes=False)
            elif code.startswith("REVIEW_RESIDUAL_RESCAN_"):
                blocked+=1
                blocked_rows.append((original[d],code.lower()))
                emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="BLOCKED",reason=code,db_writes=False)
            else:
                failed+=1
                emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="PREPARATION_FAILED",code=code,db_writes=False)
    if reviews or blocked_rows:
        revalidate()
        files={r["id"]:source_file(r) for r,_ in reviews}
        with connect(env) as c,c.cursor() as cur:
            guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            require(state(cur,a,key)[3:7]==(rows,ready,payload,fd),"AUTO_REVIEW_STAGE_CAS")
            for r,reason in reviews:register(cur,r,files[r["id"]],reason)
            for r,reason in blocked_rows:
                require(isinstance(reason,str) and bool(__import__("re").fullmatch(r"[A-Za-z0-9_]{1,100}",reason)),"BLOCK_REASON")
                cur.execute("""INSERT INTO rag.document_info(document_id,document_type,metadata_status,
                    privacy_status,source_hash,pipeline_version,privacy_reason)
                    VALUES (%s,%s,\'PENDING\',\'BLOCKED\',%s,%s,%s)""",
                    (r["id"],r["doc_type"],sha(r["text"].encode()),POLICY,"supplemental_blocked:"+reason))
            _,after,_,new_rows,new_ready,new_payload,new_fd,_=state(cur,a,key)
            require(after==prior and new_rows==rows and new_ready==ready and (new_payload,new_fd)==(payload,fd),"AUTO_REVIEW_STAGE_DRIFT")
            ids=[r["id"] for r,_ in reviews+blocked_rows]
            for table in ("rag.chunks","vault.person_mention","rag.v7_embedding","vault.v7_f2_score"):
                cur.execute("SELECT count(*) FROM "+table+" WHERE doc_id=ANY(%s)",(ids,))
                require(cur.fetchone()[0]==0,"AUTO_REVIEW_PREMATURE_INDEX")
        emit("V7_REBUILD_AUTO_REVIEW_STAGED",documents=len(reviews),blocked_metadata=len(blocked_rows),nonready_index_rows=0,raw_blocked_storage=False)
    committed=0
    if plans:
        dense=shared_dense if shared_dense is not None else Dense(a.batch,a.threads)
        require(vector_meta(dense)==meta,"APPEND_ENCODER_DRIFT")
        inputs=[];chunks=[]
        for d,(_,_,cs,mp) in plans.items():
            inputs.extend(vector_inputs(d,cs,mp));chunks.extend(cs)
        vectors=encode_inputs(dense,inputs,chunks)
        with tempfile.TemporaryDirectory(prefix="v7-auto-append-") as td:
            J.install_imports(a.source,Path(td))
            import benchmark_a187_scope as S
            import benchmark_a187_finish as Z
            fit=load(a,key,S)
            require(payload["meta"]==identity(a,S,base,payload["meta"]["state_fingerprint"]),"APPEND_F2_META_DRIFT")
            extra=[(d,text,typed) for d,(text,typed,_,_) in plans.items()]
            scores=rehearse(a,key,S,Z,fit,prior,rows,ready,payload["records"],extra,score_only=True)
            emit("V7_REBUILD_AUTO_BATCH_PREPARED",documents=len(plans),new_f2_rows=len(scores),
                 unique_embedding_inputs=len(vectors),old_f2_inference=0,old_embedding_inference=0,gb_training=False)
            for d,(text,typed,initial,_) in plans.items():
                try:
                    with connect(env) as c,c.cursor() as cur:
                        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                        b,pr,m,rs,rd,pl,f,ds=state(cur,a,key)
                        require(b==base and m==meta and d not in {x[0] for x in ds},"AUTO_STATE_DRIFT")
                        before=fingerprint(cur);old=old_storage(cur,rd)
                    new_scores=[r for r in scores if r["occurrence"][0]==d]
                    snap,records=rehearse(a,key,S,Z,fit,pr,rs,rd,pl["records"],
                        [(d,text,typed)],single=True,precomputed=new_scores)
                    validate_transition(pr,snap,sorted(rs+[(d,text,typed)]),key,d)
                    cs,mp,mentions,_=storage_plan(d,raw[d],typed,initial,snap,key)
                    inp=vector_inputs(d,cs,mp)
                    require(all(x[3] in vectors for x in inp) and all(plain(c[4]) in vectors for c in cs),"APPEND_BATCH_VECTOR_INPUT_DRIFT")
                    revalidate()
                    digest=source_file(original[d])
                    with connect(env) as c,c.cursor() as cur:
                        guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
                        require(fingerprint(cur)==before and read_scores(cur,key)==(pl,f),"AUTO_TRANSACTION_CAS")
                        register(cur,original[d],digest,"automatic_in_transaction")
                        uid=service_actor(cur)
                        combined=write_candidate(cur,d,sha(text.encode()),typed,{},[],pr,snap,cs,mp,mentions,
                            inp,vectors,meta,pl,records,key,actor_id=uid,automatic=True)
                        verify_candidate(cur,a,key,base,snap,rd,d,dense,meta,old,pl,records,combined)
                    committed+=1
                    emit("V7_REBUILD_AUTO_COMMITTED",doc_id=d,chunks=len(cs),max_chunk_chars=max(max(len(c[4]),len(c[6])) for c in cs),
                        ready=len(rd)+1,new_f2_rows=len(records),human_approval=False,db_writes=True)
                except Exception as exc:
                    failed+=1
                    code=str(exc) if type(exc) is RuntimeError and str(exc).replace("_","").isalnum() else type(exc).__name__
                    emit("V7_REBUILD_AUTO_ITEM",doc_id=d,status="APPEND_FAILED",code=code,db_writes=False)
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        _,_,_,_,final_ready,_,_,_=state(cur,a,key)
        cur.execute("SELECT count(*) FROM rag.chunks");total_chunks=cur.fetchone()[0]
        require(all(final_ready.get(d)==h for d,h in ready.items()),"AUTO_BASE_READY_DRIFT")
    result=dict(committed=committed,review_staged=len(reviews),blocked=blocked,
         failed=failed,skipped=skipped,ready=len(final_ready),new_chunks=total_chunks-old_chunks,
         old_f2_inference=0,old_embedding_inference=0,gb_training=False,
         seconds=round(time.perf_counter()-t0,3),db_writes=bool(committed or reviews or blocked_rows))
    emit("V7_REBUILD_AUTO_COMPLETE",**result)
    return result


if __name__=="__main__":main()
