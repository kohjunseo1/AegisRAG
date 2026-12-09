"""Opt-in local A187 browser preview of frozen V3 + Safe Final.
Existing authenticated local accounts, ACL-scoped retrieval and optional audited
field restoration. No review writes or production serving. No legacy fallback.
"""
import argparse
import hashlib
import json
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
from .v7_conversation import ID, DETAIL, RETRY, PRIVATE_DETAIL, REFERENCE, STANDALONE, ROLE_DETAIL, identity_sensitive, known_subject_spans
from .v7_ranking import suffix
from .v7_answer_safe_final_lab import ALIAS, TOKEN, hcx_call, require, emit

LOCK=RLock()
RUNTIME=None
RUNTIME_ARGS=None
CALL=None
TURNS=OrderedDict()
TTL=1800
MAX_TURNS=64
MAX_TOPICS=8
MAX_TOPIC_BYTES=1_500_000
MAX_REFINEMENTS=3
REFINE_PREFIX=re.compile(r"^(?:추가\s*조건|검색\s*조건|조회\s*조건)\s*[:：]\s*")
# Bare noun/date/name fragments are accepted only while clarification is pending.
FRAGMENT=re.compile(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 .,_()/~-]{0,79}\Z")
FRAGMENT_QUESTION=re.compile(r"알려|보여|찾아|검색해|조회해|설명해|요약해|추천해|어떻게|왜|누구|뭐야|언제야|얼마야|해줘|해주세요|[?!]")
# Closed follow-up grammar. No arbitrary new name or identifier can be
# concatenated into the prior subject. The prior user/assistant prose is not
# sent to the provider; only masked query and previously displayed sources.
def refine_condition(text,prior,known_names):
    """Bounded local rewrite; never infer identity or carry raw chat history.
    A complete new request starts a new topic unless explicitly marked as
    an additional condition. Every combined query re-enters the full gate.
    """
    if not prior or not prior.get("clarification"):return None
    marked=bool(REFINE_PREFIX.match(text))
    value=REFINE_PREFIX.sub("",text,count=1).strip()
    if not value or not FRAGMENT.fullmatch(value):
        return ("CLARIFY_RESTATE",text) if marked else None
    # A bounded date + document-medium fragment is a record selector, not
    # an instruction to disclose an email address. All other sensitive
    # fragments retain the original fail-closed route.
    dated_medium=bool(re.fullmatch(r"\d{4}년\s*\d{1,2}월\s*\d{1,2}일\s+[가-힣A-Za-z0-9 ]{1,40}\s+이메일",value))
    if dated_medium and identity_sensitive(value.removesuffix("이메일")):dated_medium=False
    if PRIVATE_DETAIL.fullmatch(value) or (identity_sensitive(value) and not dated_medium):
        return "PRIVATE_DETAIL",value
    if DETAIL.fullmatch(value) or ROLE_DETAIL.fullmatch(value) or RETRY.fullmatch(value):
        return "CLARIFY_RESTATE",text
    if FRAGMENT_QUESTION.search(value) or STANDALONE.search(value):
        return ("CLARIFY_RESTATE",text) if marked else None
    if REFERENCE.search(value):
        return ("CLARIFY_RESTATE",text) if marked else None
    base=prior["base"]
    old={n for _,_,n in known_subject_spans(base,known_names)}
    new={n for _,_,n in known_subject_spans(value,known_names)}
    # A different named subject cannot silently replace or be merged with
    # a previously named subject. The existing identity gate remains final.
    if len(new)>1 or (old and new-old):
        return ("CLARIFY_RESTATE",text) if marked else None
    if prior.get("depth",0)>=MAX_REFINEMENTS:
        return "CLARIFY_RESTATE",text
    if value in base:return "CLARIFY_RESTATE",text
    combined=base+"\n추가 조건: "+value
    if len(combined)>2000:return "CLARIFY_RESTATE",text
    return "REFINE_CONDITIONS",combined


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
    refinement=refine_condition(text,prior,known_names)
    if refinement is not None:return refinement
    if DETAIL.fullmatch(text) or ROLE_DETAIL.fullmatch(text) or RETRY.fullmatch(text):
        if not prior or not prior.get("payload") or not prior.get("sources"):return "NO_CONTEXT",text
        return "DETAIL",text
    if REFERENCE.search(text) and not known_subject_spans(text,known_names):
        return "UNSUPPORTED_REFERENCE",text
    return "NEW_TOPIC",text

# Explicit topic references only. No model inference from an unrestricted
# transcript, fuzzy identity match, or concatenation of different subjects.
TOPIC_REF=re.compile(r"^(?:아까\s+|앞서\s+)?(?P<num>처음|첫\s*번째|두\s*번째|세\s*번째|네\s*번째|다섯\s*번째|여섯\s*번째|일곱\s*번째|여덟\s*번째|[1-9][0-9]{0,2}\s*번째)\s*(?:질문|조회|주제)(?:했던|한)?(?:의|에서|에\s*대해|관련(?:해서|하여)?|으로)?\s*[,：:]?\s*(?P<tail>.*)$")
ORDINALS={"처음":1,"첫번째":1,"두번째":2,"세번째":3,"네번째":4,"다섯번째":5,"여섯번째":6,"일곱번째":7,"여덟번째":8}

def conversation_state(key,now=None):
    now=time.monotonic() if now is None else now
    for k,v in list(TURNS.items()):
        if now-v["ts"]>TTL:TURNS.pop(k,None)
    return TURNS.get(key)

def prior_turn(key,now=None):
    s=conversation_state(key,now)
    return s["active"] if s else None

def context_available(key):
    s=conversation_state(key)
    return bool(s and (s["active"] or s["topics"]))

def remember_turn(key,entry,now=None,*,new_topic=False,topic_number=None,access_state=None):
    if key is None:return
    now=time.monotonic() if now is None else now
    s=conversation_state(key,now)
    if s is None or s["access_state"]!=access_state:
        s=dict(ts=now,access_state=access_state,count=0,number=None,active=None,topics={})
    else:s=dict(s,topics=dict(s["topics"]))
    if new_topic or s["number"] is None:
        s["count"]+=1;s["number"]=s["count"]
    elif topic_number is not None:
        require(topic_number in s["topics"],"TURN_ARCHIVE_SCOPE")
        s["number"]=topic_number
    s["active"]=entry
    # Only masked, previously displayed, non-provisional topic evidence.
    # Pending name-repair text is never copied to the archive.
    if entry and entry.get("payload") and entry.get("sources"):
        p=entry["payload"]
        scoped=dict(p,documents=[d for d in p["documents"] if d["document_id"] in entry["sources"]])
        require({d["document_id"] for d in scoped["documents"]}==set(entry["sources"]),"TURN_ARCHIVE_DOC_SCOPE")
        safe=dict(entry,payload=scoped,aliases=set(ALIAS.findall(scoped["question"]))|set(ALIAS.findall(" ".join(d["text"] for d in scoped["documents"]))))
        s["active"]=safe;s["topics"][s["number"]]=safe
    elif s["number"] in s["topics"]:
        # Failed detail must not retain a stale active reference.
        # Archive still contains the previously successful evidence.
        pass
    def size():
        return sum(len(json.dumps(t["payload"],ensure_ascii=False).encode("utf-8")) for t in s["topics"].values())
    while s["topics"] and (len(s["topics"])>MAX_TOPICS or size()>MAX_TOPIC_BYTES):
        oldest=next(iter(s["topics"]))
        if oldest==s["number"]:
            # Never serve a context that exceeded the retention bound.
            s["active"]=None
        s["topics"].pop(oldest)
    s["ts"]=now
    TURNS.pop(key,None);TURNS[key]=s
    while len(TURNS)>MAX_TURNS:TURNS.popitem(last=False)

