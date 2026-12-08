"""Isolated A187 manual document review and incremental local ingestion.

The opt-in local synthetic UI atomically commits reviewer approval, validated
chunks, vectors and vault mappings. CLI remains for recovery of prior approvals. Existing READY
documents and candidate groups are never rewritten. No automatic ownership or
cross-document identity assertion for newly reviewed records.
"""
import argparse
import hashlib
import json
import os
import re
from collections import defaultdict
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from . import config
from .v7_acl_runtime import target_guard, synthetic_admin_enabled
from .v7_ingestion_stage import build, scope, LABEL_COL, POLICY
from .v7_evidence_gate import render_doc, need
from .s2_pseudonymizer import pseudonymize_local, make_hmac_token, READY

router=APIRouter()
APPROVAL="V7_DOCUMENT_REVIEW_APPROVE"
REASON_PREFIX="manual_review_validated:"


def source_rows():
    from . import v7_ui_preview as ui
    source=ui.source_hashes()
    rows={str(r["id"]):r for r in ui.read_jsonl(ui.EVAL/"holdout_labeled.jsonl")}
    need({d:hashlib.sha256(r["text"].encode()).hexdigest() for d,r in rows.items()}==source,"REVIEW_SOURCE_DRIFT")
    return rows,source


def authorize(request,conn):
    from .business_admin import current
    if os.getenv("AEGIS_V7_SYNTHETIC_UI")!="1" or request.client is None or request.client.host not in ("127.0.0.1","::1"):
        raise HTTPException(403,"격리 합성 리뷰 전용입니다.")
    target_guard()
    user,_=current(request,conn,manager=True)
    if not synthetic_admin_enabled(user):
        raise HTTPException(403,"합성 관리자 미리보기 권한이 필요합니다.")
    return user


def pending_row(conn,doc,source):
    row=conn.execute("SELECT document_id,privacy_status,source_hash FROM rag.document_info WHERE document_id=%s",(doc,)).fetchone()
    if not row or row["privacy_status"]!="REVIEW_REQUIRED" or row["source_hash"]!=source.get(doc):
        raise HTTPException(409,"검토 대기 문서 또는 원문 해시를 확인하세요.")
    return row


def safe_spans(items,n,*,typed=False):
    need(isinstance(items,list) and len(items)<=500,"REVIEW_SPANS")
    out=[]
    for x in items:
        need(isinstance(x,dict),"REVIEW_SPAN")
        a,b=x.get("start"),x.get("end")
        need(type(a) is int and type(b) is int and 0<=a<b<=n,"REVIEW_OFFSET")
        r=dict(start=a,end=b)
        if typed:
            l=x.get("label");need(l in LABEL_COL,"REVIEW_LABEL");r["label"]=l
            if "group" in x:
                g=x["group"];need(l=="person" and isinstance(g,str) and 0<len(g)<=40 and g.isalnum(),"REVIEW_GROUP")
                r["group"]=g
        out.append(r)
    out.sort(key=lambda x:(x["start"],x["end"]))
    if typed:need(all(x["end"]<=y["start"] for x,y in zip(out,out[1:])),"REVIEW_OVERLAP")
    return out


def detector_protection(text,detector):
    typed,meta=detector.detect(text)
    need(meta.get("source")=="v7_context_validated" and meta.get("deployment_approved") is False,"REVIEW_DETECTOR_CONTRACT")
    need(meta.get("unmapped_non_o_uncovered_tokens")==0,"REVIEW_UNMAPPED")
    from .v7_protection_policy import effective_masks
    masks=effective_masks(text,typed,meta)
    # Shared P1 policy preserves all typed and unresolved protection.
    return safe_spans(typed,len(text),typed=True),safe_spans(masks,len(text)),safe_spans(meta.get("review_events",[]),len(text))



def review_items(text,typed,protected,events):
    """Show only uncertain spans, including protected but untyped portions.
    Expand across overlapping typed spans so a choice never splits an entity.
    Stable, server-derived offsets; no gold labels or document-specific rules.
    """
    def merge(spans):
        out=[]
        for a,b in sorted(spans):
            if out and a<out[-1][1]:out[-1]=(out[-1][0],max(b,out[-1][1]))
            else:out.append((a,b))
        return out
    uncertain=[(x["start"],x["end"]) for x in events]
    for p in protected:
        a,b=p["start"],p["end"];cursor=a
        for t in typed:
            if t["end"]<=cursor:continue
            if t["start"]>=b:break
            if cursor<t["start"]:uncertain.append((cursor,min(b,t["start"])))
            cursor=max(cursor,min(b,t["end"]))
        if cursor<b:uncertain.append((cursor,b))
    spans=merge([(a,b) for a,b in uncertain if text[a:b].strip()])
    while True:
        expanded=merge(spans+[(t["start"],t["end"]) for t in typed
            if any(a<t["end"] and t["start"]<b for a,b in spans)])
        if expanded==spans:break
        spans=expanded
    # Same V6-style nearby context, with every other protected span hidden.
    def context(lo,hi):
        out=[];cursor=lo
        for a,b in merge([(max(lo,p["start"]),min(hi,p["end"])) for p in protected+events if p["start"]<hi and lo<p["end"]]):
            out.extend((text[cursor:a],"[가림]"));cursor=b
        out.append(text[cursor:hi])
        return "".join(out)
    return [dict(id=str(i+1),start=a,end=b,text=text[a:b],
        context_before=context(max(0,a-45),a),context_after=context(b,min(len(text),b+45)),
        suggested_label=next((t["label"] for t in typed if (t["start"],t["end"])==(a,b)),None))
        for i,(a,b) in enumerate(spans)]


