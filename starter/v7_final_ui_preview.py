"""Opt-in local A187 browser preview of frozen V3 + Safe Final.
Full-scope synthetic admin only, existing authentication, no restoration,
history, review writes, or production serving. No implicit legacy fallback.
"""
import argparse
import hashlib
from collections import OrderedDict
import os
import re
import time
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from . import v7_final_live_smoke as live
from . import v7_ui_preview as old
from .v7_acl_runtime import target_guard, synthetic_admin_enabled
from .v7_conversation import ID, DETAIL, RETRY, PRIVATE_DETAIL, REFERENCE, known_subject_spans
from .v7_ranking import suffix
from .v7_answer_safe_final_lab import ALIAS, TOKEN, hcx_call, require, emit

LOCK=RLock()
RUNTIME=None
CALL=None
TURNS=OrderedDict()
TTL=1800
MAX_TURNS=64
# Closed follow-up grammar. No arbitrary new name or identifier can be
# concatenated into the prior subject. The prior user/assistant prose is not
# sent to the provider; only masked query and previously displayed sources.
ROLE_DETAIL=re.compile(r"(?:그\s*(?:건|문서|신청|사건|고객)(?:의)?\s*)?(?:담당자|담당\s*직원|담당\s*부서|심사역|신청인|대리인|승인자|처리\s*담당자)(?:은|는|이|가|도)?\s*(?:누구(?:야|인가요|인지)?|어디(?:야|인가요)?|알려\s*(?:줘|주세요))?\s*[?.!]*\Z")
def resolve_turn(text,prior,known_names):
    if re.match(r"^새\s*질문\s*[:：]",text):
        return "NEW_TOPIC",re.sub(r"^새\s*질문\s*[:：]\s*","",text)
    if prior and prior.get("pending"):
        partial,a,b=prior["pending"]
        base=prior["base"]
        found=known_subject_spans(text,known_names)
        if len(found)==1:
            start,end,name=found[0]
            tail=text[end:].strip()
            if not text[:start].strip() and re.fullmatch(r"(?:님|씨)?\s*(?:고객|직원)?\s*(?:이야|이에요|입니다|이요|요|말이야)?\s*[?.!]*",tail) and suffix(name,partial) and len(name)>len(partial) and base[a:b]==partial:
                return "REFINE_NAME",base[:a]+name+base[b:]
    if PRIVATE_DETAIL.fullmatch(text):return "PRIVATE_DETAIL",text
    if DETAIL.fullmatch(text) or ROLE_DETAIL.fullmatch(text) or RETRY.fullmatch(text):
        if not prior or not prior.get("payload") or not prior.get("sources"):return "NO_CONTEXT",text
        return "DETAIL",text
    if REFERENCE.search(text) and not known_subject_spans(text,known_names):
        return "UNSUPPORTED_REFERENCE",text
    return "NEW_TOPIC",text

def remember_turn(key,entry,now=None):
    if key is None:return
    now=time.monotonic() if now is None else now
    TURNS.pop(key,None)
    TURNS[key]=dict(entry,ts=now)
    while len(TURNS)>MAX_TURNS:TURNS.popitem(last=False)

def prior_turn(key,now=None):
    now=time.monotonic() if now is None else now
    for k,v in list(TURNS.items()):
        if now-v["ts"]>TTL:TURNS.pop(k,None)
    return TURNS.get(key)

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
    TURNS.clear()
    # Reuse resident detector in existing team review detail route. Approval
    # stays disabled until append registry and runtime refresh are integrated.
    old.MODELS=dict(detector=rt["detector"],dense=rt["dense"],source=old.source_hashes())
    old.LOCK=LOCK
    emit("V7_FINAL_UI_READY",documents=len(rt["ready"]),hcx=CALL is not None,
        synthetic_admin_only=True,restore=False,multiturn=True,review_read_only=True,db_writes=False)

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