def resolve_topic(text,s,known_names):
    prior=s["active"] if s else None
    m=TOPIC_REF.fullmatch(text)
    if m:
        n=re.sub(r"\s+","",m["num"])
        number=ORDINALS.get(n)
        if number is None:number=int(n.removesuffix("번째"))
        effective=m["tail"].strip()
        # Do not pass free-form historical references to the provider.
        previous=s["topics"].get(number) if s else None
        if PRIVATE_DETAIL.fullmatch(effective):return "PRIVATE_DETAIL",effective,previous,number if previous else None
        if previous is None:return "NO_CONTEXT",effective,None,None
        if DETAIL.fullmatch(effective) or ROLE_DETAIL.fullmatch(effective) or RETRY.fullmatch(effective):
            return "DETAIL",effective,previous,number
        return "UNSUPPORTED_REFERENCE",effective,None,None
    mode,effective=resolve_turn(text,prior,known_names)
    return mode,effective,prior,None

LABELS={"person":"인물","phone_number":"전화번호","email":"이메일",
        "address":"주소","resident_registration_number":"주민등록번호",
        "account_number":"계좌번호","card_number":"카드번호"}
def preload():
    global RUNTIME,CALL,RUNTIME_ARGS
    target_guard()
    from . import config
    require(os.getenv("AEGIS_V7_SYNTHETIC_UI")=="1" and os.getenv("AEGIS_V7_FINAL_UI")=="1"
            and os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1","FINAL_PREVIEW_FLAGS")
    a=SimpleNamespace(threads=int(os.getenv("AEGIS_V7_THREADS","4")),batch=4,model_dir=None,
        snapshot=Path.home()/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json",
        documents=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl",
        embedding_cache=Path.home()/"aegis_private_audit/e2e_runtime/embedding_cache")
    require(1<=a.threads<=8,"FINAL_PREVIEW_THREADS")
    os.umask(0o077)
    a.rebuild_db=config.V7_REBUILD_E2E
    if config.V7_HOLDOUT2:
        h2run="improved_v1" if config.V7_HOLDOUT2_FINAL else "baseline_v2"
        a.documents=Path.home()/"aegis_private_audit"/"holdout2"/h2run/"holdout2_public.jsonl"
        require(os.getenv("AEGIS_V7_AUTO_REVIEW")!="1","H2_UI_NO_AUTO_REVIEW")
        if os.getenv("AEGIS_V7_HOLDOUT2_MANUAL_REVIEW")=="1":
            require(config.V7_HOLDOUT2_FINAL and os.getenv("AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO")=="1" and os.getenv("AEGIS_V7_REBUILD_REVIEW")=="1" and os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1","H2_MANUAL_REVIEW_FLAGS")
        if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")=="1" or os.getenv("AEGIS_V7_FINAL_SEND_SYNTHETIC")=="1":
            require(config.V7_HOLDOUT2_FINAL and os.getenv("AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO")=="1","H2_EXPLICIT_SYNTHETIC_DEMO_REQUIRED")
        # Same authenticated ACL, source bindings, restoration logging and
        # masked provider packet checks as the existing 5546 preview.
    from .v7_team_paths import configure_paths
    configure_paths(a)
    if config.V7_HOLDOUT2:require(a.documents.is_file(),"H2_UI_SOURCE_MISSING")
    rt=live.load_runtime(a)
    balanced=os.getenv("AEGIS_V7_ANSWER_BALANCED")=="1"
    v4_enabled=os.getenv("AEGIS_V7_ANSWER_V4")=="1"
    v3_enabled=os.getenv("AEGIS_V7_ANSWER_V3")=="1"
    require(sum((balanced,v4_enabled,v3_enabled,os.getenv("AEGIS_V7_ANSWER_V2")=="1"))<=1,"CHOOSE_ANSWER_POLICY")
    if balanced or v4_enabled or v3_enabled or os.getenv("AEGIS_V7_ANSWER_V2")=="1":
        if balanced:from . import v7_answer_balanced as answer_module
        elif v4_enabled:from . import v7_answer_v4 as answer_module
        elif v3_enabled:from . import v7_answer_v3 as answer_module
        else:from . import v7_answer_v2 as answer_module
        require(a.rebuild_db,"ANSWER_EXPERIMENT_ISOLATED_ONLY");answer_module.self_test()
    rt["name_k_override"]=4 if os.getenv("AEGIS_V7_NAME_CE4")=="1" else None
    rt["relevance_gate"]=os.getenv("AEGIS_V7_RELEVANCE_GATE")=="1"
    RUNTIME_ARGS=a
    # Admin full scope is explicit synthetic preview only. Staff use live ACL.
    # No migration credentials are accepted from an HTTP request.
    if os.getenv("AEGIS_V7_FINAL_SEND_SYNTHETIC")=="1":
        import requests
        session=requests.Session();session.trust_env=False
        env=rt["env"]
        key=next((env.get(k) for k in ("LLM_API_KEY","CLOVA_STUDIO_API_KEY","CLOVA_API_KEY","HCX_API_KEY") if env.get(k)),None)
        require(key and env.get("LLM_MODEL","HCX-007").upper()=="HCX-007","HCX_CONFIG")
        def call(payload,*,review_draft=None):
            require(not old.contains_config_secret(str(payload)),"FINAL_SECRET_GUARD")
            if balanced or v4_enabled or v3_enabled:
                if balanced:from . import v7_answer_balanced as v3
                elif v4_enabled:from . import v7_answer_v4 as v3
                else:from . import v7_answer_v3 as v3
                from .v7_answer_safe_final_lab import call_with_backoff
                if review_draft is not None:
                    require(balanced and os.getenv("AEGIS_V7_ANSWER_VERIFY")=="1","ANSWER_REVIEW_FLAGS")
                    prompt=v3.prompt_for(payload,review=True);wire=v3.review_packet(payload,review_draft)
                else:
                    prompt=v3.prompt_for(payload) if balanced else v3.PROMPT
                    wire=v3.packet(payload)
                schema=v3.schema_for(payload) if balanced else v3.SCHEMA
                obj,info=call_with_backoff(lambda:hcx_call(session,key,payload,prompt=prompt,schema=schema,packet=wire,max_tokens=2048),
                    retries=1,base=8,max_wait=45,notify=lambda n,w,i:emit("V7_HCX_BACKOFF",attempt=n,wait_seconds=w))
            elif os.getenv("AEGIS_V7_ANSWER_V2")=="1":
                from . import v7_answer_v2 as v2
                obj,info=hcx_call(session,key,payload,prompt=v2.PROMPT,schema=v2.SCHEMA,packet=v2.packet(payload),max_tokens=4096)
            else:obj,info=hcx_call(session,key,payload)
            # The provider must use aliases, never generate raw personal data.
            # Inspect only factual free text; document-list prose is discarded.
            if isinstance(obj,dict) and obj.get("kind")=="FACTS" and isinstance(obj.get("answer"),str):
                from .v7_answer_replay import inspect_scan
                probe=ALIAS.sub(lambda m:" "*len(m.group()),obj["answer"])
                try:clean,_,report=inspect_scan(probe,rt["detector"])
                except Exception:
                    clean=False;report=dict(reason="SCAN_FAILED")
                emit("V7_FINAL_HCX_OUTPUT_SCAN",clean=clean,reason=report["reason"],raw_output_logged=False)
                if not clean:obj=None;info=dict(info,error="OUTPUT_PII_GUARD")
            emit("V7_FINAL_HCX_RESULT",ok=obj is not None,seconds=info.get("seconds"),
                 error=info.get("error"),provider_code=info.get("provider_code"))
            return obj,info
        CALL=call
    else:CALL=None
    RUNTIME=rt
    TURNS.clear()
    # Reuse resident detector in existing team review detail route. Explicit
    # opt-in is required for transactional review append.
    old.MODELS=dict(detector=rt["detector"],dense=rt["dense"],source=dict(rt["ready"]) if a.rebuild_db else old.source_hashes())
    old.LOCK=LOCK
    emit("V7_FINAL_UI_READY",documents=len(rt["ready"]),hcx=CALL is not None,
        db=config.DB_NAME,name_ce4=rt["name_k_override"]==4,relevance_gate=rt["relevance_gate"],
        synthetic_admin_only=False,restore=os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")=="1",multiturn=True,review_read_only=not(os.getenv("AEGIS_V7_HOLDOUT2_MANUAL_REVIEW")=="1" or (config.V7_TEAM_STAGING and os.getenv("AEGIS_V7_TEAM_STAGE_MANUAL_REVIEW")=="1") or ((a.rebuild_db or os.getenv("AEGIS_V7_REVIEW_APPEND")=="1") and os.getenv("AEGIS_V7_AUTO_REVIEW")=="1")),db_writes=False)

def refresh_runtime():
    """Reload only committed READY additions; keep resident neural models.
    If validation fails, no stale runtime is served. Other drift fails closed.
    """
    global RUNTIME
    from . import config
    with LOCK:
        require(RUNTIME is not None,"FINAL_UI_NOT_READY")
        if not config.V7_REBUILD_E2E:return RUNTIME
        root=RUNTIME
        with root["connect"]() as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            root["guard"](cur)
            cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
            ready=dict(cur.fetchall())
        if ready==root["ready"]:return root
        require(all(ready.get(d)==h for d,h in root["ready"].items()),"REBUILD_REFRESH_NON_APPEND_DRIFT")
        t=time.perf_counter()
        fresh=live.load_runtime(RUNTIME_ARGS,resident=root)
        require(all(fresh["ready"].get(d)==h for d,h in root["ready"].items()),"REBUILD_REFRESH_SCOPE_DRIFT")
        require([r for r in fresh["rows"] if r[1] in root["allowed"]]==root["rows"],"REBUILD_REFRESH_OLD_CHUNK_DRIFT")
        require(all(fresh["mapping"].get(k)==v for k,v in root["mapping"].items()),"REBUILD_REFRESH_OLD_MAPPING_DRIFT")
        fresh["name_k_override"]=root.get("name_k_override")
        fresh["relevance_gate"]=root.get("relevance_gate",False)
        fresh["verify_current"]()
        RUNTIME=fresh;old.MODELS["source"]=dict(fresh["ready"]);TURNS.clear()
        emit("V7_FINAL_RUNTIME_REFRESH",old_ready=len(root["ready"]),ready=len(fresh["ready"]),
             model_reloads=0,corpus_embedding_inference=0,seconds=round(time.perf_counter()-t,4))
        return fresh


def access(request,rt,principal=None,*,details=False):
    from fastapi import HTTPException
    from .business_admin import chat_access,restore_of
    from .v7_acl_runtime import ready_scope,eligible_scope
    from .db import rag_conn
    target_guard()
    if request.client is None or request.client.host not in ("127.0.0.1","::1"):
        raise HTTPException(403,"로컬 테스트 전용입니다.")
    user,ids=chat_access(request)
    admin=synthetic_admin_enabled(user)
    if principal is not None and user["user_id"]!=principal:
        raise HTTPException(403,"로그인 세션이 변경되었습니다.")
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==rt["ready"],"FINAL_UI_SCOPE_DRIFT")
        allowed=ready_scope(cur,user,set(rt["ready"]) if admin else set(ids),synthetic_admin=admin)
    from .restore import PARTIAL_ONLY
    from .v7_restore import KINDS
    levels={k:"FULL" for k in KINDS.values()} if admin else restore_of(user)
    state=dict(user_id=user["user_id"],allowed=frozenset(allowed),admin=admin,
        policy=(admin,eligible_scope(user),user.get("team_id"),user.get("position_code"),tuple(sorted(levels.items()))),levels=levels)
    return state if details else user["user_id"]

def render(payload,out,timing,*,local_bindings=None):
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
            if local_bindings is not None:
                local_bindings[a]=(did,bindings[a][1].split("(",1)[0],label)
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
        restored={},document_restored={},restored_documents=[],restore_authorized=False,answer_restore_authorized=False,answer_authorized=False,
        restore_status="PREVIEW_DISABLED",conversation_mode="INDEPENDENT",timing=timing)

def restoration_plan(rt,payload,out,bindings,levels,*,document_view=False,admin_full=False):
    """Document display follows ACL and per-field policy independently.
    Answer aliases still require nonprovisional evidence and identity checks.
    Both maps preserve the exact source occurrence; never infer a token from ER."""
    from .v7_restore import KINDS
    from .restore import PARTIAL_ONLY,partial
    released={};tokens=set();docs=set()
    if not document_view and out.get("suppress_answer_restore"):return released,tokens,docs
    evidence=set(out["display_source_ids"])
    record_display=False
    if not document_view and payload["identity_state"]=="AMBIGUOUS_OR_PENDING_NAME":
        from .v7_answer_balanced import record_scoped_display_allowed
        cited=set(out.get("source_ids",[]))
        selected=[d for d in payload["documents"] if d["document_id"] in cited]
        # Only validated source aliases, never candidate-only documents,
        # excerpt-only results, or a guessed query-to-person binding.
        record_display=(out.get("status")=="CITED_TEXT_UNVERIFIED"
                        and len(cited)==1 and evidence==cited
                        and bool(out.get("answer_restore_aliases"))
                        and record_scoped_display_allowed(payload,selected))
    for d in payload["documents"]:
        did=d["document_id"]
        require(did in rt["allowed"],"RESTORE_DOC_SCOPE")
        if not document_view and (did not in evidence or d["partial_condition"]):continue
        masked=rt["corpus"].text[did]
        aa=ALIAS.findall(d["text"]);tt=TOKEN.findall(masked)
        require(len(aa)==len(tt) and len(set(aa))==len(aa),"RESTORE_OCCURRENCE_COUNT")
        source=dict(zip(aa,tt))
        require(ALIAS.sub(lambda m:source[m.group()],d["text"])==masked,"RESTORE_OCCURRENCE_TEXT")
        # Document text is an independently authorized record, not a claim
        # that every displayed record belongs to the requested person.
        if not document_view and payload["identity_state"] in ("AMBIGUOUS_OR_PENDING_NAME","AMBIGUOUS_OR_UNOWNED_ANCHOR","MULTI_SUBJECT","DEFERRED") and not record_display:
            continue
        for alias,token in source.items():
            if not document_view and "answer_restore_aliases" in out and alias not in out["answer_restore_aliases"]:continue
            doc,display,label=bindings[alias]
            require(doc==did and token in rt["mapping"] and rt["mapping"][token][0]==label,"RESTORE_BINDING_DRIFT")
            kind=KINDS[label];level=levels.get(kind,"NONE")
            if kind in PARTIAL_ONLY and level=="FULL" and not admin_full:level="PARTIAL"
            if level not in ("FULL","PARTIAL"):continue
            value=rt["mapping"][token][1]
            shown=value if level=="FULL" else partial(kind,value,value)
            if not shown:continue
            released[display]=dict(kind=kind,level=level,value=shown)
            tokens.add(token);docs.add(did)
    return released,tokens,docs

def restore_final(request,root,rt,state,payload,out,bindings,response):
    if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")!="1":return
    from .business_admin import connection,current,LOCK_ID
    from psycopg.types.json import Jsonb
    from fastapi import HTTPException
    try:
        with connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            now=access(request,root,state["user_id"],details=True)
            if now!=state:raise HTTPException(409,"접근 권한이 변경되었습니다. 다시 질문해 주세요.")
            root["verify_current"]()
            released,answer_tokens,answer_docs=restoration_plan(rt,payload,out,bindings,now["levels"],admin_full=now["admin"])
            doc_released,doc_tokens,doc_docs=restoration_plan(rt,payload,out,bindings,now["levels"],document_view=True,admin_full=now["admin"])
            require(all(doc_released.get(k)==v for k,v in released.items()),"RESTORE_VIEW_BINDING_DRIFT")
            tokens=answer_tokens|doc_tokens;docs=answer_docs|doc_docs
            if not doc_released:
                response["restore_status"]="NOT_PERMITTED_OR_NO_ELIGIBLE_DOCUMENT";return
            levels={v["kind"]:v["level"] for v in doc_released.values()}
            conn.execute("""INSERT INTO auth.restore_log
                (user_id,team_id,position_code,doc_ids,tokens,levels)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (now["user_id"],now["policy"][2],now["policy"][3],sorted(docs),sorted(tokens),Jsonb(levels)))
        response.update(restored=released,document_restored=doc_released,restored_documents=sorted(doc_docs),restore_authorized=True,answer_restore_authorized=bool(released),
            restore_status="RESTORED",_history_restore_audit=dict(docs=sorted(docs),tokens=sorted(tokens),levels=levels))
    except HTTPException:raise
    except Exception as e:
        emit("V7_FINAL_RESTORE_FAILED",error=type(e).__name__)
        response.update(restored={},document_restored={},restored_documents=[],restore_authorized=False,answer_restore_authorized=False,restore_status="RESTORE_NOT_RELEASED")

def private_record_plan(prior,kind):
    """Only a single previously cited record and an unambiguous local subject.
    A pronoun in a multi-person record cannot establish a private owner.
    No cross-document inheritance and no raw values are used here.
    """
    from .v7_restore import KINDS
    if not prior or not prior.get("payload") or len(prior.get("sources",()))!=1:return "UNRESOLVED",None
    p=prior["payload"]
    ds=[d for d in p["documents"] if d["document_id"] in prior["sources"]]
    if len(ds)!=1 or ds[0].get("partial_condition"):return "UNRESOLVED",None
    d=ds[0]
    groups=d["local_person_groups"]
    people={m for g in groups for m in g["mentions"]}
    if kind=="person":
        if not people:return "MISSING",None
        if len(groups)!=1 or len(people)!=1:return "UNRESOLVED",None
        alias=next(iter(people))
    else:
        attrs=[a for a in d["attributes"] if KINDS.get(a["label"])==kind]
        if not attrs:return "MISSING",None
        if len(groups)!=1 or groups[0].get("state")!="ER_HYPOTHESIS":return "UNRESOLVED",None
        # Do not use an unowned or competing attribute as a personal fact.
        if len(attrs)!=1:return "UNRESOLVED",None
        attr=attrs[0];owners=set(attr.get("owner_mentions",[]))
        if not owners or not owners<=people or attr.get("ownership")!="LOCAL_HYPOTHESIS":return "UNRESOLVED",None
        alias=attr["alias"]
    if alias not in ALIAS.findall(d["text"]):return "UNRESOLVED",None
    if p.get("identity_state") not in ("NO_SUBJECT_CONDITION","NAME_ONLY_HYPOTHESIS","EXACT_ANCHOR","OWNER_ANCHORED_HYPOTHESIS"):
        from .v7_answer_balanced import record_scoped_display_allowed
        if not record_scoped_display_allowed(p,ds):return "UNRESOLVED",None
    label=next(k for k,v in KINDS.items() if v==kind)
    return "FOUND",dict(kind="ANSWER",answer="해당 문서에 기록된 "+LABELS[label]+" 정보는 "+alias+"입니다.",source_ids=[d["document_id"]])


def chat(request,text,conversation_id=None):
    with LOCK:
        require(RUNTIME is not None,"FINAL_UI_NOT_READY")
        root=refresh_runtime()
        state=access(request,root,details=True)
        principal=state["user_id"]
        if not state["allowed"]:return old.empty("NO_RETRIEVAL")
        rt=live.scoped_runtime(root,state["allowed"])
        text=text.strip()
        if not text or len(text)>2000 or old.contains_config_secret(text):
            return old.empty("QUERY_NOT_READY")
        from .business_admin import COOKIE
        from fastapi import HTTPException
        if conversation_id is not None and (not isinstance(conversation_id,str) or not ID.fullmatch(conversation_id)):
            raise HTTPException(400,"대화 식별자를 확인해 주세요.")
        key=(principal,hashlib.sha256(request.cookies.get(COOKIE,"").encode()).hexdigest(),conversation_id) if conversation_id else None
        rt["verify_current"]()
        memory=conversation_state(key)
        if memory and memory["access_state"]!=state:
            TURNS.pop(key,None);memory=None
        balanced=os.getenv("AEGIS_V7_ANSWER_BALANCED")=="1"
        v4_enabled=os.getenv("AEGIS_V7_ANSWER_V4")=="1"
        v3_enabled=os.getenv("AEGIS_V7_ANSWER_V3")=="1"
        v2_enabled=balanced or v4_enabled or v3_enabled or os.getenv("AEGIS_V7_ANSWER_V2")=="1"
        if v2_enabled:
            if balanced:from . import v7_answer_balanced as v2
            elif v4_enabled:from . import v7_answer_v4 as v2
            elif v3_enabled:from . import v7_answer_v3 as v2
            else:from . import v7_answer_v2 as v2
            greeting=v2.social(text)
            if greeting:
                response=old.empty("SOCIAL")
                response.update(answer=greeting,conversation_mode="SOCIAL",restore_status="PREVIEW_DISABLED",answer_diagnostics=dict(policy=v2.POLICY,route="SOCIAL",provider_attempts=[],retrieval_candidates=0))
                return response
        dialogue_v2=balanced and os.getenv("AEGIS_V7_DIALOGUE_V2")=="1"
        comparison=None;comparison_payload=None
        if dialogue_v2:
            from .v7_dialogue_v2 import comparison_request,build_comparison
            comparison=comparison_request(text,memory)
        if comparison is not None:
            comparison_payload=build_comparison(memory,comparison,state["allowed"],focus="비교" if "비교" in text else "종합") if comparison else None
            mode,effective,prior,topic_number="COMBINE" if comparison_payload else "COMBINE_UNAVAILABLE",text,None,None
        else:mode,effective,prior,topic_number=resolve_topic(text,memory,tuple(rt["corpus"].names))
        t=time.perf_counter()
        private_obj=None;private_result=None
        if dialogue_v2 and mode=="PRIVATE_DETAIL":
            from .v7_conversation import private_detail_kind
            kind=private_detail_kind(effective)
            if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")=="1" and state["levels"].get(kind,"NONE") in ("PARTIAL","FULL"):
                private_result,private_obj=private_record_plan(prior,kind)
                if private_result=="FOUND":mode="DETAIL"
        if mode in ("PRIVATE_DETAIL","NO_CONTEXT","UNSUPPORTED_REFERENCE","CLARIFY_RESTATE","COMBINE_UNAVAILABLE"):
            from .v7_conversation import private_detail_kind
            kind=private_detail_kind(effective)
            permitted=os.getenv("AEGIS_V7_SYNTHETIC_RESTORE")=="1" and state["levels"].get(kind,"NONE") in ("PARTIAL","FULL")
            privacy_msg=("후속 질문만으로 개인정보의 소유 관계를 확정하기 어렵습니다. 앞서 조회한 문서에서 확인해 주세요." if permitted else "현재 계정 또는 조회 모드에서는 요청하신 개인정보를 제공할 수 없습니다.")
            if permitted and private_result=="MISSING":privacy_msg="앞서 조회한 문서에서 요청하신 개인정보를 확인하지 못했습니다."
            msg={"PRIVATE_DETAIL":privacy_msg,
                 "NO_CONTEXT":"어떤 고객 또는 업무에 대한 질문인지 먼저 알려주세요.",
                 "COMBINE_UNAVAILABLE":"비교할 조회 기록이 없거나 안전한 비교 범위를 초과했습니다. 서로 다른 조회 기록 두세 건을 먼저 확인한 뒤 다시 비교해 주세요.",
                 "UNSUPPORTED_REFERENCE":"어떤 기록을 말씀하시는지 확인할 수 있도록 대상과 궁금한 내용을 조금 더 구체적으로 알려주세요.",
                 "CLARIFY_RESTATE":"조회할 대상과 업무 또는 문서 유형을 포함해 질문을 조금 더 구체적으로 다시 알려주세요."}[mode]
            response=old.empty("NO_RELEVANT_EVIDENCE" if mode=="PRIVATE_DETAIL" and private_result=="MISSING" else "CLARIFY_CONTEXT")
            response.update(answer=msg,conversation_mode=mode,restore_status="PREVIEW_DISABLED")
            # Only an initial context-free detail request is eligible for
            # target clarification; never attach missing historical topics.
            if mode=="NO_CONTEXT" and not TOPIC_REF.fullmatch(text) and (DETAIL.fullmatch(text) or ROLE_DETAIL.fullmatch(text)):
                remember_turn(key,dict(clarification=True,base=text,depth=0,access_state=state),new_topic=True,access_state=state)
            return response
        if mode=="COMBINE":
            payload,aliases=comparison_payload
            diag=dict(route="PRIOR_DISPLAYED_COMPARISON",ce_pairs=0)
        elif mode=="DETAIL":
            payload=dict(prior["payload"])
            payload["documents"]=[d for d in payload["documents"] if d["document_id"] in prior["sources"]]
            require(bool(payload["documents"]),"FINAL_TURN_SOURCE_SCOPE")
            if not RETRY.fullmatch(effective):
                payload["question"]="이전 조회 조건: "+payload["question"]+"\n현재 질문: "+effective+"\n현재 질문에만 답하세요."
            aliases=prior["aliases"]
            diag=dict(route="PRIOR_DISPLAYED_EVIDENCE",ce_pairs=0)
        else:
            payload,aliases,diag=live.query_packet(effective,rt)
            if dialogue_v2 and mode=="REFINE_CONDITIONS" and payload["identity_state"]=="AMBIGUOUS_OR_PENDING_NAME":
                # This is a record-scoped answer, not a global identity upgrade.
                payload["record_scope"]=True
                diag["record_scope_reason"]="FOLLOWUP_CONDITIONS"
            elif dialogue_v2 and mode=="NEW_TOPIC" and payload["identity_state"]=="AMBIGUOUS_OR_PENDING_NAME":
                from .v7_record_scope import dated_record_scope
                subjects={n for _,_,n in known_subject_spans(effective,tuple(rt["corpus"].names))}
                narrowed=dated_record_scope(payload,subjects,rt["corpus"],rt["allowed"],
                    record_allowed=v2.record_scoped_display_allowed,project_documents=v2.project_documents)
                if narrowed is not None:
                    payload=narrowed
                    diag["record_scope_reason"]="EXACT_VISIBLE_DATE"
        retrieval=time.perf_counter()-t
        provider_trace=[]
        def measured_call(p,*,review_draft=None):
            obj,info=CALL(p,review_draft=review_draft)
            for attempt in info.get("http_attempt_details",[info]):
                provider_trace.append(dict(stage="review" if review_draft is not None else "generation",ok=not bool(attempt.get("error")),seconds=attempt.get("seconds"),error=attempt.get("error"),finish_reason=attempt.get("finish_reason"),rate_headers=attempt.get("rate_headers",{}),retry_after_seconds=attempt.get("retry_after_seconds"),provider_code=attempt.get("provider_code")))
            return obj,info
        if private_obj is not None:
            # The exact source alias still passes the normal masked-answer
            # validation and fresh audited ACL release; no provider call.
            try:
                out=live.normalize_display(payload,v2.validate(private_obj,payload,rt["detector"]))
            except RuntimeError:
                out=live.normalize_display(payload,v2.empty("NO_RELEVANT_EVIDENCE",
                    "앞서 조회한 문서에서 요청하신 정보를 안전하게 확인하지 못했습니다.","PRIVATE_SOURCE_VALIDATION","NO_EVIDENCE"))
        elif balanced:
            reviewer=(lambda p,d:measured_call(p,review_draft=d)) if CALL is not None and os.getenv("AEGIS_V7_ANSWER_VERIFY")=="1" else None
            out=v2.run(payload,aliases,measured_call if CALL is not None else None,rt["detector"],review=reviewer,repair_only=os.getenv("AEGIS_V7_ANSWER_REPAIR_ONLY")=="1")
        elif v2_enabled:
            from .v7_answer_replay import inspect_scan
            def output_scan(text):
                clean,_,report=inspect_scan(text,rt["detector"])
                emit("V7_FINAL_HCX_OUTPUT_SCAN",clean=clean,reason=report["reason"],typed_labels=report.get("typed_labels",{}),review_labels=report.get("review_labels",{}),masks=report.get("masks"),unmapped=report.get("unmapped"),raw_output_logged=False)
                return clean
            out=v2.run(payload,aliases,measured_call if CALL is not None else None,output_scan)
        else:out=live.answer_packet(payload,aliases,measured_call if CALL is not None else None)
        # Preserve the existing conservative identity/evidence policies. A
        # clarification never authorizes a factual claim or extra restoration.
        # Provider/network failures and out-of-domain requests are not treated
        # as clarification. Model-supplied prose is not stored as a query.
        clarify=(mode!="DETAIL" and payload["identity_state"]!="AMBIGUOUS_PARTIAL_NAME"
                 and (out.get("reason") in ("MODEL_CLARIFICATION","IDENTITY_ATTRIBUTION_UNCERTAIN")
                      or (payload["documents"] and all(d["partial_condition"] for d in payload["documents"])
                          and out.get("status")!="CITED_TEXT_UNVERIFIED")))
        retrieval_ids=[d["document_id"] for d in payload["documents"]]
        if v2_enabled:
            clarify=mode!="DETAIL" and out.get("reason")=="MODEL_CLARIFICATION" and payload["identity_state"]!="AMBIGUOUS_PARTIAL_NAME"
            # Only displayed source records may enter rendering or restoration.
            payload=dict(payload,documents=[d for d in payload["documents"] if d["document_id"] in out["display_source_ids"]])
        elif clarify:
            from .v7_answer_safe_final_lab import guidance
            message=guidance(payload,"MODEL_CLARIFICATION")
            # Do not expose candidate documents or grant restoration when
            # the requested conditions cannot yet be established.
            payload=dict(payload,documents=[])
            out=live.normalize_display(payload,dict(answer=message,source_ids=[],used_document_ids=[],
                status="CLARIFY_CONDITIONS",reason="CONDITIONS_UNRESOLVED",restore_authorized=False))
        answer_time=time.perf_counter()-t-retrieval
        rt["verify_current"]()
        from fastapi import HTTPException
        if access(request,root,principal,details=True)!=state:
            raise HTTPException(409,"접근 권한이 변경되었습니다. 다시 질문해 주세요.")
        bindings={}
        response=render(payload,out,dict(retrieval_seconds=retrieval,answer_seconds=answer_time,total_seconds=time.perf_counter()-t),local_bindings=bindings)
        restore_final(request,root,rt,state,payload,out,bindings,response)
        response["conversation_mode"]=mode
        # Local synthetic evaluation metadata; never include raw provider text.
        response["answer_diagnostics"]=dict(policy=v2.POLICY if v2_enabled else "baseline",verification_enabled=bool(balanced and os.getenv("AEGIS_V7_ANSWER_VERIFY")=="1"),repair_only=bool(balanced and os.getenv("AEGIS_V7_ANSWER_VERIFY")=="1" and os.getenv("AEGIS_V7_ANSWER_REPAIR_ONLY")=="1"),evidence_lines=out.get("evidence_lines",[]),model_shape=out.get("model_shape",{}),output_redacted=out.get("output_redacted",False),output_scan_reports=out.get("output_scan_reports",[]),retrieval_ids=retrieval_ids,route=diag["route"],identity_state=payload["identity_state"],
            reason=out.get("reason"),provider_attempts=provider_trace,ce_pairs=diag.get("ce_pairs",0),competing_groups=payload.get("competing_groups"),record_scope=bool(payload.get("record_scope")),record_scope_reason=diag.get("record_scope_reason"),comparison_topics=comparison if mode=="COMBINE" else None,
            retrieval_candidates=diag.get("candidate_count"),source_entailment_verified=False,
            relevance_signals=diag.get("relevance_signals",{}),relevance_rejected=diag.get("relevance_rejected",False),
            query_gate_reason=diag.get("query_gate_reason"),query_gate_detail=diag.get("query_gate_detail"),
            selected_ids=diag.get("selected_ids",[]),phase_seconds=diag.get("phase_seconds",{}))
        # Store only masked evidence for ordinary turns. Raw base exists in RAM
        # for a pending partial-name repair only; never sent or logged as-is.
        if out["status"]=="CLARIFY_PARTIAL_NAME" and diag.get("partial_subject"):
            remember_turn(key,dict(pending=diag["partial_subject"],base=effective,access_state=state),new_topic=mode=="NEW_TOPIC",access_state=state)
        elif clarify:
            depth=(prior.get("depth",0)+1) if mode=="REFINE_CONDITIONS" and prior else 0
            remember_turn(key,dict(clarification=True,base=effective,depth=depth,access_state=state),
                new_topic=mode=="NEW_TOPIC",access_state=state)
        elif mode=="COMBINE":
            # A comparison does not become a new identity topic or overwrite
            # either original archive. Subsequent references remain explicit.
            pass
        elif out["display_source_ids"] and (payload["identity_state"] not in ("AMBIGUOUS_OR_PENDING_NAME","AMBIGUOUS_OR_UNOWNED_ANCHOR","MULTI_SUBJECT","DEFERRED") or (dialogue_v2 and payload.get("record_scope") and len(out["display_source_ids"])==1)) and not any(d["partial_condition"] for d in payload["documents"] if d["document_id"] in out["display_source_ids"]):
            original=prior["payload"] if mode=="DETAIL" else payload
            # Keep the original topic's displayed evidence scope across DETAIL.
            # A four-document extract or a single-date reply must not permanently
            # erase the other originally selected records. Never add reserve or
            # candidate-only documents, and keep the current output sources separate.
            topic_sources=prior["sources"] if mode=="DETAIL" else frozenset(out["display_source_ids"])
            require(set(out["display_source_ids"])<=set(topic_sources),"TURN_SOURCE_WIDENED")
            remember_turn(key,dict(payload=original,aliases=aliases,sources=topic_sources,access_state=state),
                new_topic=mode=="NEW_TOPIC",topic_number=topic_number,access_state=state)
        elif mode=="DETAIL" and prior and prior.get("sources") and out["status"] in ("NO_RELEVANT_EVIDENCE","CLARIFY_CONDITIONS","ANSWER_UNAVAILABLE","OUT_OF_SCOPE"):
            # A failed follow-up is not a new topic. Preserve only the already
            # authorized prior evidence; do not archive failed/candidate docs.
            pass
        else:
            remember_turn(key,None,new_topic=mode=="NEW_TOPIC",topic_number=topic_number,access_state=state)
        emit("V7_FINAL_UI_ANSWER",route=diag["route"],status=out["status"],
            candidates=len(response["docs"]),display_sources=response["display_source_ids"],
            identity_state=payload["identity_state"],fallback_reason=out.get("reason"),conversation_mode=mode,
            answer_kind=out.get("kind"),ce_pairs=diag.get("ce_pairs",0),topic_recalled=topic_number is not None,topic_number=topic_number,
            retrieval_seconds=round(retrieval,3),answer_seconds=round(answer_time,3),
            total_seconds=round(response["timing"]["total_seconds"],3),restore=response["restore_authorized"],allowed_documents=len(state["allowed"]),restored_count=len(response["restored"]))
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
    require(resolve_turn("그 문서의 내용을 요약해 주세요.",prior,names)[0]=="DETAIL","TURN_SUMMARY_DETAIL")
    require(resolve_turn("그 문서의 내용을 요약해 주세요.",None,names)[0]=="NO_CONTEXT","TURN_SUMMARY_NO_CONTEXT")
    require(resolve_turn("담당자는?",prior,names)[0]=="DETAIL","TURN_ROLE")
    require(resolve_turn("담당자는 누구였어?",prior,names)[0]=="DETAIL","TURN_ROLE_PAST")
    require(resolve_turn("해당 문서의 승인자는 누구였나요?",prior,names)[0]=="DETAIL","TURN_ROLE_EXPLICIT")
    require(resolve_turn("담당자는 누구였어?",None,names)[0]=="NO_CONTEXT","TURN_ROLE_NO_CONTEXT")
    require(resolve_turn("그 사람 전화번호도 알려줘",prior,names)[0]=="PRIVATE_DETAIL","TURN_PRIVACY")
    require(resolve_turn("적용일은 언제야?",None,names)[0]=="NO_CONTEXT","TURN_NO_CONTEXT")
    cp=dict(clarification=True,base="처리 결과는?",depth=0)
    mode,combined=resolve_turn("가상민 고객",cp,names)
    require(mode=="REFINE_CONDITIONS" and combined=="처리 결과는?\n추가 조건: 가상민 고객","TURN_CONDITION_REFINE")
    cp=dict(cp,base=combined,depth=1)
    require(resolve_turn("카드 이용한도 심사",cp,names)==("REFINE_CONDITIONS",combined+"\n추가 조건: 카드 이용한도 심사"),"TURN_CONDITION_ACCUMULATE")
    require(resolve_turn("추가 조건: 가상연 고객",cp,names)[0]=="CLARIFY_RESTATE","TURN_CONDITION_SUBJECT_CHANGE")
    require(resolve_turn("추가 조건: 전화번호",cp,names)[0]=="PRIVATE_DETAIL","TURN_CONDITION_PRIVATE")
    require(resolve_turn("추가 조건: 2025년 3월 7일 업무 확인 이메일",cp,names)[0]=="REFINE_CONDITIONS","TURN_DOCUMENT_MEDIUM")
    require(resolve_turn("추가 조건: 2025년 3월 7일 연락처 이메일",cp,names)[0]=="PRIVATE_DETAIL","TURN_DOCUMENT_MEDIUM_PRIVATE")
    require(resolve_turn("출장 결과 보고 내용 알려줘",cp,names)[0]=="NEW_TOPIC","TURN_CONDITION_NEW_TOPIC")
    require(resolve_turn("새 질문: 카드 심사",cp,names)==("NEW_TOPIC","카드 심사"),"TURN_CONDITION_EXPLICIT_RESET")
    require(resolve_turn("카드 심사",dict(cp,depth=MAX_REFINEMENTS),names)[0]=="CLARIFY_RESTATE","TURN_CONDITION_LIMIT")
    remember_turn(("a","s","c"),prior,now=0)
    require(prior_turn(("b","s","c"),now=1) is None,"TURN_SESSION_SCOPE")
    require(prior_turn(("a","s","c"),now=TTL+1) is None,"TURN_TTL")
    k=("a","s","c");pa=dict(prior,payload=p,sources={"D"})
    pb=dict(prior,payload=dict(p,documents=[dict(p["documents"][0],document_id="E")]),sources={"E"})
    remember_turn(k,pa,now=0,new_topic=True,access_state="test")
    remember_turn(k,pb,now=1,new_topic=True,access_state="test")
    s=conversation_state(k,now=2)
    mode,focus,old,number=resolve_topic("처음 질문의 처리 결과는?",s,names)
    require(mode=="DETAIL" and focus=="처리 결과는?" and old["sources"]=={"D"} and number==1,"TURN_TOPIC_RETURN")
    remember_turn(k,old,now=2,topic_number=number,access_state="test")
    require(prior_turn(k,now=3)["sources"]=={"D"},"TURN_ACTIVE_RECALLED")
    require(resolve_topic("두 번째 질문의 승인 여부는?",conversation_state(k,now=3),names)[2]["sources"]=={"E"},"TURN_TOPIC_SECOND")
    require(resolve_topic("처음 질문의 전화번호도 알려줘",s,names)[0]=="PRIVATE_DETAIL","TURN_TOPIC_PRIVACY")
    require(resolve_topic("세 번째 질문의 처리 결과는?",s,names)[0]=="NO_CONTEXT","TURN_TOPIC_UNKNOWN")
    require(resolve_topic("처음 질문 관련 다른 사람 찾아줘",s,names)[0]=="UNSUPPORTED_REFERENCE","TURN_TOPIC_UNSUPPORTED")
    require(resolve_topic("처음 질문의 처리 결과는?",conversation_state(("b","s","c"),now=3),names)[0]=="NO_CONTEXT","TURN_TOPIC_SESSION")
    require(conversation_state(k,now=TTL+3) is None,"TURN_ARCHIVE_TTL")
    from .s2_pseudonymizer import make_hmac_token
    key=b"x"*32
    pt,pn=make_hmac_token(key,"person","가상민")
    at,an=make_hmac_token(key,"phone_number","010-1234-5678")
    fixture=dict(allowed={"D"},mapping={pt:("person",pn),at:("phone_number",an)},corpus=SimpleNamespace(text={"D":pt+" 연락처 "+at}))
    rp=dict(p,identity_state="NAME_ONLY_HYPOTHESIS",documents=[dict(p["documents"][0],partial_condition=False)])
    bindings={};render(rp,o,{},local_bindings=bindings)
    vals,_,docs=restoration_plan(fixture,rp,o,bindings,{"person":"FULL","phone":"NONE"})
    require(vals=={"[D1_P1]":dict(kind="person",level="FULL",value=pn)} and docs=={"D"},"RESTORE_FULL_NAME")
    require(not restoration_plan(fixture,rp,o,bindings,{})[0],"RESTORE_DENIED")
    restricted=dict(o,answer_restore_aliases=["[[P1]]"],suppress_answer_restore=False)
    both={"person":"FULL","phone":"FULL"}
    require(set(restoration_plan(fixture,rp,restricted,bindings,both)[0])=={"[D1_P1]"},"RESTORE_ANSWER_ALIAS_ALLOWLIST")
    require(set(restoration_plan(fixture,rp,restricted,bindings,both,document_view=True)[0])=={"[D1_P1]","[D1_V1]"},"RESTORE_DOC_INDEPENDENT")
    common=dict(o,answer_restore_aliases=["[[P1]]","[[A1]]"],suppress_answer_restore=False)
    for policy in (both,{"person":"PARTIAL","phone":"PARTIAL"},{"person":"FULL","phone":"NONE"},{}):
        release,_,_=restoration_plan(fixture,rp,common,bindings,policy)
        doc_release,_,_=restoration_plan(fixture,rp,common,bindings,policy,document_view=True)
        require(release==doc_release,"RESTORE_ANSWER_DOCUMENT_POLICY_PARITY")
    require(restoration_plan(fixture,rp,common,bindings,both)[0]["[D1_V1]"]["value"]==an,"RESTORE_ANSWER_PHONE_FULL")
    require(restoration_plan(fixture,rp,common,bindings,{"phone":"PARTIAL"})[0]["[D1_V1]"]["value"]=="010-****-5678","RESTORE_ANSWER_PHONE_PARTIAL")
    for lab,kind,value in (("card_number","card","4111111111111111"),
                           ("account_number","account","12345678901234"),
                           ("resident_registration_number","rrn","900101-1234567")):
        token,norm=make_hmac_token(key,lab,value)
        packet=dict(rp,documents=[dict(rp["documents"][0],text="[[P1]] 식별번호 [[A1]]",
                    attributes=[dict(alias="[[A1]]",label=lab)])])
        fixture2=dict(fixture,mapping={pt:("person",pn),token:(lab,norm)},
                      corpus=SimpleNamespace(text={"D":pt+" 식별번호 "+token}))
        binding2={};render(packet,common,{},local_bindings=binding2)
        for docview in (False,True):
            full=restoration_plan(fixture2,packet,common,binding2,{kind:"FULL"},document_view=docview,admin_full=True)[0]
            staff=restoration_plan(fixture2,packet,common,binding2,{kind:"FULL"},document_view=docview)[0]
            require(full["[D1_V1]"]["value"]==norm and full["[D1_V1]"]["level"]=="FULL","RESTORE_ADMIN_FINANCIAL_FULL")
            require(staff["[D1_V1]"]["value"]!=norm and staff["[D1_V1]"]["level"]=="PARTIAL","RESTORE_STAFF_FINANCIAL_CAP")
    emit("V7_ADMIN_FINANCIAL_RESTORE_SELF_TEST_PASS")
    emit("V7_ANSWER_DOCUMENT_ACL_PARITY_SELF_TEST_PASS")
    require(not restoration_plan(fixture,rp,dict(restricted,suppress_answer_restore=True),bindings,both)[0],"RESTORE_SUPPRESSION")
    vals,_,_=restoration_plan(fixture,rp,o,bindings,{"phone":"PARTIAL"})
    require(vals["[D1_V1]"]["level"]=="PARTIAL" and vals["[D1_V1]"]["value"]!=an,"RESTORE_PARTIAL")
    require(not restoration_plan(fixture,dict(rp,identity_state="AMBIGUOUS_OR_PENDING_NAME"),o,bindings,{"person":"FULL"})[0],"RESTORE_AMBIGUITY")
    ambiguous=dict(rp,identity_state="AMBIGUOUS_OR_PENDING_NAME")
    partial_levels={"person":"PARTIAL","phone":"PARTIAL"}
    vals,tokens,docs=restoration_plan(fixture,ambiguous,o,bindings,partial_levels,document_view=True)
    require(vals["[D1_P1]"]["value"]=="가*민" and vals["[D1_V1]"]["value"]=="010-****-5678" and docs=={"D"} and tokens=={pt,at},"RESTORE_AMBIGUOUS_DOC_ONLY")
    require(not restoration_plan(fixture,ambiguous,o,bindings,partial_levels)[0],"RESTORE_AMBIGUOUS_ANSWER_DENIED")
    # Match generation's refined-record exception without granting a
    # permission, changing identity state, or allowing unbound query aliases.
    record_doc=dict(rp["documents"][0],
        matching_occurrences=[dict(query_alias="[[Q1]]",occurrence="[[P1]]",match="EXACT_NAME_TOKEN",line_number=1,group="G1")],
        local_person_groups=[dict(group="G1",mentions=["[[P1]]"])])
    refined=dict(ambiguous,record_scope=True,documents=[record_doc])
    card_token,card_norm=make_hmac_token(key,"card_number","4111111111111111")
    record_doc=dict(record_doc,text="[[P1]] 대상 카드 [[A1]]",attributes=[dict(alias="[[A1]]",label="card_number")])
    refined=dict(refined,documents=[record_doc])
    card_rt=dict(fixture,mapping={pt:("person",pn),card_token:("card_number",card_norm)},
                 corpus=SimpleNamespace(text={"D":pt+" 대상 카드 "+card_token}))
    card_out=dict(o,answer="대상 카드 [[A1]]",answer_restore_aliases=["[[A1]]"],suppress_answer_restore=False)
    card_bindings={};render(refined,card_out,{},local_bindings=card_bindings)
    for policy,admin,expected in (({"card":"FULL"},True,card_norm),({"card":"PARTIAL"},False,"****-****-****-1111"),({},False,None)):
        released=restoration_plan(card_rt,refined,card_out,card_bindings,policy,admin_full=admin)[0]
        require((released.get("[D1_V1]") or {}).get("value")==expected and "[D1_P1]" not in released,"RESTORE_REFINED_CARD_POLICY")
    for denied in (dict(refined,record_scope=False),dict(refined,identity_state="MULTI_SUBJECT"),
                   dict(refined,documents=[dict(record_doc,partial_condition=True)]),
                   dict(refined,documents=[dict(record_doc,matching_occurrences=[])])):
        require(not restoration_plan(card_rt,denied,card_out,card_bindings,{"card":"FULL"},admin_full=True)[0],"RESTORE_REFINED_DENY")
    emit("V7_REFINED_RECORD_ACL_SELF_TEST_PASS")
    from .v7_record_scope import dated_record_scope
    from . import v7_answer_balanced as record_validator
    dated_doc=dict(document_id="D",text="[[P1]] 업무 처리 완료\n날짜: 2025.03.07",
        partial_condition=False,attributes=[],
        matching_occurrences=[dict(query_alias="[[Q1]]",occurrence="[[P1]]",match="EXACT_NAME_TOKEN",line_number=1,group="G1")],
        local_person_groups=[dict(group="G1",mentions=["[[P1]]"])])
    dated_payload=dict(question="[[Q1]] 2025년 3월 7일 처리 결과",identity_state="AMBIGUOUS_OR_PENDING_NAME",
        query_placeholders=[dict(alias="[[Q1]]",label="person")],documents=[dated_doc])
    corpus=SimpleNamespace(names={"가상민":{"D","E"}},text={"D":"날짜: 2025.03.07","E":"날짜: 2025-03-08"})
    def dated(p=dated_payload,c=corpus,allowed=("D","E"),subjects=("가상민",)):
        return dated_record_scope(p,subjects,c,allowed,record_allowed=record_validator.record_scoped_display_allowed,
            project_documents=record_validator.project_documents)
    selected=dated()
    require(selected is not None and selected["record_scope"] and selected["identity_state"]==dated_payload["identity_state"]
        and not dated_payload.get("record_scope"),"DATED_RECORD_SCOPE_POSITIVE")
    for q in ("2025년 3월 8일","2025년 2월 30일","2025년 3월 7일과 2025년 3월 8일","2025년 3월"):
        require(dated(dict(dated_payload,question=q)) is None,"DATED_RECORD_DATE_DENIED")
    collision=SimpleNamespace(names=corpus.names,text=dict(corpus.text,E="2025/03/07"))
    require(dated(c=collision) is None and dated(c=collision,allowed=("D",)) is not None,"DATED_RECORD_ACL_COLLISION")
    require(dated(allowed=("E",)) is None and dated(subjects=()) is None,"DATED_RECORD_SCOPE_DENIED")
    for bad in (dict(dated_payload,documents=[]),dict(dated_payload,identity_state="MULTI_SUBJECT"),
                dict(dated_payload,documents=[dict(dated_doc,partial_condition=True)]),
                dict(dated_payload,documents=[dict(dated_doc,matching_occurrences=[])]),
                dict(dated_payload,documents=[dict(dated_doc,text="[[P1]] 업무 처리 완료")])):
        require(dated(bad) is None,"DATED_RECORD_EVIDENCE_DENIED")
    emit("V7_DATED_RECORD_SCOPE_SELF_TEST_PASS")
    phone_doc=dict(record_doc,text="[[P1]] 연락처 [[A1]]",
        local_person_groups=[dict(group="G1",mentions=["[[P1]]"],state="ER_HYPOTHESIS")],
        attributes=[dict(alias="[[A1]]",label="phone_number",owner_mentions=["[[P1]]"],ownership="LOCAL_HYPOTHESIS")])
    phone_prior=dict(payload=dict(rp,documents=[phone_doc]),sources={"D"})
    found,obj=private_record_plan(phone_prior,"phone")
    require(found=="FOUND" and "[[A1]]" in obj["answer"],"TURN_PRIVATE_BOUND")
    require(private_record_plan(dict(phone_prior,payload=dict(rp,documents=[dict(phone_doc,attributes=[])])),"phone")==("MISSING",None),"TURN_PRIVATE_MISSING")
    require(private_record_plan(dict(phone_prior,payload=dict(rp,documents=[dict(phone_doc,local_person_groups=phone_doc["local_person_groups"]+[dict(group="G2",mentions=["[[P2]]"])] )])),"phone")==("UNRESOLVED",None),"TURN_PRIVATE_MULTIPERSON")
    require(private_record_plan(dict(phone_prior,payload=dict(rp,documents=[dict(phone_doc,attributes=[dict(phone_doc["attributes"][0],owner_mentions=[])])])),"phone")==("UNRESOLVED",None),"TURN_PRIVATE_UNOWNED")
    require(private_record_plan(None,"phone")==("UNRESOLVED",None),"TURN_PRIVATE_NO_CONTEXT")
    emit("V7_PRIVATE_RECORD_FOLLOWUP_SELF_TEST_PASS")
    candidate=dict(o,display_source_ids=[])
    require(not restoration_plan(fixture,rp,candidate,bindings,partial_levels)[0],"RESTORE_CANDIDATE_ANSWER_DENIED")
    require(restoration_plan(fixture,rp,candidate,bindings,partial_levels,document_view=True)[0]==vals,"RESTORE_CANDIDATE_DOC_ALLOWED")
    provisional=dict(rp,documents=[dict(rp["documents"][0],partial_condition=True)])
    require(not restoration_plan(fixture,provisional,o,bindings,partial_levels)[0],"RESTORE_PROVISIONAL_ANSWER_DENIED")
    require(restoration_plan(fixture,provisional,o,bindings,partial_levels,document_view=True)[0]==vals,"RESTORE_PROVISIONAL_DOC_ALLOWED")
    require(not restoration_plan(fixture,rp,o,bindings,{},document_view=True)[0],"RESTORE_DOC_NO_POLICY")
    try:restoration_plan(dict(fixture,allowed=set()),rp,o,bindings,partial_levels,document_view=True)
    except RuntimeError:pass
    else:raise RuntimeError("RESTORE_DOC_ACL_TEST")
    TURNS.clear()
    print("V7_FINAL_UI_SELF_TEST_PASS",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");p.parse_args();self_test()