def review_choices(text,typed,protected,events,choices):
    items=review_items(text,typed,protected,events)
    need(bool(items),"REVIEW_NO_SUSPECT_SPANS")
    need(isinstance(choices,dict) and set(choices)=={x["id"] for x in items},"REVIEW_ALL_CHOICES_REQUIRED")
    final=[t for t in typed if not any(t["start"]<x["end"] and x["start"]<t["end"] for x in items)]
    excluded=[];edited=[]
    for x in items:
        decision=choices[x["id"]]
        # Legacy exact-span decisions remain valid; new UI sends explicit offsets.
        if isinstance(decision,str):decision=dict(label=decision,start=x["start"],end=x["end"])
        need(isinstance(decision,dict),"REVIEW_CHOICE")
        label=decision.get("label");a,b=decision.get("start"),decision.get("end")
        need(isinstance(label,str) and label in {*LABEL_COL,"NOT_PII","MASK"},"REVIEW_LABEL")
        need(type(a) is int and type(b) is int and 0<=a<b<=len(text) and bool(text[a:b].strip()),"REVIEW_OFFSET")
        # A boundary correction must overlap the original item and must not
        # silently overwrite another adjudication or an unaffected typed span.
        need(a<x["end"] and x["start"]<b,"REVIEW_RANGE_DISJOINT")
        need(not any(y["id"]!=x["id"] and a<y["end"] and y["start"]<b for y in items),"REVIEW_RANGE_CONFLICT")
        # Explicit administrator address-boundary correction may absorb an
        # entire adjacent typed address. Never truncate or overwrite a
        # different entity type, or join across lines/other review decisions.
        touched=[t for t in final if a<t["end"] and t["start"]<b]
        if touched:
            need(label=="address" and all(t["label"]=="address" and a<=t["start"]<t["end"]<=b for t in touched)
                and "\n" not in text[a:b] and "\r" not in text[a:b],"REVIEW_RANGE_CONFLICT")
            # Only adjacent spans with whitespace/parenthesis separators can
            # be merged, not arbitrary portions of the document.
            intervals=sorted([(x["start"],x["end"])]+[(t["start"],t["end"]) for t in touched])
            need(all(not text[u:v].strip(" \t()") for (_,u),(v,_) in zip(intervals,intervals[1:]) if u<v),"REVIEW_RANGE_CONFLICT")
            final=[t for t in final if t not in touched]
        need(not any(a<y["end"] and y["start"]<b for y in edited),"REVIEW_RANGE_CONFLICT")
        span=dict(start=a,end=b);edited.append(span)
        # Nonselected portions of a corrected suspect are explicitly classified
        # NOT_PII by the reviewer, never globally whitelisted.
        for lo,hi in ((x["start"],min(a,x["end"])),(max(b,x["start"]),x["end"])):
            if lo<hi:excluded.append(dict(start=lo,end=hi))
        if label=="NOT_PII":
            need((a,b)==(x["start"],x["end"]),"REVIEW_NOT_PII_WHOLE")
            excluded.append(span)
        elif label=="MASK":
            need((a,b)==(x["start"],x["end"]),"REVIEW_MASK_WHOLE")
        else:final.append(dict(span,label=label))
    return safe_spans(final,len(text),typed=True),safe_spans(excluded,len(text))


def subtract_protection(protected,excluded):
    out=[]
    for p in protected:
        fragments=[(p["start"],p["end"])]
        for e in excluded:
            a,b=e["start"],e["end"]
            fragments=[f for x,y in fragments for f in ((x,min(y,a)),(max(x,b),y)) if f[0]<f[1]] if fragments else []
        out.extend(dict(start=a,end=b) for a,b in fragments)
    return out



def unchanged_ranges(text,jobs,records,aliases,rendered):
    """Exact raw-to-alias unchanged segments; replacement interiors are never mappable."""
    typed={(r["start"],r["end"]):r["view_token"] for r in records}
    pieces=[];ranges=[];cursor=pos=0
    def gap(a,b):
        nonlocal pos
        if a<b:ranges.append((a,b,pos,pos+b-a))
        pieces.append(text[a:b]);pos+=b-a
    for job in jobs:
        a,b=job["start"],job["end"];gap(cursor,a)
        if job["kind"]=="hmac":
            alias,label=aliases[typed[(a,b)]];replacement=alias+"("+label+")"
        elif job["kind"]=="residual":replacement="[REDACTED_UNCLASSIFIED]"
        elif job["kind"]=="role":replacement="[ROLE_REFERENCE]"
        else:raise RuntimeError("REVIEW_REPLACEMENT_KIND")
        pieces.append(replacement);pos+=len(replacement);cursor=b
    gap(cursor,len(text))
    need("".join(pieces)==rendered,"REVIEW_OFFSET_PROJECTION")
    return ranges


