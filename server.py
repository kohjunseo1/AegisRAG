"""가명처리 검색 챗봇 웹 서버 (Streamlit 대신 쓰는 HTML 화면)

    pip install fastapi uvicorn
    uvicorn server:app --port 8000
    → 브라우저에서 http://127.0.0.1:8000         (시작 화면 → '어흥!' 버튼으로 챗봇 이동)
                  http://127.0.0.1:8000/chat    (아기 사자 어흥이 챗봇)
                  http://127.0.0.1:8000/simple  (심플 버전)

- 검색·답변은 app.py 와 같은 starter.chat.answer 를 그대로 사용 (프롬프트 ③, SEARCH_MODE=v3)
- 화면에는 가명처리된 질의·문서·답변을 보내고, 팀·직책 정책이 허용한 토큰만 restored 로 표시값을 함께 보냅니다
  (LLM 에는 항상 가명처리된 글만 갑니다. 복원할 때마다 auth.restore_log 에 기록합니다)
- 기본 주소는 127.0.0.1 (내 컴퓨터에서만 접속). 다른 기기에서 열 때만 --host 0.0.0.0
"""
import os
from contextlib import asynccontextmanager
from starlette.concurrency import run_in_threadpool

os.environ.setdefault("SEARCH_MODE", "v3")
V7_SYNTHETIC_UI = os.getenv("AEGIS_V7_SYNTHETIC_UI") == "1"
V7_FINAL_UI = os.getenv("AEGIS_V7_FINAL_UI") == "1"
V7_REBUILD_REVIEW = os.getenv("AEGIS_V7_REBUILD_REVIEW") == "1"
V7_REBUILD_E2E = os.getenv("AEGIS_V7_REBUILD_E2E") == "1"
V7_HOLDOUT2 = os.getenv("AEGIS_V7_HOLDOUT2") == "1"
if V7_HOLDOUT2 and V7_REBUILD_REVIEW and os.getenv("AEGIS_V7_AUTO_REVIEW")=="1":
    raise RuntimeError("HOLDOUT2_REVIEW_READ_ONLY")
if V7_REBUILD_E2E and not (V7_SYNTHETIC_UI and V7_FINAL_UI and (V7_REBUILD_REVIEW or V7_HOLDOUT2)):
    raise RuntimeError("REBUILD_E2E_REQUIRES_ALL_LOCAL_FLAGS")
if V7_REBUILD_REVIEW and not V7_SYNTHETIC_UI:
    raise RuntimeError("REBUILD_REVIEW_REQUIRES_SYNTHETIC_UI")
if V7_FINAL_UI and not V7_SYNTHETIC_UI:
    raise RuntimeError("FINAL_PREVIEW_REQUIRES_SYNTHETIC_UI")

import requests
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, JSONResponse
from pydantic import BaseModel

from starter import config
from starter.chat import answer
from starter.search import SEARCH_MODE

from starter.migrate import migrate
from starter.data_version import verify_runtime
from starter.business_admin import (router as business_router, chat_access, current, connection,
    restore_of, write_restore_log)
from starter import restore


def _preload_v6():
    """PII_V6=inproc 이면 V6 모델을 서버 시작 때 미리 로딩 (첫 질의가 느려지지 않게). 실패해도 서버는 뜨고 하이브리드 단독"""
    from starter import v6_client
    try:
        v6_client.preload()
    except Exception as exc:
        print(f"[v6] 미리 로딩 실패({type(exc).__name__}) → 질의 때 다시 시도, 안 되면 하이브리드 단독", flush=True)


