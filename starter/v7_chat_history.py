"""Bounded, authenticated V7 demo conversation history (RAM only).

No browser transcript storage, no disk/database transcript, no provider replay.
A live ACL/policy check precedes every history read and continuation. Existing
restore audit entries are re-issued before previously restored values are shown.
"""
import hashlib
import json
import os
import time
from collections import OrderedDict
from threading import RLock
from fastapi import APIRouter, HTTPException, Request
from .v7_conversation import ID

router=APIRouter()
LOCK=RLock()
HISTORY=OrderedDict()
TTL=1800
LIMIT=64
TURNS=30
MAX_BYTES=1_500_000
FIELDS=("answer","docs","masked_query","query_tokens","restored","restored_documents",
        "document_restored","answer_restore_authorized","restore_status","v7_status","synthetic_preview","timing","error",
        "conversation_mode","answer_mode","answer_citations","excerpt_source_ids","display_source_ids",
        "restore_authorized","answer_authorized")


def final_mode():
    return os.getenv("AEGIS_V7_SYNTHETIC_UI")=="1" and os.getenv("AEGIS_V7_FINAL_UI")=="1"

def final_context(key):
    from . import v7_final_ui_preview as final
    with final.LOCK:
        return final.prior_turn(key) is not None

def session_state(request):
    from . import v7_ui_preview as ui
    from .business_admin import COOKIE,restore_of
    from .v7_acl_runtime import eligible_scope,ready_scope
    from .db import rag_conn
    if final_mode():
        from . import v7_final_ui_preview as final
        from .business_admin import chat_access
        with final.LOCK:
            if final.RUNTIME is None:raise HTTPException(503,"검색 엔진 준비 중입니다.")
            root=final.refresh_runtime()
            state=final.access(request,root,details=True)
            root["verify_current"]()
            user,_=chat_access(request)
            if user["user_id"]!=state["user_id"]:raise HTTPException(409,"로그인 세션이 변경되었습니다.")
            owner=(user["user_id"],hashlib.sha256(request.cookies.get(COOKIE,"").encode()).hexdigest())
            policy=(state["policy"],user.get("role_code"),tuple(sorted(root["ready"].items())))
            return owner,user,policy,state["admin"],set(state["allowed"])
    user,ids,admin=ui.preview_access(request,ui.MODELS["source"])
    owner=(user["user_id"],hashlib.sha256(request.cookies.get(COOKIE,"").encode()).hexdigest())
    policy=(admin,eligible_scope(user),user.get("role_code"),user.get("team_id"),
            user.get("position_code"),tuple(sorted(restore_of(user).items())))
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        allowed=ready_scope(cur,user,ids,synthetic_admin=admin)
    return owner,user,policy,admin,allowed


def discard(key):
    from .v7_ui_preview import CONVERSATIONS
    HISTORY.pop(key,None)
    CONVERSATIONS.discard(key)
    if final_mode():
        from . import v7_final_ui_preview as final
        with final.LOCK:final.TURNS.pop(key,None)


def prune():
    now=time.monotonic()
    for key,h in list(HISTORY.items()):
        if now-h["updated"]>TTL:discard(key)
    while len(HISTORY)>LIMIT:discard(next(iter(HISTORY)))


def fresh_history_scope(request,user,allowed,source,*,synthetic_admin=False):
    from . import v7_ui_preview as ui
    if not final_mode():return ui.fresh_scope(request,user,allowed,source,synthetic_admin=synthetic_admin)
    from . import v7_final_ui_preview as final
    with final.LOCK:
        root=final.refresh_runtime()
        state=final.access(request,root,user["user_id"],details=True)
        root["verify_current"]()
        return state["admin"]==synthetic_admin and set(allowed)<=state["allowed"]


def valid(request,key,h,user,policy,admin):
    from . import v7_ui_preview as ui
    if final_mode():
        from . import v7_final_ui_preview as final
        if final.RUNTIME is None:
            discard(key);return False
    if h["policy"]!=policy or not fresh_history_scope(request,user,h["scope"]|h["docs"],ui.MODELS["source"],synthetic_admin=admin):
        discard(key);return False
    return True


def summary(key,h):
    return {"id":key[2],"title":h["title"],"turns":len(h["turns"]),
            "updated":h["wall"]}