def approved_clear_offsets(text,jobs,records,aliases,rendered,excluded):
    ranges=[]
    for a,b,lo,hi in unchanged_ranges(text,jobs,records,aliases,rendered):
        for x in excluded:
            start,end=max(a,x["start"]),min(b,x["end"])
            if start<end:ranges.append((lo+start-a,lo+end-a))
    return ranges


def residual_raw_offsets(text,jobs,records,aliases,rendered,spans):
    ranges=unchanged_ranges(text,jobs,records,aliases,rendered)
    result=[]
    for a,b in spans:
        matches=[dict(start=x+a-lo,end=x+b-lo)
                 for x,y,lo,hi in ranges if lo<=a<b<=hi]
        if len(matches)!=1:return []
        r=matches[0]
        if text[r["start"]:r["end"]]!=rendered[a:b] or not text[r["start"]:r["end"]].strip():return []
        result.append(r)
    return safe_spans(result,len(text))



def prepare_document(doc,row,typed,extra,detector,key,*,excluded=(),original_protection=None,residual_review=None):
    text=row["text"]
    if original_protection is None:_,protected,_=detector_protection(text,detector)
    else:protected=safe_spans(original_protection,len(text))
    typed=safe_spans(typed,len(text),typed=True);extra=safe_spans(extra,len(text))
    # Explicit reviewer decisions only; independent residual scan still applies.
    all_masks=subtract_protection(protected,excluded)+extra+typed
    h=[{k:r[k] for k in ("start","end","label")} for r in typed]
    p=pseudonymize_local(text,dict(decision=READY,entities=h,
        entities_for_pseudonymization=h,mask_intervals=all_masks,redaction_intervals=[]),hmac_key=key)
    rev=hashlib.sha256(text.encode()).hexdigest()
    groups=defaultdict(list);group_names={};records=[]
    for m,r in zip(p.safe_token_manifest,typed):
        need((m["start"],m["end"],m["label"])==(r["start"],r["end"],r["label"]),"REVIEW_MANIFEST")
        rec=dict(m,value_token=m["token"],view_token=m["token"])
        if m["label"]=="person":
            t="<PERSON_"+scope(key,"mention",[doc,rev,m["start"],m["end"]])+">"
            # Only reviewer-declared within-document groups; no name-only merge.
            g=r.get("group","offset:"+str(m["start"]))
            need(group_names.setdefault(g,m["token"])==m["token"],"REVIEW_GROUP_NAME_CONFLICT")
            groups[g].append(t);rec["view_token"]=t;rec["_group"]=g
        records.append(rec)
    need(len(records)==len(typed),"REVIEW_MANIFEST_COUNT")
    gids={g:scope(key,"candidate_group",sorted(ts)) for g,ts in groups.items()}
    for r in records:
        if "_group" in r:r["candidate_group_id"]=gids[r.pop("_group")]
    from .v7_ingestion_stage import TOKEN
    found=list(TOKEN.finditer(p.sanitized_text));need(len(found)==len(records),"REVIEW_TOKEN_PARITY")
    pieces=[];end=0
    for m,r in zip(found,records):
        need(m.group()==r["value_token"],"REVIEW_TOKEN_ORDER")
        pieces.extend([p.sanitized_text[end:m.start()],r["view_token"]]);end=m.end()
    pieces.append(p.sanitized_text[end:]);view="".join(pieces)
    snap=dict(schema="aegisrag_local_ingestion_v1",scope="A187_DEVELOPMENT_ONLY",
        external_transfer_approved=False,cross_doc_auto_transfer_enabled=False,
        documents=[dict(doc_id=doc,index_text=p.sanitized_text,mention_text=view,records=records,external_transfer_approved=False)],
        candidate_groups=[dict(candidate_group_id=gids[g],mention_tokens=ts,status="PROVISIONAL") for g,ts in groups.items()],
        excluded_documents=[],ownership_evidence=[])
    docs,chunks,mapping,mentions,_=build(snap,{doc:row},key,make_hmac_token)
    need(chunks and [c[2] for c in chunks]==list(range(len(chunks))),"REVIEW_CHUNK_SEQUENCE")
    from .v7_retrieval_evidence import Evidence
    from .v7_answer_replay import inspect_scan, SECRET
    mp={t:(l,n) for t,(l,n,_) in mapping.items()}
    ev=Evidence([(r["doc_id"],r["mention_token"],r["candidate_group_id"],r["name_token"],r["evidence"]) for r in mentions],mp,{doc})
    alias_text,aliases,_=render_doc(doc,view,ev,mp,1)
    need(not SECRET.search(text),"REVIEW_SECRET")
    ok,spans,rep=inspect_scan(alias_text,detector)
    if not ok and excluded and rep["reason"]=="PROTECTION_SPANS" and not rep.get("unmapped"):
        cleared=approved_clear_offsets(text,p.replacement_intervals,records,aliases,alias_text,excluded)
        # Human adjudication can resolve the exact false-positive span in
        # local ingestion. Any new, overlapping, or unmapped detection fails.
        # The normal chat external-egress scan still runs independently.
        ok=bool(spans) and all(any(x<=a<b<=y for x,y in cleared) for a,b in spans)
    if not ok and residual_review is not None and rep["reason"]=="PROTECTION_SPANS" and not rep.get("unmapped"):
        residual_review.extend(residual_raw_offsets(text,p.replacement_intervals,records,aliases,alias_text,spans))
    need(ok,"REVIEW_RESIDUAL_RESCAN_"+rep["reason"])
    return docs,chunks,mapping,mentions


