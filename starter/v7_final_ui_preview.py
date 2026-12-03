"""Opt-in local A187 browser preview of frozen V3 + Safe Final.
Full-scope synthetic admin only, existing authentication, no restoration,
history, review writes, or production serving. No implicit legacy fallback.
"""
import argparse
import os
import re
import time
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from . import v7_final_live_smoke as live
from . import v7_ui_preview as old
from .v7_acl_runtime import target_guard, synthetic_admin_enabled
from .v7_answer_safe_final_lab import ALIAS, TOKEN, hcx_call, require, emit

LOCK=RLock()
RUNTIME=None
CALL=None
LABELS={"person":"인물","phone_number":"전화번호","email":"이메일",
        "address":"주소","resident_registration_number":"주민등록번호",
        "account_number":"계좌번호","card_number":"카드번호"}
def preload():
    global RUNTIME,CALL
    target_guard()
    require(os.getenv("AEGIS_V7_SYNTHETIC_UI")=="1" and os.getenv("AEGIS_V7_FINAL_UI")=="1"
            and os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1","FINAL_PREVIEW_FLAGS")
    a=SimpleNamespace(threads=int(os.getenv("AEGIS_V7_THREADS","4")),batch=4,model_dir=None,
        snapshot=Path.home()/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json",
        documents=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl",
        embedding_cache=Path.home()/"aegis_private_audit/e2e_runtime/embedding_cache")
    require(1<=a.threads<=8,"FINAL_PREVIEW_THREADS")
    os.umask(0o077)
    rt=live.load_runtime(a)
    # A full-scope synthetic admin is the ONLY supported preview principal.
    # No migration credentials are accepted from an HTTP request.
    if os.getenv("AEGIS_V7_FINAL_SEND_SYNTHETIC")=="1":
        import requests
        session=requests.Session();session.trust_env=False
        env=rt["env"]
        key=next((env.get(k) for k in ("LLM_API_KEY","CLOVA_STUDIO_API_KEY","CLOVA_API_KEY","HCX_API_KEY") if env.get(k)),None)
        require(key and env.get("LLM_MODEL","HCX-007").upper()=="HCX-007","HCX_CONFIG")
        def call(payload):
            require(not old.contains_config_secret(str(payload)),"FINAL_SECRET_GUARD")
            return hcx_call(session,key,payload)
        CALL=call
    else:CALL=None
    RUNTIME=rt
    emit("V7_FINAL_UI_READY",documents=len(rt["ready"]),hcx=CALL is not None,
        synthetic_admin_only=True,restore=False,multiturn=False,db_writes=False)

def access(request,rt,principal=None):
    from fastapi import HTTPException
    from .business_admin import chat_access
    from .db import rag_conn
    target_guard()
    if request.client is None or request.client.host not in ("127.0.0.1","::1"):
        raise HTTPException(403,"로컬 테스트 전용입니다.")
    user,_=chat_access(request)
    if not synthetic_admin_enabled(user) or (principal is not None and user["user_id"]!=principal):
        raise HTTPException(403,"현재 최신 엔진 미리보기는 로컬 관리자 계정만 지원합니다.")
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==rt["ready"],"FINAL_UI_SCOPE_DRIFT")
    return user["user_id"]