@asynccontextmanager
async def lifespan(app):
    # Never deploy this staging candidate as a silent legacy V6 service.
    # A real team service profile must pass the deployment gates first.
    if not (V7_REBUILD_E2E and V7_FINAL_UI):
        raise RuntimeError("V7_TEAM_SERVICE_NOT_VALIDATED_USE_ISOLATED_STAGING")
    if V7_REBUILD_E2E:
        from starter.v7_final_ui_preview import preload as final_preload
        from starter.v7_rebuild_review_backend import preload as review_preload
        # Validate ordinary least-privilege account connections before serving.
        def prepare_runtime():
            from starter.v7_acl_runtime import target_guard
            from starter.db import rag_conn
            from starter.v7_ranking import require
            target_guard()
            with connection() as c:
                require(c.execute("SELECT current_database() AS db").fetchone()["db"]==config.DB_NAME,"NATIVE_AUTH_DB")
            with rag_conn() as c:
                require(c.execute("SELECT current_database()").fetchone()[0]==config.DB_NAME,"NATIVE_RAG_DB")
            final_preload()
            if V7_REBUILD_REVIEW:review_preload()
        await run_in_threadpool(prepare_runtime)
        yield
        return
    if V7_REBUILD_REVIEW:
        from starter.v7_rebuild_review_backend import preload
        await run_in_threadpool(preload)
        yield
        return
    if V7_SYNTHETIC_UI:
        # Explicit isolated BUILDING-mode preview. Never migrate, activate, or
        # fall back to legacy V6 on this path.
        if V7_FINAL_UI:
            from starter.v7_final_ui_preview import preload
        else:
            from starter.v7_ui_preview import preload
        await run_in_threadpool(preload)
        yield
        return
    await run_in_threadpool(migrate)
    # .env 의 HMAC_KEY 와 DATA_VERSION 이 짝이 맞지 않으면 시작하지 않습니다. (키 교체 중 잘못된 설정 차단)
    await run_in_threadpool(verify_runtime)
    await run_in_threadpool(_preload_v6)
    yield

app = FastAPI(title="가명처리 검색 챗봇", lifespan=lifespan)
from fastapi.exceptions import RequestValidationError

@app.exception_handler(RequestValidationError)
async def protected_validation_error(request,exc):
    # Validation errors may otherwise include submitted raw query/body text.
    return JSONResponse({"detail":"입력 항목과 허용 길이를 확인해 주세요."},status_code=422)

app.include_router(business_router)
from starter.v7_admin_documents import router as v7_documents_router
app.include_router(v7_documents_router)
from starter.v7_review_jobs import router as review_jobs_router
app.include_router(review_jobs_router)
if V7_SYNTHETIC_UI and (not V7_HOLDOUT2 or V7_REBUILD_REVIEW):
    from starter.v7_document_review import router as v7_review_router
    app.include_router(v7_review_router)
if V7_SYNTHETIC_UI:
    from starter.v7_chat_history import router as v7_history_router
    app.include_router(v7_history_router)

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
LOGIN = os.path.join(WEB_DIR, "login.html")     # 시작(로그인) 화면
LION = os.path.join(WEB_DIR, "index.html")      # 어흥이 버전 (기본)
SIMPLE = os.path.join(WEB_DIR, "simple.html")   # 심플 버전
START = os.path.join(WEB_DIR, "start.html")   # 로그인 후 시작 화면 (챗봇 / 관리자 선택)


class Ask(BaseModel):
    query: str
    k: int = 3
    conversation_id: str | None = None


@app.get("/")
def login():
    return RedirectResponse('/login', status_code=303)


@app.get("/staff")
def staff_login():
    # Preserve the team's standalone employee entry without changing
    # existing login/start or backend authorization routes.
    return FileResponse(os.path.join(WEB_DIR, "staff_login.html"),
                        headers={"Cache-Control": "no-store"})


@app.get("/chat")
def index(request: Request):
    return authenticated_chat_page(request, LION)


@app.get("/simple")
def simple(request: Request):
    return authenticated_chat_page(request, SIMPLE)