@router.get("/v7-review")
def review_page(request:Request):
    from .business_admin import connection, ROOT
    with connection() as c:authorize(request,c)
    from fastapi.responses import RedirectResponse
    return RedirectResponse('/admin#detect',status_code=303,headers={'Cache-Control':'no-store'})


def review_inventory(c):
    rows=c.execute("""SELECT document_id,document_type AS doc_type,privacy_status,privacy_reason FROM rag.document_info
        WHERE privacy_status='REVIEW_REQUIRED' OR privacy_reason LIKE 'manual_review_validated:%'
        ORDER BY document_id""").fetchall()
    approvals={r["after_value"]["doc_id"] for r in c.execute("SELECT after_value FROM auth.permission_change_log WHERE action=%s",(APPROVAL,)).fetchall()}
    return [dict(r,approval_recorded=r["document_id"] in approvals) for r in rows]


@router.get("/api/v7-review")
def list_review(request:Request):
    from . import v7_rebuild_review_backend as rb
    if rb.enabled():return JSONResponse(rb.inventory(request),headers={"Cache-Control":"no-store"})
    from .business_admin import connection
    with connection() as c:
        authorize(request,c)
        items=review_inventory(c)
    return JSONResponse({"items":items},headers={"Cache-Control":"no-store"})


@router.get("/api/v7-review/{doc}")
def review_detail(doc:str,request:Request):
    from . import v7_rebuild_review_backend as rb
    if rb.enabled():return JSONResponse(rb.detail(request,doc),headers={"Cache-Control":"no-store"})
    from .business_admin import connection,log
    from . import v7_ui_preview as ui
    raw,source=source_rows()
    with connection() as c:
        user=authorize(request,c);pending_row(c,doc,source)
        log(c,user["user_id"],"V7_DOCUMENT_REVIEW_VIEW","격리 합성 문서 검토",after={"doc_id":doc,"source_hash":source[doc]})
    try:
        with ui.LOCK:
            text=raw[doc]["text"]
            typed,masks,events=detector_protection(text,ui.MODELS["detector"])
    except Exception:
        raise HTTPException(409,"탐지 결과를 안전하게 검토할 수 없습니다.") from None
    items=review_items(text,typed,masks,events)
    # Explicitly authorized local synthetic reviewer only; never sent to HCX.
    # Original is read from the immutable local corpus, not stored in RAG DB.
    return JSONResponse(dict(doc_id=doc,source_hash=source[doc],text=text,items=items),headers={"Cache-Control":"no-store"})


class Approve(BaseModel):
    doc_id:str=Field(min_length=1,max_length=40)
    source_hash:str=Field(min_length=64,max_length=64)
    choices:dict[str,str | dict]
    confirmed:bool=False


class BatchApprove(BaseModel):
    documents:list[Approve]=Field(min_length=1,max_length=16)


@router.post("/api/v7-review/batch")
def approve_batch(body:BatchApprove,request:Request):
    from . import v7_rebuild_review_backend as rb
    if not rb.enabled():raise HTTPException(409,"REBUILD_BATCH_NOT_ENABLED")
    return rb.approve_batch(request,body.documents)