def chat(request,text,conversation_id=None):
    require(RUNTIME is not None,"FINAL_UI_NOT_READY")
    rt=RUNTIME
    with LOCK:
        principal=access(request,rt)
        text=text.strip()
        if not text or len(text)>2000 or old.contains_config_secret(text):
            return old.empty("QUERY_NOT_READY")
        from .business_admin import COOKIE
        from fastapi import HTTPException
        if conversation_id is not None and (not isinstance(conversation_id,str) or not ID.fullmatch(conversation_id)):
            raise HTTPException(400,"대화 식별자를 확인해 주세요.")
        key=(principal,hashlib.sha256(request.cookies.get(COOKIE,"").encode()).hexdigest(),conversation_id) if conversation_id else None
        rt["verify_current"]()
        prior=prior_turn(key)
        mode,effective=resolve_turn(text,prior,tuple(rt["registry"].by_name))
        t=time.perf_counter()
        if mode in ("PRIVATE_DETAIL","NO_CONTEXT","UNSUPPORTED_REFERENCE"):
            msg={"PRIVATE_DETAIL":"현재 미리보기에서는 개인정보 복원을 지원하지 않습니다. 업무 내용은 확인할 수 있습니다.",
                 "NO_CONTEXT":"어떤 고객 또는 업무에 대한 질문인지 먼저 알려주세요.",
                 "UNSUPPORTED_REFERENCE":"어떤 기록을 말씀하시는지 확인할 수 있도록 대상과 궁금한 내용을 조금 더 구체적으로 알려주세요."}[mode]
            response=old.empty("CLARIFY_CONTEXT")
            response.update(answer=msg,conversation_mode=mode,restore_status="PREVIEW_DISABLED")
            return response
        if mode=="DETAIL":
            payload=dict(prior["payload"])
            payload["documents"]=[d for d in payload["documents"] if d["document_id"] in prior["sources"]]
            require(bool(payload["documents"]),"FINAL_TURN_SOURCE_SCOPE")
            if not RETRY.fullmatch(effective):
                payload["question"]="이전 조회 조건: "+payload["question"]+"\n현재 질문: "+effective+"\n현재 질문에만 답하세요."
            aliases=prior["aliases"]
            diag=dict(route="PRIOR_DISPLAYED_EVIDENCE",ce_pairs=0)
        else:
            if key is not None:TURNS.pop(key,None)
            payload,aliases,diag=live.query_packet(effective,rt)
        retrieval=time.perf_counter()-t
        out=live.answer_packet(payload,aliases,CALL)
        answer_time=time.perf_counter()-t-retrieval
        rt["verify_current"]()
        access(request,rt,principal)
        response=render(payload,out,dict(retrieval_seconds=retrieval,answer_seconds=answer_time,total_seconds=time.perf_counter()-t))
        response["conversation_mode"]=mode
        # Store only masked evidence for ordinary turns. Raw base exists in RAM
        # for a pending partial-name repair only; never sent or logged as-is.
        if out["status"]=="CLARIFY_PARTIAL_NAME" and diag.get("partial_subject"):
            remember_turn(key,dict(pending=diag["partial_subject"],base=effective))
        elif out["display_source_ids"] and payload["identity_state"] not in ("AMBIGUOUS_OR_PENDING_NAME","AMBIGUOUS_OR_UNOWNED_ANCHOR","MULTI_SUBJECT","DEFERRED") and not any(d["partial_condition"] for d in payload["documents"] if d["document_id"] in out["display_source_ids"]):
            original=prior["payload"] if mode=="DETAIL" else payload
            # Keep the original topic's displayed evidence scope across DETAIL.
            # A four-document extract or a single-date reply must not permanently
            # erase the other originally selected records. Never add reserve or
            # candidate-only documents, and keep the current output sources separate.
            topic_sources=prior["sources"] if mode=="DETAIL" else frozenset(out["display_source_ids"])
            require(set(out["display_source_ids"])<=set(topic_sources),"TURN_SOURCE_WIDENED")
            remember_turn(key,dict(payload=original,aliases=aliases,sources=topic_sources))
        elif key is not None:
            TURNS.pop(key,None)
        emit("V7_FINAL_UI_ANSWER",route=diag["route"],status=out["status"],
            candidates=len(response["docs"]),display_sources=response["display_source_ids"],
            identity_state=payload["identity_state"],fallback_reason=out.get("reason"),conversation_mode=mode,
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
    names=("가상민","나상민","가상연")
    pending=dict(pending=("상민",0,2),base="상민 고객 심사 결과")
    require(resolve_turn("가상민 고객이야.",pending,names)==("REFINE_NAME","가상민 고객 심사 결과"),"TURN_NAME_REFINEMENT")
    require(resolve_turn("가상연 고객 심사 결과",pending,names)[0]=="NEW_TOPIC","TURN_NEW_SUBJECT")
    prior=dict(payload=p,aliases={"[[P1]]","[[A1]]"},sources={"D"})
    require(resolve_turn("적용일은 언제야?",prior,names)[0]=="DETAIL","TURN_DETAIL")
    require(resolve_turn("담당자는?",prior,names)[0]=="DETAIL","TURN_ROLE")
    require(resolve_turn("그 사람 전화번호도 알려줘",prior,names)[0]=="PRIVATE_DETAIL","TURN_PRIVACY")
    require(resolve_turn("적용일은 언제야?",None,names)[0]=="NO_CONTEXT","TURN_NO_CONTEXT")
    remember_turn(("a","s","c"),prior,now=0)
    require(prior_turn(("b","s","c"),now=1) is None,"TURN_SESSION_SCOPE")
    require(prior_turn(("a","s","c"),now=TTL+1) is None,"TURN_TTL")
    TURNS.clear()
    print("V7_FINAL_UI_SELF_TEST_PASS",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");p.parse_args();self_test()