@app.get("/start")
def start(request: Request):
    """로그인한 사람만 열림. 로그인 전이거나 임시 비밀번호 상태면 /login 으로"""
    try:
        with connection() as conn:
            user,_=current(request, conn)
    except HTTPException:
        return RedirectResponse('/login', status_code=303)
    if not user["can_manage_users"]:
        return RedirectResponse('/chat',status_code=303)
    return FileResponse(START, headers={'Cache-Control': 'no-store'})


@app.get("/api/info")
def info():
    if V7_SYNTHETIC_UI:
        return {"search_mode":"V7 Final V3 + Safe Final" if V7_FINAL_UI else "V7 합성 테스트 · Adaptive", "embed_model":"BAAI/bge-m3",
                "llm_model":"HCX-007", "data_version":config.DATA_VERSION, "synthetic_preview":True}
    return {"search_mode": SEARCH_MODE, "embed_model": config.EMBED_MODEL, "llm_model": config.LLM_MODEL,
            "data_version": config.DATA_VERSION}


@app.post("/api/chat")
def chat(req: Ask, request: Request):            # 일반 def → FastAPI가 스레드에서 실행 (탐지·API 호출이 블로킹이라)
    if V7_REBUILD_REVIEW and not V7_REBUILD_E2E:
        raise HTTPException(409,"5546 증분 리뷰 검증 모드입니다. 검색은 별도 5546 런타임에서 검증하세요.")
    if V7_SYNTHETIC_UI:
        try:
            if V7_FINAL_UI:
                from starter.v7_final_ui_preview import chat as final_chat
                from starter.v7_chat_history import remember
                return remember(request,req.query,req.conversation_id,lambda:final_chat(request,req.query,req.conversation_id))
            from starter.v7_ui_preview import chat as v7_chat
            from starter.v7_chat_history import remember
            return remember(request,req.query,req.conversation_id,lambda:v7_chat(request,req.query,req.conversation_id))
        except HTTPException:
            raise
        except Exception as exc:
            # Keep diagnostic locations, never exception messages, source text,
            # local variables, request contents, credentials, or provider bodies.
            import json, re, traceback, uuid
            code=str(exc) if type(exc) is RuntimeError and re.fullmatch("[A-Z0-9_]{1,80}",str(exc)) else type(exc).__name__
            error_id=uuid.uuid4().hex[:12]
            frames=[{"file":os.path.basename(fr.filename),"function":fr.name,"line":fr.lineno}
                    for fr in traceback.extract_tb(exc.__traceback__)[-10:]]
            state=getattr(exc,"sqlstate",None)
            state=state if isinstance(state,str) and re.fullmatch("[0-9A-Z]{5}",state) else None
            print("V7_UI_CHAT_FAILED",json.dumps({"error_id":error_id,"code":code,"sqlstate":state,"frames":frames},ensure_ascii=False),flush=True)
            return {"error":f"요청을 처리하지 못했습니다. 오류 코드: {code} ({error_id})"}
    user, allowed = chat_access(request)
    if not allowed:
        raise HTTPException(403, '검색 가능한 확정 문서가 없습니다. 직원·팀·문서 권한을 확인하세요.')
    q = req.query.strip()
    if not q:
        return {"error": "질문이 비어 있어요"}
    try:
        res = answer(q, max(1, min(10, req.k)), allowed_doc_ids=allowed)
    except requests.exceptions.HTTPError as e:      # 서버가 죽지 않고 화면에 안내만 표시
        code = e.response.status_code if e.response is not None else None
        if code == 429:
            return {"error": "API 호출 한도를 넘었어요. 20~30초 뒤에 다시 물어봐 주세요."}
        return {"error": f"API 오류 ({code}). 터미널 로그를 확인해 주세요."}
    except requests.exceptions.RequestException:
        return {"error": "API에 연결하지 못했어요. 네트워크와 .env 설정을 확인해 주세요."}
    docs = [{"doc_id": d["doc_id"], "score": round(float(d["score"]), 3), "tokens": d["tokens"],
             "masked_text": d["masked_text"][:600]} for d in res["docs"]]
    return {
        "answer": res["answer"],
        "recheck": res.get("recheck"),
        "masked_query": res["masked_query"],
        "query_tokens": res["query_tokens"],
        "docs": docs,
        "restored": restored_values(user, res, docs),
    }