@router.post("/api/v7-review/approve")
def approve(body:Approve,request:Request):
    """Opt-in local synthetic UI: approval + indexing commit together.
    Reuse resident models, never accept raw document text or DB targets from UI.
    """
    from . import v7_rebuild_review_backend as rb
    if rb.enabled():return rb.approve(request,body)
    from .business_admin import connection,LOCK_ID
    from . import v7_ui_preview as ui
    from .v7_db_retrieval import plain
    from .data_version import fingerprint
    from psycopg.rows import dict_row,tuple_row
    from psycopg.types.json import Jsonb
    import psycopg
    raw,source=source_rows()
    with connection() as c:
        authorize(request,c);pending_row(c,body.doc_id,source)
    final_mode=os.getenv("AEGIS_V7_FINAL_UI")=="1"
    if final_mode and os.getenv("AEGIS_V7_REVIEW_APPEND")!="1":
        raise HTTPException(409,"최신 엔진의 증분 승인 설정이 비활성화되어 있습니다.")
    if os.getenv("AEGIS_V7_AUTO_REVIEW","0")!="1":
        raise HTTPException(503,"합성 자동 적재 설정이 비활성화되어 있습니다.")
    if not body.confirmed or body.source_hash!=source.get(body.doc_id):
        raise HTTPException(400,"원문 전체 검토와 해시 확인이 필요합니다.")
    doc=body.doc_id;env=target_guard();key=bytes.fromhex(config.HMAC_KEY)
    try:
        text=raw[doc]["text"]
        extra=[]
        # No database writes occur during validation or embedding.
        from contextlib import nullcontext
        from . import v7_final_ui_preview as final,v7_chat_history as history
        # Match history -> final lock order. No query can see a partially
        # published runtime while the approval transaction is in flight.
        with (history.LOCK if final_mode else nullcontext()),ui.LOCK:
            need(ui.MODELS is not None,"REVIEW_MODELS_NOT_READY")
            root=final.RUNTIME if final_mode else None
            if final_mode:
                need(root is not None,"REVIEW_FINAL_NOT_READY")
                root["verify_current"]()
            original,masks,events=detector_protection(text,ui.MODELS["detector"])
            typed,excluded=review_choices(text,original,masks,events,body.choices)
            _,chunks,mapping,mentions=prepare_document(doc,raw[doc],typed,extra,ui.MODELS["detector"],key,excluded=excluded)
            chunk=chunks[0]
            vector=ui.MODELS["dense"].encode([plain(chunk[4])],"review_document")[0]
            append_record={}
            if final_mode:
                from .v7_review_registry import candidate_for_approval,committed_snapshot,FIELD
                snap,detected=candidate_for_approval(root,doc,text,typed)
                append_record[FIELD]=dict(previous_revision=root["snapshot"]["snapshot_revision"],snapshot=snap)
            # Deliberately isolated maintenance connection, never a generic
            # SQL endpoint; production needs a separate scoped writer role.
            with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
                    user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5,
                    row_factory=dict_row) as c,c.cursor(row_factory=tuple_row) as cur:
                cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
                cur.execute("SELECT pg_advisory_xact_lock(738219461083)")
                user=authorize(request,c);pending_row(c,doc,source)
                cur.execute("SELECT version_num FROM public.alembic_version")
                need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
                cur.execute("SELECT status,key_fingerprint FROM auth.data_version WHERE version='v1'")
                need(cur.fetchall()==[("BUILDING",fingerprint(config.HMAC_KEY))],"VERSION_GUARD")
                before=audit_storage(cur,raw,source)
                if final_mode:
                    need(before["ready"]==len(root["ready"]),"REVIEW_READY_COUNT_DRIFT")
                    cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
                    need(dict(cur.fetchall())==root["ready"],"REVIEW_READY_SCOPE_DRIFT")
                    need(committed_snapshot(cur,root["base_snapshot"],root["detected"],key,root["ready"])==root["snapshot"],"REVIEW_PRIOR_CAS")
                cur.execute("SELECT privacy_status,source_hash FROM rag.document_info WHERE document_id=%s FOR UPDATE",(doc,))
                need(cur.fetchall()==[("REVIEW_REQUIRED",source[doc])],"REVIEW_STATE_CHANGED")
                cur.execute("""INSERT INTO auth.permission_change_log
                    (actor_user_id,target_role_code,action,reason,after_value)
                    VALUES (%s,'ADMIN',%s,%s,%s) RETURNING log_id""",
                    (user["user_id"],APPROVAL,"원문 전체 및 보호 범위 검토 완료",
                    Jsonb(dict(doc_id=doc,source_hash=body.source_hash,typed=typed,extra_masks=extra,excluded=excluded,choices=body.choices,confirmed=True,**append_record))))
                approval_id=cur.fetchone()[0]
                persist_prepared(cur,doc,chunk,mapping,mentions,vector,approval_id,raw,source,key)
                if final_mode:
                    # Validate/build before commit; any exception rolls back
                    # approval audit, chunks, mentions and token map together.
                    from .v7_final_live_smoke import refresh_append
                    replacement=refresh_append(root,cur,snap,detected)
            # The connection context committed successfully. Publish only now.
            if final_mode:
                final.RUNTIME=replacement
                final.TURNS.clear()
                print("V7_REVIEW_RUNTIME_PUBLISHED",len(replacement["ready"]),flush=True)
    except HTTPException:
        raise
    except Exception as e:
        code=str(e) if type(e) is RuntimeError and re.fullmatch("[A-Z0-9_]{1,100}",str(e)) else "REVIEW_INDEX_TRANSACTION_FAILED"
        print("V7_REVIEW_AUTO_FAILED",code,flush=True)
        raise HTTPException(409,code) from None
    print("V7_REVIEW_INDEXED",doc,flush=True)
    return {"approved":True,"indexed":True,"doc_id":doc,"privacy_status":"READY"}