def remember(request,query,cid,run):
    """Called exclusively for the isolated V7 chat path."""
    from . import v7_ui_preview as ui
    if not cid:
        result=run();result.pop("_history_restore_audit",None);return result
    if not ID.fullmatch(cid):raise HTTPException(400,"대화 식별자를 확인해 주세요.")
    with LOCK:
        prune()
        owner,user,policy,admin,allowed=session_state(request)
        key=(*owner,cid)
        old=HISTORY.get(key)
        if old and not valid(request,key,old,user,policy,admin):
            raise HTTPException(409,"접근 권한이 변경되어 이전 대화를 종료했습니다. 새 대화를 시작해 주세요.")
        result=run()
        audit=result.pop("_history_restore_audit",None)
        if not query.strip() or len(query)>2000 or ui.contains_config_secret(query):return result
        after,now,policy_after,admin_after,allowed_after=session_state(request)
        docs={d["doc_id"] for d in result.get("docs",[])}
        if after!=owner or policy_after!=policy or not allowed<=allowed_after or not fresh_history_scope(request,now,docs,ui.MODELS["source"],synthetic_admin=admin_after):
            discard(key);raise HTTPException(409,"조회 권한이 변경되었습니다. 다시 질문해 주세요.")
        stored={k:result[k] for k in FIELDS if k in result}
        # Never replay a restored value without the original server audit binding.
        if (stored.get("restored") or stored.get("document_restored")) and not audit:
            stored.update(restored={},document_restored={},restored_documents=[],restore_authorized=False,answer_restore_authorized=False,restore_status="RESTORE_NOT_RELEASED")
        h=old or {"policy":policy,"scope":set(),"docs":set(),"turns":[],"title":"대화"}
        h["scope"].update(allowed)
        if not h["turns"]:
            # Titles must not contain raw user-entered PII.
            masked=result.get("masked_query","")
            h["title"]=" ".join(masked.split())[:52] or "업무 대화"
        h["turns"].append({"query":query,"response":stored,"audit":audit})
        h["turns"]=h["turns"][-TURNS:]
        while len(h["turns"])>1 and len(json.dumps(h["turns"],ensure_ascii=False).encode())>MAX_BYTES:
            h["turns"].pop(0)
        if len(json.dumps(h["turns"],ensure_ascii=False).encode())>MAX_BYTES:
            discard(key);return result
        h["docs"]={d["doc_id"] for t in h["turns"] for d in t["response"].get("docs",[])}
        h["updated"]=time.monotonic();h["wall"]=int(time.time())
        HISTORY[key]=h;HISTORY.move_to_end(key);prune()
        return result


@router.get("/api/v7-history")
def list_history(request:Request):
    with LOCK:
        prune()
        owner,user,policy,admin,allowed=session_state(request)
        rows=[]
        for key,h in list(HISTORY.items())[::-1]:
            if key[:2]==owner and valid(request,key,h,user,policy,admin):rows.append(summary(key,h))
        return {"items":rows}