def render(payload,out,timing):
    """Translate request-local aliases to the existing frontend display grammar.
    No raw values or restoration mapping are returned."""
    bindings={}
    docs=[]
    selected=set(out["source_ids"]);excerpts=set(out["excerpt_source_ids"])
    for i,d in enumerate(payload["documents"],1):
        did=d["document_id"]
        attrs={a["alias"]:a["label"] for a in d["attributes"]}
        people={a for g in d["local_person_groups"] for a in g["mentions"]}
        counters={"P":0,"V":0}
        for a in ALIAS.findall(d["text"]):
            if a in bindings:
                require(bindings[a][0]==did,"FINAL_UI_ALIAS_COLLISION")
                continue
            kind="P" if a in people else "V"
            label="person" if kind=="P" else attrs.get(a)
            require(label in LABELS,"FINAL_UI_ALIAS_LABEL")
            counters[kind]+=1
            bindings[a]=(did,f"[D{i}_{kind}{counters[kind]}]({LABELS[label]})")
        def doc_alias(m):
            require(m.group() in bindings and bindings[m.group()][0]==did,"FINAL_UI_DOC_ALIAS")
            return bindings[m.group()][1]
        text=ALIAS.sub(doc_alias,d["text"])
        title="답변 출처" if did in selected else "원문 발췌 출처" if did in excerpts else "검색 후보 — 정답 미확정"
        docs.append(dict(doc_id=did,score=None,tokens=[],target_aliases=[],
            masked_text=title+"\n\n[가명처리 문서]\n"+text))
    def answer_alias(m):
        a=m.group()
        require(a in bindings and bindings[a][0] in selected|excerpts,"FINAL_UI_ANSWER_ALIAS")
        return bindings[a][1]
    answer=ALIAS.sub(answer_alias,out["answer"])
    # Query aliases are never eligible for document restoration.
    qlabels={q["alias"]:LABELS.get(q["label"],"개인정보") for q in payload["query_placeholders"]}
    masked_query=ALIAS.sub(lambda m:"["+qlabels.get(m.group(),"개인정보")+"]",payload["question"])
    require(not TOKEN.search(answer+"\n"+masked_query+"\n"+"\n".join(d["masked_text"] for d in docs)),"FINAL_UI_RAW_TOKEN")
    require(not old.contains_config_secret(answer+"\n"+masked_query+"\n"+"\n".join(d["masked_text"] for d in docs)),"FINAL_UI_SECRET")
    return dict(answer=answer,masked_query=masked_query,recheck={"action":"none"},query_tokens=[],docs=docs,
        answer_citations=[dict(doc_id=d,source_type="CITED_UNVERIFIED") for d in out["source_ids"]],
        excerpt_source_ids=out["excerpt_source_ids"],display_source_ids=out["display_source_ids"],
        v7_status=out["status"],answer_mode=out.get("kind",out["status"]),synthetic_preview=True,
        restored={},restored_documents=[],restore_authorized=False,answer_authorized=False,
        restore_status="PREVIEW_DISABLED",conversation_mode="INDEPENDENT",timing=timing)

def chat(request,text):
    require(RUNTIME is not None,"FINAL_UI_NOT_READY")
    rt=RUNTIME
    with LOCK:
        principal=access(request,rt)
        text=text.strip()
        if not text or len(text)>2000 or old.contains_config_secret(text):
            return old.empty("QUERY_NOT_READY")
        t=time.perf_counter()
        payload,aliases,diag=live.query_packet(text,rt)
        retrieval=time.perf_counter()-t
        out=live.answer_packet(payload,aliases,CALL)
        answer_time=time.perf_counter()-t-retrieval
        rt["verify_current"]()
        access(request,rt,principal)
        response=render(payload,out,dict(retrieval_seconds=retrieval,answer_seconds=answer_time,total_seconds=time.perf_counter()-t))
        emit("V7_FINAL_UI_ANSWER",route=diag["route"],status=out["status"],
            candidates=len(response["docs"]),display_sources=response["display_source_ids"],
            identity_state=payload["identity_state"],fallback_reason=out.get("reason"),
            answer_kind=out.get("kind"),ce_pairs=diag.get("ce_pairs",0),
            retrieval_seconds=round(retrieval,3),answer_seconds=round(answer_time,3),
            total_seconds=round(response["timing"]["total_seconds"],3),restore=False)
        return response

def self_test():
    p=dict(question="[[Q1]] 조회",query_placeholders=[dict(alias="[[Q1]]",label="person")],documents=[
        dict(document_id="D",text="[[P1]] 연락처 [[A1]]",attributes=[dict(alias="[[A1]]",label="phone_number")],
             local_person_groups=[dict(mentions=["[[P1]]"])])])
    o=dict(answer="[[P1]]의 연락처는 [[A1]]",source_ids=["D"],excerpt_source_ids=[],display_source_ids=["D"],status="CITED_TEXT_UNVERIFIED")
    r=render(p,o,{})
    require(r["answer"]=="[D1_P1](인물)의 연락처는 [D1_V1](전화번호)" and not r["restored"],"FINAL_UI_RENDER_TEST")
    require(r["masked_query"]=="[인물] 조회","FINAL_UI_QUERY_TEST")
    try:render(p,dict(o,answer="[[P9]]"),{})
    except RuntimeError:pass
    else:raise RuntimeError("FINAL_UI_FOREIGN_ALIAS_TEST")
    print("V7_FINAL_UI_SELF_TEST_PASS",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");p.parse_args();self_test()