def audit_storage(cur,raw,source):
    """Read-only cross-schema invariant: no unapproved document data or orphan
    value token. Original variants must belong to a ready document using it.
    Does not prove that detection labels are semantically correct.
    """
    from . import v7_ui_preview as ui
    ready=ui.check_sources(cur,source)
    cur.execute("SELECT count(*) FROM vault.person_mention m LEFT JOIN rag.document_info d ON d.document_id=m.doc_id WHERE d.document_id IS NULL OR d.privacy_status<>'READY'")
    need(cur.fetchone()[0]==0,"REVIEW_UNAPPROVED_MENTION")
    cur.execute("SELECT doc_id,tokens FROM rag.chunks")
    refs=defaultdict(set)
    for d,ts in cur.fetchall():
        need(d in ready,"REVIEW_UNAPPROVED_CHUNK")
        for t in ts:
            if not t.startswith("region_v1_"):refs[t].add(d)
    cur.execute("SELECT token,originals FROM vault.token_map")
    seen=set()
    for t,originals in cur.fetchall():
        need(t in refs and t not in seen,"REVIEW_ORPHAN_VAULT_TOKEN")
        seen.add(t)
        need(bool(originals) and all(isinstance(o,str) and o and any(o in raw[d]["text"] for d in refs[t]) for o in originals),"REVIEW_ORIGINAL_SCOPE")
    need(seen==set(refs),"REVIEW_MISSING_VAULT_TOKEN")
    return dict(ready=len(ready),pending=len(source)-len(ready),vault_tokens=len(seen),
                unapproved_chunks=0,unapproved_mentions=0,orphan_vault_tokens=0)


def check_storage():
    import psycopg
    from . import v7_ui_preview as ui
    env=target_guard();raw,source=source_rows()
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as c,c.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        result=audit_storage(cur,raw,source)
        # Read-only verification of the actual committed review decisions.
        cur.execute("""SELECT document_id,privacy_status,privacy_reason
            FROM rag.document_info WHERE privacy_status='REVIEW_REQUIRED'
            OR privacy_reason LIKE 'manual_review_validated:%' ORDER BY document_id""")
        review_docs=cur.fetchall()
        for doc,status,reason in review_docs:
            cur.execute("SELECT count(*),count(embedding) FROM rag.chunks WHERE doc_id=%s",(doc,))
            chunks,embeddings=cur.fetchone()
            cur.execute("SELECT count(*) FROM vault.person_mention WHERE doc_id=%s",(doc,))
            mentions=cur.fetchone()[0]
            boundary_ok=None;typed_count=None
            if status=="READY":
                approval_id=int(reason.split(":")[-1])
                cur.execute("SELECT after_value FROM auth.permission_change_log WHERE log_id=%s AND action=%s",(approval_id,APPROVAL))
                rows=cur.fetchall();need(len(rows)==1,"REVIEW_AUDIT_RECORD")
                plan=rows[0][0]
                need(plan["doc_id"]==doc and plan["source_hash"]==source[doc] and plan["confirmed"] is True,"REVIEW_AUDIT_PROVENANCE")
                expected={(r["start"],r["end"]) for r in plan["typed"] if r["label"]=="person"}
                cur.execute("SELECT start_offset,end_offset FROM vault.person_mention WHERE doc_id=%s AND mention_token IS NOT NULL",(doc,))
                actual=set(cur.fetchall())
                boundary_ok=actual==expected
                need(boundary_ok and chunks==embeddings==1,"REVIEW_COMMIT_BOUNDARY_OR_INDEX")
                typed_count=len(plan["typed"])
            else:
                need(chunks==embeddings==mentions==0,"REVIEW_PENDING_STORAGE")
            print("V7_REVIEW_DOCUMENT_CHECK",json.dumps(dict(doc_id=doc,status=status,chunks=chunks,embeddings=embeddings,mention_rows=mentions,approved_spans=typed_count,person_boundaries_match=boundary_ok),sort_keys=True),flush=True)
    # Execute the identical list query as the UI with the actual web DB role.
    from .business_admin import connection
    with connection() as conn:
        items=review_inventory(conn)
    pending=sum(x["privacy_status"]=="REVIEW_REQUIRED" for x in items)
    need(pending==result["pending"] and len(items)==3,"REVIEW_UI_INVENTORY_MISMATCH")
    print("V7_REVIEW_STORAGE_OK",json.dumps(result,sort_keys=True),flush=True)
    print("V7_REVIEW_UI_LIST_OK",json.dumps(dict(pending=pending,indexed=len(items)-pending)),flush=True)
    return result