def restored_values(user, res, docs):
    """정책이 허용한 토큰의 표시값. 기록을 먼저 남기고, 기록이 실패하면 아무것도 복원하지 않습니다."""
    levels = restore_of(user)
    if all(v == 'NONE' for v in levels.values()):
        return {}
    tokens = restore.tokens_in(res["answer"], res["masked_query"], *(d["masked_text"] for d in docs))
    try:
        shown = restore.restore_map(tokens, levels, restore.fetch_from_vault)
        if shown:
            write_restore_log(user, [d["doc_id"] for d in docs], list(shown), restore.summary(shown))
        return shown
    except Exception:
        import logging
        logging.getLogger(__name__).exception('복원 처리 실패: 가명 그대로 응답합니다')
        return {}


@app.get('/chat-assets/v7_history.js')
def chat_history_asset():
    return FileResponse(os.path.join(WEB_DIR,"v7_history.js"),media_type="application/javascript",headers={"Cache-Control":"no-store"})


@app.get('/admin-assets/business_admin.js')
def business_script():
    # no-cache: 브라우저가 예전 파일을 저장해 두고 계속 쓰지 않도록, 화면을 열 때마다 서버에 다시 확인합니다.
    # (관리자 화면 수정이 새로고침만으로 바로 반영되게 하기 위함. 파일이 작아 매번 받아도 부담이 적습니다.)
    return FileResponse(os.path.join(WEB_DIR, 'business_admin.js'), media_type='application/javascript',
                        headers={'Cache-Control': 'no-cache'})


def authenticated_chat_page(request, path):
    try:
        with connection() as conn:
            user, _ = current(request, conn)
    except HTTPException as error:
        if error.status_code in (401, 403):
            return RedirectResponse('/login', status_code=303)
        raise
    # 기존 챗봇 두 화면에 같은 인증 헤더를 적용합니다. 질문 원문은 저장하지 않습니다.
    bootstrap = """<script>const originalFetch=window.fetch.bind(window);let businessCsrf=null;
window.fetch=async function(input,options={}){if(typeof input==='string'&&input==='/api/chat'){
if(!businessCsrf){const r=await originalFetch('/api/me',{cache:'no-store'});if(!r.ok){location.href='/login';throw Error('로그인이 필요합니다.')}businessCsrf=(await r.json()).csrf}
options={...options,headers:{...options.headers,'X-CSRF-Token':businessCsrf}};}
const response=await originalFetch(input,options);if(typeof input==='string'&&input==='/api/chat'&&!response.ok){let d;try{d=await response.clone().json()}catch{}return new Response(JSON.stringify({error:d?.detail||'요청을 처리하지 못했습니다.'}),{status:200,headers:{'Content-Type':'application/json'}})}return response};</script>"""
    if V7_SYNTHETIC_UI:
        bootstrap += '<style>label:has(#k){display:none}</style>'
        bootstrap += '<script>window.V7_HISTORY_ENABLED=true;</script>'
    with open(path, encoding='utf-8') as handle:
        html = handle.read()
    if V7_FINAL_UI:
        # Keep navigation outside the scrolling message pane. Isolate stacking
        # so long responses/document cards cannot intercept header clicks.
        bootstrap += '<style>.chat,.history-main{min-height:0;min-width:0;overflow:hidden}.chat>.top,.history-main>header{position:relative;z-index:10;flex:0 0 auto;background:var(--bg);flex-wrap:wrap}#log{position:relative;z-index:0;isolation:isolate;min-height:0;flex:1 1 0;overflow-y:auto}html,body{overflow:hidden}#adminLink{position:relative;z-index:11;pointer-events:auto}</style>'
        # User-facing final preview only: retain team pages and document cards,
        # suppress developer-only timing/token diagnostics. No HTML file edits.
        html=html.replace('${timingText ? `<div class="meta">${esc(timingText)}</div>` : ""}', '')
        html=html.replace('<div class="meta">가명처리된 질문: ${chips(res.masked_query, !res.synthetic_preview)}</div>', '')
        html=html.replace('<div class="meta">질문 속 이름표: ${tokens}</div>', '')
        html=html.replace('<div class="meta">가명처리된 질의: ${chips(res.masked_query, !res.synthetic_preview)}</div>', '')
        html=html.replace('<div class="meta">질의 토큰: ${[...qt].map(t => chips(t)).join(" ") || "표시된 문서별 검색 대상을 확인하세요."}</div>', '')
        html=html.replace('<span class="tail">💡 주황색 이름표는 개인정보를 숨긴 표시예요.${Object.keys(shown).length ? " 초록색은 권한에 따라 원래 값(전체 또는 일부)을 보여 준 거예요." : ""}</span>', '')
        html=html.replace('어흥이가 찾은 자료 보기 (${docs.length}건)', '관련 문서 보기 (${docs.length}건)')
        html=html.replace('처리 과정 보기 (문서 ${docs.length}건)', '관련 문서 보기 (${docs.length}건)')
    if not user.get("can_manage_users"):
        html=html.replace('<a id="adminLink" href="/admin" hidden>관리자 페이지</a>', '')
    html=html.replace('document.getElementById("adminLink").hidden = !me.can_manage_users;', 'const adminLink=document.getElementById("adminLink");if(adminLink)adminLink.hidden=!me.can_manage_users;')
    return HTMLResponse(html.replace('<head>', '<head>' + bootstrap, 1), headers={'Cache-Control': 'no-store'})


