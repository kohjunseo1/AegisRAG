"""Bounded, authenticated V7 demo conversation history (RAM only).

No browser transcript storage, no disk/database transcript, no provider replay.
A live ACL/policy check precedes every history read and continuation. Existing
restore audit entries are re-issued before previously restored values are shown.
"""
import hashlib
import json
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
        "restore_status","v7_status","synthetic_preview","timing","error")


def session_state(request):
    from . import v7_ui_preview as ui
    from .business_admin import COOKIE,restore_of
    from .v7_acl_runtime import eligible_scope,ready_scope
    from .db import rag_conn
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


def prune():
    now=time.monotonic()
    for key,h in list(HISTORY.items()):
        if now-h["updated"]>TTL:discard(key)
    while len(HISTORY)>LIMIT:discard(next(iter(HISTORY)))


def valid(request,key,h,user,policy,admin):
    from . import v7_ui_preview as ui
    if h["policy"]!=policy or not ui.fresh_scope(request,user,h["scope"]|h["docs"],ui.MODELS["source"],synthetic_admin=admin):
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
        if after!=owner or policy_after!=policy or not allowed<=allowed_after or not ui.fresh_scope(request,now,docs,ui.MODELS["source"],synthetic_admin=admin_after):
            discard(key);raise HTTPException(409,"조회 권한이 변경되었습니다. 다시 질문해 주세요.")
        stored={k:result[k] for k in FIELDS if k in result}
        # Never replay a restored value without the original server audit binding.
        if stored.get("restored") and not audit:
            stored["restored"]={};stored["restored_documents"]=[]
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
                or not ui.fresh_scope(request,user,h["scope"]|h["docs"],ui.MODELS["source"],synthetic_admin=admin)):
                discard(key);raise HTTPException(409,"권한이 변경되었습니다.")
            for t in h["turns"]:
                a=t["audit"]
                if a and t["response"].get("restored"):
                    conn.execute("""INSERT INTO auth.restore_log
                       (user_id,team_id,position_code,doc_ids,tokens,levels)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                       (now["user_id"],now["team_id"],now["position_code"],
                        a["docs"],a["tokens"],Jsonb(a["levels"])))
        return {"id":cid,"turns":[{"query":t["query"],"response":t["response"]} for t in h["turns"]],
                "context_available":key in ui.CONVERSATIONS.entries}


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