def persist_prepared(cur,doc,chunk,mapping,mentions,vector,approval_id,raw,source,key):
    """One transaction, shared by the isolated UI and legacy recovery CLI."""
    from psycopg.types.json import Jsonb
    from .v7_ingestion_stage import COLS
    from .v7_db_retrieval import region_keys
    tokens=set(chunk[5])
    for t,(l,n,_) in mapping.items():
        if l=="address":tokens.update(region_keys(n,key))
    for table in ("rag.chunks","vault.person_mention"):
        cur.execute("SELECT count(*) FROM "+table+" WHERE doc_id=%s",(doc,));need(cur.fetchone()[0]==0,"REVIEW_ALREADY_INDEXED")
    for t,(l,n,o) in mapping.items():
        cur.execute("SELECT label,normalized,originals FROM vault.token_map WHERE token=%s FOR UPDATE",(t,))
        old=cur.fetchone()
        if old:
            need(old[:2]==(l,n),"REVIEW_TOKEN_COLLISION")
            cur.execute("UPDATE vault.token_map SET originals=%s WHERE token=%s",(sorted(set(old[2])|o),t))
        else:cur.execute("INSERT INTO vault.token_map(token,label,normalized,originals) VALUES (%s,%s,%s,%s)",(t,l,n,sorted(o)))
    cols=["doc_id","owner_key","role","name_token",*COLS,"source_hash","reason","start_offset","end_offset","mention_token","candidate_group_id","evidence"]
    cur.executemany("INSERT INTO vault.person_mention("+",".join(cols)+",status,policy_version,sensitivity) VALUES ("+",".join(["%s"]*len(cols))+",'held',%s,'strict')",[tuple(Jsonb(m[k]) if k=="evidence" else m[k] for k in cols)+(POLICY,) for m in mentions])
    cur.execute("INSERT INTO rag.chunks(chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text,embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)",(*chunk[:5],sorted(tokens),chunk[6],"["+",".join(map(str,vector.tolist()))+"]"))
    cur.execute("UPDATE rag.document_info SET privacy_status='READY',privacy_reason=%s,pipeline_version=%s,updated_at=now() WHERE document_id=%s AND privacy_status='REVIEW_REQUIRED'",(REASON_PREFIX+str(approval_id),POLICY,doc))
    need(cur.rowcount==1,"REVIEW_UPDATE_COUNT")
    audit_storage(cur,raw,source)


def apply(threads):
    from . import v7_ui_preview as ui
    from .v7_db_retrieval import Dense,plain,region_keys
    from .v7_ingestion_stage import COLS
    from .business_admin import connection,LOCK_ID
    from types import SimpleNamespace
    import psycopg
    from psycopg.types.json import Jsonb
    from .data_version import fingerprint
    env=target_guard();raw,source=source_rows();key=bytes.fromhex(config.HMAC_KEY)
    ui.preflight()
    with connection() as c:
        rows=c.execute("""SELECT l.log_id,l.after_value FROM auth.permission_change_log l
            JOIN auth.user_info u ON u.user_id=l.actor_user_id
            JOIN auth.role_info r USING(role_code)
            WHERE l.action=%s AND u.status='ACTIVE' AND u.can_review_persons AND r.can_manage_users
            ORDER BY l.log_id""",(APPROVAL,)).fetchall()
        pending={r["document_id"] for r in c.execute("SELECT document_id FROM rag.document_info WHERE privacy_status='REVIEW_REQUIRED'").fetchall()}
    plans={r["after_value"]["doc_id"]:r for r in rows if r["after_value"]["doc_id"] in pending}
    if not plans:
        print("V7_REVIEW_NO_APPROVED_PENDING",flush=True);return
    detector=ui.load_detector(SimpleNamespace(threads=threads,model_dir=None))
    dense=Dense(4,threads)
    for doc,r in sorted(plans.items()):
        x=r["after_value"];need(x.get("confirmed") is True and x["source_hash"]==source[doc],"REVIEW_APPROVAL_DRIFT")
        _,chunks,mapping,mentions=prepare_document(doc,raw[doc],x["typed"],x["extra_masks"],detector,key,excluded=x.get("excluded",[]))
        chunk=chunks[0];vector=dense.encode([plain(chunk[4])],"review_document")[0]
        tokens=set(chunk[5])
        for t,(l,n,_) in mapping.items():
            if l=="address":tokens.update(region_keys(n,key))
        with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as c,c.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            cur.execute("SELECT pg_advisory_xact_lock(738219461083)")
            cur.execute("SELECT version_num FROM public.alembic_version");need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
            cur.execute("SELECT status,key_fingerprint FROM auth.data_version WHERE version='v1'");need(cur.fetchall()==[("BUILDING",fingerprint(config.HMAC_KEY))],"VERSION_GUARD")
            audit_storage(cur,raw,source)
            cur.execute("SELECT privacy_status,source_hash FROM rag.document_info WHERE document_id=%s FOR UPDATE",(doc,))
            need(cur.fetchall()==[("REVIEW_REQUIRED",source[doc])],"REVIEW_STATE_CHANGED")
            cur.execute("SELECT l.log_id FROM auth.permission_change_log l JOIN auth.user_info u ON u.user_id=l.actor_user_id JOIN auth.role_info r USING(role_code) WHERE l.action=%s AND l.after_value->>'doc_id'=%s AND u.status='ACTIVE' AND u.can_review_persons AND r.can_manage_users ORDER BY l.log_id DESC LIMIT 1",(APPROVAL,doc))
            need(cur.fetchall()==[(r["log_id"],)],"REVIEW_APPROVAL_CHANGED")
            persist_prepared(cur,doc,chunk,mapping,mentions,vector,r["log_id"],raw,source,key)
        print("V7_REVIEW_INDEXED",doc,flush=True)
    print("V7_REVIEW_APPLY_COMPLETE",len(plans),flush=True)