# Existing team node-drain API (internal network only).
IN_FLIGHT = {'active': 0, 'requests': 0}

@app.get('/__node/active', include_in_schema=False)
def node_active():
    return {**IN_FLIGHT, 'data_version': config.DATA_VERSION}

@app.middleware('http')
async def business_headers(request, call_next):
    import psycopg
    if V7_SYNTHETIC_UI and (request.client is None or request.client.host not in ('127.0.0.1','::1')):
        return JSONResponse({'detail':'로컬 합성 테스트 전용입니다.'},status_code=403)
    if V7_REBUILD_E2E and request.url.path.startswith('/api/admin/person-review/'):
        return JSONResponse({'detail':'V7 인물 사전은 기존 V6 인물 판정 API로 수정하지 않습니다.'},status_code=409)
    if V7_REBUILD_REVIEW and not V7_REBUILD_E2E and request.method not in ('GET','HEAD') and request.url.path not in ('/api/login','/api/logout','/api/v7-review/approve','/api/v7-review/batch','/api/chat'):
        return JSONResponse({'detail':'5546 리뷰 검증 모드에서는 다른 관리 변경을 실행하지 않습니다.'},status_code=403)
    counted = not request.url.path.startswith('/__node/')
    if counted:
        IN_FLIGHT['active'] += 1
        IN_FLIGHT['requests'] += 1
    try:
        response = await call_next(request)
    except (psycopg.Error, FileNotFoundError):
        response = JSONResponse({'detail': 'DB 또는 업무 계정 설정을 확인하세요.'}, status_code=503)
    finally:
        if counted:IN_FLIGHT['active'] -= 1
    if request.url.path.startswith('/api/') or request.url.path in ('/admin', '/login', '/staff', '/start', '/chat', '/simple', '/v7-review'):
        response.headers['X-RAG-Data-Version'] = config.DATA_VERSION   # 분산기 모니터링이 서버별 데이터 버전을 기록
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Frame-Options'] = 'DENY'
    return response