@router.get("/api/v7-history/{cid}")
def open_history(cid:str,request:Request):
    from .business_admin import connection,current,LOCK_ID,restore_of
    from .v7_acl_runtime import synthetic_admin_enabled
    from psycopg.types.json import Jsonb
    from . import v7_ui_preview as ui
    with LOCK:
        prune()
        owner,user,policy,admin,allowed=session_state(request);key=(*owner,cid)
        h=HISTORY.get(key)
        if not h or not valid(request,key,h,user,policy,admin):
            raise HTTPException(404,"대화가 만료되었거나 조회 권한이 변경되었습니다.")
        # Keep policy administration serialized during the final check + audit.
        with connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            now,_=current(request,conn)
            if (now["user_id"]!=user["user_id"] or restore_of(now)!=restore_of(user)
                or synthetic_admin_enabled(now)!=admin
                or not fresh_history_scope(request,user,h["scope"]|h["docs"],ui.MODELS["source"],synthetic_admin=admin)):
                discard(key);raise HTTPException(409,"권한이 변경되었습니다.")
            for t in h["turns"]:
                a=t["audit"]
                if a and (t["response"].get("restored") or t["response"].get("document_restored")):
                    conn.execute("""INSERT INTO auth.restore_log
                       (user_id,team_id,position_code,doc_ids,tokens,levels)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                       (now["user_id"],now["team_id"],now["position_code"],
                        a["docs"],a["tokens"],Jsonb(a["levels"])))
        return {"id":cid,"turns":[{"query":t["query"],"response":t["response"]} for t in h["turns"]],
                "context_available":final_context(key) if final_mode() else key in ui.CONVERSATIONS.entries}


@router.delete("/api/v7-history/{cid}")
def delete_history(cid:str,request:Request):
    with LOCK:
        owner,_,_,_,_=session_state(request)
        discard((*owner,cid))
        return {"ok":True}


def purge_session(request,user_id):
    from .business_admin import COOKIE
    owner=(user_id,hashlib.sha256(request.cookies.get(COOKIE,"").encode()).hexdigest())
    with LOCK:
        for key in list(HISTORY):
            if key[:2]==owner:discard(key)
        if final_mode():
            from . import v7_final_ui_preview as final
            with final.LOCK:
                for key in list(final.TURNS):
                    if key[:2]==owner:final.TURNS.pop(key,None)


def smoke():
    """Read-only document flow + real HTTP conversation regression.
    Only audit/history records are written. Never approve remaining reviews.
    The synthetic case expectations are test assertions, not runtime rules.
    """
    import getpass
    import secrets
    import requests
    base="http://127.0.0.1:8000"
    rows=[]
    def report(name,ok,**extra):
        rows.append(bool(ok))
        print("V7_SERVICE_CHECK",json.dumps(dict(case=name,passed=bool(ok),**extra),ensure_ascii=False),flush=True)
    def checked(r):
        if not r.ok:raise RuntimeError("SERVICE_HTTP_"+str(r.status_code))
        return r.json()
    with requests.Session() as c:
        c.trust_env=False;c.headers.update({"Origin":base})
        p=getpass.getpass("기존 businessadmin 비밀번호: ")
        checked(c.post(base+"/api/login",json={"login_id":"businessadmin","password":p},timeout=20));del p
        me=checked(c.get(base+"/api/me",timeout=20))
        if not me.get("synthetic_admin_preview"):raise RuntimeError("SYNTHETIC_ADMIN_REQUIRED")
        c.headers["X-CSRF-Token"]=me["csrf"]
        cid=secrets.token_hex(16)
        def ask(q,conv=cid):
            t=time.monotonic()
            res=checked(c.post(base+"/api/chat",json={"query":q,"k":3,"conversation_id":conv},timeout=600))
            return res,round(time.monotonic()-t,2)
        def ids(r):
            return {d["doc_id"] for d in r.get("docs",[])}
        def cited(r):
            return {d["doc_id"] for d in r.get("answer_citations",[])}
        first,t=ask("윤선영 정보")
        report("homonym_clarification",first.get("v7_status")=="CLARIFY_AMBIGUOUS_PERSON" and not ids(first),
               status=first.get("v7_status"),seconds=t)
        listed=checked(c.get(base+"/api/v7-history",timeout=30))
        opened=checked(c.get(base+"/api/v7-history/"+cid,timeout=30))
        report("history_reopen",any(x["id"]==cid for x in listed["items"])
               and len(opened["turns"])==1 and opened["turns"][0]["response"].get("answer")==first.get("answer")
               and opened.get("context_available") is True)
        second,t=ask("고객")
        report("role_refinement",second.get("conversation_mode")=="REFINE" and bool(cited(second))
               and cited(second)<=ids(second) and "H0176" not in ids(second),
               status=second.get("v7_status"),mode=second.get("conversation_mode"),documents=len(ids(second)),seconds=t)
        report("admin_display_restore",bool(ids(second)) and bool(second.get("restored")) and
               set(second.get("restored_documents",[]))==ids(second),
               documents=len(ids(second)),restored_documents=len(second.get("restored_documents",[])))
        opened=checked(c.get(base+"/api/v7-history/"+cid,timeout=30))
        report("restored_history_reopen",len(opened["turns"])==2 and
               opened["turns"][-1]["response"].get("restored")==second.get("restored") and
               opened.get("context_available") is True)
        third,t=ask("처리 결과는?")
        report("detail_followup",third.get("conversation_mode")=="DETAIL" and bool(cited(third)) and
               ids(third)<=cited(second),status=third.get("v7_status"),mode=third.get("conversation_mode"),
               documents=len(ids(third)),seconds=t)
        other,t=ask("처리 결과는?",secrets.token_hex(16))
        report("new_conversation_isolation",not ids(other) and not cited(other),status=other.get("v7_status"),seconds=t)
        new,t=ask("카드 이용한도 상향 심사 결과 알려줘")
        report("new_topic",new.get("conversation_mode")=="NEW_TOPIC" and bool(cited(new)) and cited(new)<=ids(new),
               status=new.get("v7_status"),documents=len(ids(new)),seconds=t)
        review=checked(c.get(base+"/api/v7-review",timeout=30))
        counts={st:sum(x["privacy_status"]==st for x in review["items"]) for st in ("READY","REVIEW_REQUIRED")}
        report("one_review_committed_two_pending",counts=={"READY":1,"REVIEW_REQUIRED":2},**counts)
        checked(c.delete(base+"/api/v7-history/"+cid,timeout=30))
        report("history_delete",c.get(base+"/api/v7-history/"+cid,timeout=30).status_code==404)
        c.post(base+"/api/logout",timeout=20)
    print("V7_SERVICE_COMPLETE",json.dumps(dict(passed=sum(rows),total=len(rows),
        semantic_accuracy_verified=False,review_mutations=0)),flush=True)
    if not all(rows):raise SystemExit(1)


if __name__=="__main__":
    smoke()