def self_test():
    assert safe_spans([{"start":1,"end":2,"label":"person","group":"1"}],3,typed=True)[0]["group"]=="1"
    try:safe_spans([{"start":0,"end":2,"label":"person"},{"start":1,"end":3,"label":"person"}],3,typed=True)
    except RuntimeError:pass
    else:raise AssertionError("OVERLAP")
    text="가상민 업무 접수"
    typed=[dict(start=0,end=3,label="person")]
    masks=[dict(start=0,end=3),dict(start=4,end=6)]
    events=[dict(start=4,end=6)]
    items=review_items(text,typed,masks,events)
    assert len(items)==1 and items[0]["text"]=="업무"
    final,excluded=review_choices(text,typed,masks,events,{"1":"NOT_PII"})
    assert final==typed and subtract_protection(masks,excluded)==[dict(start=0,end=3)]
    assert items[0]["context_before"]=="[가림] "
    assert approved_clear_offsets(text,[dict(start=0,end=3,kind="hmac")],[dict(start=0,end=3,view_token="t")],{"t":("[D1_P1]","인물")},"[D1_P1](인물) 업무 접수",excluded)==[(12,14)]
    assert review_choices(text,typed,masks,events,{"1":"person"})[0][-1]["label"]=="person"
    sample="가상민이 문의"
    t=[dict(start=0,end=4,label="person")]
    fixed,clear=review_choices(sample,t,t,t,{"1":dict(start=0,end=3,label="person")})
    assert fixed==[dict(start=0,end=3,label="person")] and clear==[dict(start=3,end=4)]
    assert subtract_protection(t,clear)==[dict(start=0,end=3)]
    # Synthetic independent address correction: combine a reviewed prefix
    # with the complete already typed adjacent address, without unmasking.
    addr="(12345) 가상시 가람로 1"
    aa=addr.index("가상시")
    typed_addr=[dict(label="address",start=aa,end=len(addr))]
    events_addr=[dict(start=0,end=7)]
    fixed,_=review_choices(addr,typed_addr,typed_addr+events_addr,events_addr,{"1":dict(start=0,end=len(addr),label="address")})
    assert fixed==[dict(label="address",start=0,end=len(addr))]
    try:review_choices(addr,typed_addr,typed_addr+events_addr,events_addr,{"1":dict(start=0,end=aa+2,label="address")})
    except RuntimeError:pass
    else:raise AssertionError("PARTIAL_ADDRESS_OVERWRITE")
    try:review_choices(sample,t,t,t,{"1":dict(start=5,end=7,label="person")})
    except RuntimeError:pass
    else:raise AssertionError("DISJOINT_REVIEW_RANGE")
    try:review_choices(text,typed,masks,events,{})
    except RuntimeError:pass
    else:raise AssertionError("REVIEW_INCOMPLETE")
    jobs=[dict(start=0,end=3,kind="hmac")]
    records=[dict(start=0,end=3,view_token="t")]
    aliases={"t":("[D1_P1]","인물")}
    rendered="[D1_P1](인물) 업무 접수"
    assert residual_raw_offsets(text,jobs,records,aliases,rendered,[(12,14)])==[dict(start=4,end=6)]
    assert residual_raw_offsets(text,jobs,records,aliases,rendered,[(0,2)])==[]
    assert residual_raw_offsets(text,jobs,records,aliases,rendered,[(10,14)])==[]
    assert residual_raw_offsets(text,jobs,records,aliases,rendered,[(12,14),(0,1)])==[]
    print("V7_DOCUMENT_REVIEW_SELF_TEST_PASS",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--apply",action="store_true");p.add_argument("--threads",type=int,default=2);p.add_argument("--self-test",action="store_true");p.add_argument("--check-storage",action="store_true");a=p.parse_args()
    self_test()
    if a.check_storage:check_storage()
    if a.apply:
        try:apply(a.threads)
        except Exception as e:
            print("V7_REVIEW_APPLY_FAILED",str(e) if type(e) is RuntimeError and str(e).replace("_","").isalnum() else type(e).__name__,flush=True)
            raise SystemExit(1) from None
