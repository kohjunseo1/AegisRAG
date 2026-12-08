"""Loopback-only synthetic V7 integration with the team's existing login and UI.

No production egress or real PII restoration. Explicit fixture assignments are
not inferred employee metadata. Never activate the BUILDING data version.
"""
import argparse
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from .v7_acl_runtime import target_guard, eligible_scope, ready_scope, load_scope, rank_scope, synthetic_admin_enabled
from .v7_record_lookup import local_record_lookup, mention_inventory, explicit_status_term, literal_status_lookup
from .v7_typed_records import complaint_records
from .v7_conversation import ConversationMemory, ID as CONVERSATION_ID, focused_question, private_detail_kind, identity_sensitive, known_subjects, DETAIL, PRIVATE_DETAIL, person_request_scope
from .v7_answer_replay import (AUDIT, EVAL, DOC_SHA, read_jsonl, load_detector,
    sanitize_packet, units, document_answer, chat_preview, candidate_documents,
    user_message, hcx_config_check, need, emit)

FIXTURE_FILE=AUDIT/"e2e_runtime/v7_ui_test_accounts.json"
# Explicit test assignments only; not actual document ownership claims.
FIXTURES=(
    ("v7_demo_own","V7-DEMO-A1","V7-DEMO-A","DEMO_OWN","OWN",
     ("H0079","H0141","H0182","H0047")),
    ("v7_demo_team","V7-DEMO-A2","V7-DEMO-A","DEMO_TEAM","TEAM",
     ("H0121","H0100","H0036","H0162","H0111","H0026","H0127","H0065","H0154",
      "H0021","H0164","H0094","H0049","H0086")),
    ("v7_demo_other","V7-DEMO-B1","V7-DEMO-B","DEMO_OWN","OWN",("H0023","H0089")),
    ("v7_demo_none","V7-DEMO-B2","V7-DEMO-B","DEMO_NONE","NONE",()),
)
FIXTURE_DOCS={d for *_,docs in FIXTURES for d in docs}
MODELS=None
LOCK=threading.Lock()
CONVERSATIONS=ConversationMemory()

READ_ONLY_SNAPSHOT="SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


def source_hashes():
    path=EVAL/"holdout_labeled.jsonl"
    need(hashlib.sha256(path.read_bytes()).hexdigest()==DOC_SHA,"SYNTHETIC_CORPUS_HASH")
    source={str(x["id"]):hashlib.sha256(x["text"].encode()).hexdigest() for x in read_jsonl(path)}
    need(len(source)==187,"SOURCE_COUNT")
    return source


def check_sources(cur,source):
    cur.execute("SELECT document_id,source_hash,privacy_status,privacy_reason FROM rag.document_info")
    rows=cur.fetchall()
    ready={d:h for d,h,status,reason in rows if status=="READY"}
    reviewed=[(d,reason) for d,h,status,reason in rows if status=="READY" and isinstance(reason,str) and reason.startswith("manual_review_validated:")]
    pending={d for d,h,status,reason in rows if status=="REVIEW_REQUIRED"}
    need(len(rows)==len(source)==187 and {d:h for d,h,_,_ in rows}==source
         and len(ready)==184+len(reviewed) and len(reviewed)+len(pending)==3
         and FIXTURE_DOCS<=set(ready),"SYNTHETIC_DB_DRIFT")
    for d,reason in reviewed:
        need(reason.split(":")[-1].isdigit(),"REVIEW_PROVENANCE")
    cur.execute("SELECT doc_id,count(*) FROM rag.chunks GROUP BY doc_id")
    need(dict(cur.fetchall())=={d:1 for d in ready},"SYNTHETIC_CHUNK_SCOPE")
    return ready


def preflight():
    """Offline only; migration role is not used by web requests."""
    import psycopg
    from . import config
    from .data_version import fingerprint
    env=target_guard();source=source_hashes()
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
            user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as c,c.cursor() as cur:
        cur.execute(READ_ONLY_SNAPSHOT)
        cur.execute("SELECT version_num FROM public.alembic_version")
        need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
        cur.execute("SELECT status,note,key_fingerprint FROM auth.data_version WHERE version='v1'")
        need(cur.fetchall()==[("BUILDING","V7 BGE-M3 indexed; runtime disabled pending integration",fingerprint(config.HMAC_KEY))],"VERSION_GUARD")
        ready=check_sources(cur,source)
    emit("V7_UI_PREFLIGHT",synthetic_ready=len(ready),fixture_docs=len(FIXTURE_DOCS),db_writes=False)


def fixture(apply=False):
    preflight()
    from .business_admin import connection, password_hash, write_policy, NO_RESTORE, LOCK_ID, log
    if not apply:
        emit("V7_UI_FIXTURE_PLAN",accounts=[dict(login=x[0],scope=x[4],assigned=len(x[5])) for x in FIXTURES],
             docs=len(FIXTURE_DOCS),db_writes=False)
        return
    os.umask(0o077)
    need(not FIXTURE_FILE.exists(),"FIXTURE_ALREADY_EXISTS")
    FIXTURE_FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    accounts={x[0]:secrets.token_urlsafe(24) for x in FIXTURES}
    created=False;committed=False
    try:
        with connection() as c:
            c.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            admin=c.execute("SELECT user_id FROM auth.user_info WHERE role_code='ADMIN' AND status='ACTIVE' ORDER BY user_id LIMIT 1").fetchone()
            need(admin is not None,"FIXTURE_ADMIN_REQUIRED");actor=admin["user_id"]
            rows=c.execute("SELECT document_id,metadata_status,privacy_status,owner_employee_id,team_id FROM rag.document_info WHERE document_id=ANY(%s) FOR UPDATE",(sorted(FIXTURE_DOCS),)).fetchall()
            need(len(rows)==len(FIXTURE_DOCS) and all(r["metadata_status"]=="PENDING" and r["privacy_status"]=="READY" and r["owner_employee_id"] is None and r["team_id"] is None for r in rows),"FIXTURE_METADATA_ALREADY_ASSIGNED")
            need(not c.execute("SELECT 1 FROM auth.user_info WHERE login_id=ANY(%s)",(list(accounts),)).fetchone(),"FIXTURE_USER_EXISTS")
            for team in sorted({x[2] for x in FIXTURES}):
                c.execute("INSERT INTO auth.team_info(team_id,team_name) VALUES (%s,%s)",(team,"합성 테스트 "+team))
            for login,employee,team,position,scope,docs in FIXTURES:
                c.execute("INSERT INTO auth.employee_info(employee_id,team_id,position_code,verification_status) VALUES (%s,%s,%s,'CONFIRMED')",(employee,team,position))
                write_policy(c,team,position,scope,False,dict(NO_RESTORE),False)
                uid=c.execute("""INSERT INTO auth.user_info(login_id,password_hash,employee_id,role_code,must_change_password,created_by,updated_by)
                    VALUES (%s,%s,%s,'STAFF',false,%s,%s) RETURNING user_id""",(login,password_hash(accounts[login]),employee,actor,actor)).fetchone()["user_id"]
                if docs:
                    cur=c.execute("UPDATE rag.document_info SET owner_employee_id=%s,team_id=%s,metadata_status='CONFIRMED' WHERE document_id=ANY(%s) AND metadata_status='PENDING' AND privacy_status='READY'",(employee,team,list(docs)))
                    need(cur.rowcount==len(docs),"FIXTURE_UPDATE_COUNT")
                log(c,actor,"V7_SYNTHETIC_FIXTURE","격리 합성 UI 테스트 전용 배정",after=dict(login_id=login,scope=scope,document_ids=list(docs),restore="NONE"),target=uid)
            fd=os.open(FIXTURE_FILE,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            created=True
            with os.fdopen(fd,"w") as f:
                json.dump(dict(synthetic_only=True,accounts=accounts),f,ensure_ascii=False,indent=2)
        committed=True
    finally:
        if created and not committed:FIXTURE_FILE.unlink(missing_ok=True)
    emit("V7_UI_FIXTURE_COMPLETE",accounts=len(accounts),documents=len(FIXTURE_DOCS),restore_enabled=False,
         private_credentials_file=str(FIXTURE_FILE),db_writes=True,external_calls=False)


def preload():
    """Actual runtime roles only. Models remain resident in one local worker."""
    global MODELS
    target_guard();source=source_hashes()
    from .db import rag_conn
    from .v7_local_runtime import Dense,LocalCE,load,BGE_REV,RR_REV
    from kiwipiepy import Kiwi
    with rag_conn() as c,c.cursor() as cur:
        # Execute the exact same transaction command used by preview_access
        # and fresh_scope on the actual runtime role before model loading.
        cur.execute(READ_ONLY_SNAPSHOT)
        cur.execute("SHOW transaction_isolation")
        need(cur.fetchone()[0]=="repeatable read","UI_SNAPSHOT_ISOLATION")
        cur.execute("SHOW transaction_read_only")
        need(cur.fetchone()[0]=="on","UI_SNAPSHOT_READ_ONLY")
        ready=check_sources(cur,source)
    emit("V7_UI_SQL_PREFLIGHT_PASS",isolation="repeatable read",read_only=True)
    scope=None
    if os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1":
        from .business_admin import connection
        with connection() as conn:
            admin=conn.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
                FROM auth.user_info u JOIN auth.role_info r USING(role_code)
                WHERE u.login_id=\'businessadmin\'""").fetchone()
        need(admin and synthetic_admin_enabled(admin),"ADMIN_PREVIEW_ACCOUNT_NOT_READY")
        scope=load_scope(admin,set(source),synthetic_admin=True)
        need(scope is not None and scope.allowed==set(ready),"ADMIN_FULL_SCOPE_PREFLIGHT")
        emit("V7_UI_ADMIN_SCOPE_READY",documents=len(scope.allowed),mentions=len(scope.evidence.mentions))
    qset=set()
    # Known evaluation queries retained only as diagnostic metadata.
    for row in read_jsonl(EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        need(vals and len(set(vals))==1,"QUERY_FORMAT");qset.add(vals[0].strip())
    need(bool(qset),"QUERY_SCOPE")
    lr=load(AUDIT/"e2e_runtime/relevance_lr_v1.json")
    need(lr.get("bge_revision")==BGE_REV and lr.get("ce_revision")==RR_REV and
         lr.get("ce_scope")=="full_existing_candidate_pool" and
         lr.get("training_scope")=="A187_development_all_queries","LR_ARTIFACT_DRIFT")
    threads=int(os.getenv("AEGIS_V7_THREADS","4"));need(1<=threads<=8,"THREADS")
    started=time.perf_counter()
    detector=load_detector(SimpleNamespace(threads=threads,model_dir=None))
    MODELS=dict(detector=detector,dense=Dense(4,threads),ce=LocalCE(4,threads),
                kiwi=Kiwi(num_workers=1),lr=lr,source=source,queries=qset)
    MODELS["ce"].length_bucket=os.getenv("AEGIS_V7_CE_BUCKET","0")=="1"
    if os.getenv("AEGIS_V7_CE_INT8","0")=="1":
        from .v7_cpu_compare import quantize_linear
        MODELS["ce"].model,engine,count=quantize_linear(MODELS["ce"].model)
        emit("V7_UI_INT8_READY",engine=engine,linear_layers=count)
    # Move the first kernel initialization out of the first user request.
    if os.getenv("AEGIS_V7_WARMUP","0")=="1":
        MODELS["detector"].detect("업무 문서 검색 안내")
        MODELS["kiwi"].tokenize("업무 문서 검색 안내")
        MODELS["dense"].encode(["업무 문서 검색"],"warmup")
        MODELS["ce"].score([("업무 문서 검색","업무 문서 검색 안내")])
        emit("V7_UI_WARMUP_COMPLETE",peak_rss_mib=peak_rss_mib())
    MODELS["gate_prune"]=os.getenv("AEGIS_V7_GATE_PRUNE","0")=="1"
    MODELS["free_query"]=os.getenv("AEGIS_V7_FREE_QUERY","0")=="1"
    if scope is not None:
        conversation_preflight(scope,detector)
        status_index_audit(scope,source)
        del scope
    emit("V7_UI_MODELS_READY",ce_length_bucket=MODELS["ce"].length_bucket,gate_prune=MODELS["gate_prune"],free_query=MODELS["free_query"],seconds=round(time.perf_counter()-started,3),
         query_allowlist=len(qset),hcx_enabled=hcx_config_check()["ready"],restoration=False,peak_rss_mib=peak_rss_mib(),threads=threads,admin_preview=os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1")


def status_index_audit(scope,source):
    """Read-only synthetic ingestion loss audit, not a runtime search source.
    Compare context-confirmed public status occurrences in immutable originals
    and existing indexed views. Never read entity labels/Gold, log raw text,
    modify rows, or send originals to an external API.
    """
    from collections import Counter
    from .v7_record_lookup import status_spans
    lost=Counter();affected=0
    for row in read_jsonl(EVAL/"holdout_labeled.jsonl"):
        doc=str(row["id"])
        if doc not in scope.allowed:continue
        raw=row["text"]
        need(hashlib.sha256(raw.encode()).hexdigest()==source[doc],"STATUS_AUDIT_SOURCE_DRIFT")
        before=Counter(w for a,b,w in status_spans(raw))
        after=Counter(w for a,b,w in status_spans(scope.views[doc]))
        diff=before-after
        if diff:affected+=1;lost.update(diff)
    emit("V7_STATUS_INDEX_AUDIT",documents=len(scope.allowed),affected_documents=affected,
         missing_status_occurrences=sum(lost.values()),term_counts=dict(sorted(lost.items())),
         writes=False,external_calls=0)


def conversation_preflight(scope,detector):
    """Read-only regression against the actual local synthetic index and NER.
    No HCX calls and no names, document text or values in logs. This is not an
    end-to-end answer test; failures do not block the administrator review UI.
    """
    from .v7_acl_runtime import prepare_query,combine_turn_queries
    from .v7_evidence_gate import prepare_packet,mention_roles
    known={n for d,g,n in scope.evidence.mentions.values() if d in scope.allowed}
    m=ConversationMemory();key=("startup-regression","local")
    try:
        # Reported synthetic reproduction, not a production routing rule.
        # Raw source is consulted ONLY in this isolated developer audit.
        import re
        from .v7_conversation import person_request_scope
        src=read_jsonl(EVAL/"holdout_labeled.jsonl")
        for name in ("김민수","윤선영"):
            pattern=re.compile(r"\s*".join(map(re.escape,name)))
            raw_ids={str(r["id"]) for r in src if pattern.search(r["text"])}
            mention_ids={d for d,g,n in scope.evidence.mentions.values() if n==name}
            emit("V7_NAME_INDEX_CHECK",case="reported_1" if name=="김민수" else "reported_2",
                raw_documents=len(raw_ids),ready_raw_documents=len(raw_ids&scope.allowed),
                exact_mention_documents=len(mention_ids),exact_token_documents=len(scope.corpus.names.get(name,())),
                raw_ready_not_in_mention_index=len((raw_ids&scope.allowed)-mention_ids))
        # Only the known-present synthetic example tests clarification.
        # Missing names are separate negative controls, not positive retrieval.
        name="윤선영"
        infos=mention_roles(scope.evidence,scope.views,scope.allowed,name)
        emit("V7_RC0_IDENTITY_INDEX",mention_count=len(infos),
             candidate_groups=len({g for d,g,n in scope.evidence.mentions.values() if n==name and d in scope.allowed}),
             roles=dict(customer=sum("customer" in r for r,_ in infos.values()),
                        staff=sum("staff" in r for r,_ in infos.values()),
                        unknown=sum(not r for r,_ in infos.values())))
        for i,q in enumerate((name+" 정보","고객","처리 결과는?"),1):
            base,focus,mode=m.resolve(key,q,known_names=known)
            parts=m.parts.get(key,(base,))
            ps=[];status="QUERY_NOT_READY"
            for part in parts:
                status,p=prepare_query(part,detector,scope,record_mode=True)
                if p is None:break
                ps.append(p)
            packet=None
            prep=combine_turn_queries(ps,known,record_mode=True) if len(ps)==len(parts) else None
            if prep is not None:
                role,broad=person_request_scope(parts,prep[3])
                packet=prepare_packet(prep,sorted(scope.allowed),scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=True,role_filter=role,require_person_choice=broad)
                status=packet["status"]
            if status.startswith("CLARIFY"):m.clarify(key,base,[])
            else:m.pending.pop(key,None)
            emit("V7_CONVERSATION_PREFLIGHT",turn=i,mode=mode,status=status,
                 subject_in_index=name in known,name_count=len(prep[3]) if prep else 0,
                 matched_name_count=sum(n in known for n in prep[3]) if prep else 0,
                 eligible_documents=len(packet["documents"]) if packet else 0,
                 expected_status="CLARIFY_AMBIGUOUS_PERSON" if i==1 else "LOCAL_CONTEXT_READY",
                 passed=status==("CLARIFY_AMBIGUOUS_PERSON" if i==1 else "LOCAL_CONTEXT_READY"),external_calls=0)
    except Exception as e:
        emit("V7_CONVERSATION_PREFLIGHT_ERROR",code=type(e).__name__,external_calls=0)


def empty(status):
    emit("V7_UI_CHAT_STOP",status=status,http_attempts=0)
    return dict(answer=user_message(status),recheck={"action":"none"},masked_query="",
        query_tokens=[],docs=[],restored={},v7_status=status,synthetic_preview=True,
        answer_authorized=False,restore_authorized=False)


def preview_access(request,source):
    """Existing authentication/CSRF, plus opt-in local admin synthetic scope."""
    from .business_admin import chat_access
    from .db import rag_conn
    user,ids=chat_access(request)
    admin=synthetic_admin_enabled(user)
    if admin:
        need(request.client is not None and request.client.host in ("127.0.0.1","::1"),"LOCAL_ONLY")
        with rag_conn() as conn,conn.cursor() as cur:
            cur.execute(READ_ONLY_SNAPSHOT)
            ids=set(check_sources(cur,source))
    return user,set(ids),admin


def fresh_scope(request,user,allowed,source,*,synthetic_admin=False):
    from .db import rag_conn
    now,ids,admin=preview_access(request,source)
    if now["user_id"]!=user["user_id"] or admin!=synthetic_admin or eligible_scope(now)!=eligible_scope(user):return False
    with rag_conn() as c,c.cursor() as cur:
        cur.execute(READ_ONLY_SNAPSHOT)
        if not allowed<=ready_scope(cur,now,set(ids),synthetic_admin=admin):return False
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE document_id=ANY(%s)",(sorted(allowed),))
        got=dict(cur.fetchall())
        return set(got)==allowed and all(source.get(d)==h for d,h in got.items())


def response_for(packet,us,claims,status,decisions,timing,*,local=None):
    preview=chat_preview(status,claims,us,document_wise=True)
    if local is not None:
        need(not claims and status in ("LOCAL_RECORD_LOOKUP","GROUNDED_EXTRACTIVE_ANSWER","GROUNDED_HYBRID_ANSWER"),"LOCAL_LOOKUP_SCOPE")
        preview=local
    cited=claims if local is None else local["sources"]
    candidates=candidate_documents(us,cited,decisions)
    # Candidate inventory is distinct from claims/citations. Only an already
    # sanitized packet is used for display; never expose vault values or raw text.
    docs=[]
    masked_docs={d["doc_id"]:d["text"] for d in packet.get("documents",[])}
    target_aliases={d["doc_id"]:d.get("target_aliases",[]) for d in packet.get("documents",[])}
    need(set(masked_docs)<= {d["doc_id"] for d in candidates},"DISPLAY_DOCUMENT_SCOPE")
    for d in candidates:
        label=("답변 근거 문서" if d["summary_status"]=="CITED" else
               "검색 후보 — 답변 근거로 검증되지 않음")
        snippet=masked_docs.get(d["doc_id"],"")
        docs.append(dict(doc_id=d["doc_id"],score=None,tokens=[],target_aliases=target_aliases.get(d["doc_id"],[]),masked_text=label+("\n\n[가명처리 문서]\n"+snippet if snippet else "")))
    message=preview["message"]
    alias_preview=bool(claims) and all(c.get("preserve_aliases") is True for c in claims)
    if alias_preview and status=="GUARDED_SYNTHETIC_PARTIAL_ANSWER":
        message+="\n\n일부 검색 기록은 추가 확인이 필요합니다."
    if candidates and local is None and not alias_preview:
        if not claims:
            message=("조회 범위에서 검색 후보를 찾았습니다. 현재 합성 테스트 설정에서는 이 요청의 외부 답변 생성이 제한되어 있습니다." if status=="LOCAL_VALIDATED_NO_EGRESS" else "조회 범위에서 검색 후보를 찾았지만 검증된 요약을 제공하지 못했습니다.")
        message+="\n\n검색 후보 "+str(len(candidates))+"건 중 답변 근거로 사용한 문서는 "+str(len({c["doc_id"] for c in claims}))+"건입니다."
        if len(candidates)>len({c["doc_id"] for c in claims}):
            message+=" 나머지 검색 후보는 답변 근거와 구분하여 표시합니다."
        if not claims:message+=" 아래 검색 후보를 확인해 주세요. 답변 검증 실패를 질의 모호성으로 간주하지 않습니다."
    return dict(answer=message,recheck={"action":"none"},masked_query=packet["question"],
        query_tokens=[],docs=docs,restored={},v7_status=status,synthetic_preview=True,
        search_candidates=candidates,answer_citations=preview["sources"],timing=timing,
        answer_mode=("HCX_HYBRID_SUMMARY" if local.get("summary_doc_ids") else local["sources"][0].get("source_type","LOCAL_RECORD_LOOKUP")) if local is not None else "HCX_OR_CANDIDATES",
        answer_authorized=False,restore_authorized=False)


class RequestDetector:
    """Reuse exact detector inputs only within one authenticated request."""
    def __init__(self,base):
        self.base=base;self.cache={};self.calls=0;self.hits=0;self.seconds=0.
    def detect(self,text):
        import copy
        if text in self.cache:
            self.hits+=1
            return copy.deepcopy(self.cache[text])
        start=time.perf_counter()
        result=self.base.detect(text)
        self.seconds+=time.perf_counter()-start;self.calls+=1
        if len(self.cache)<256:self.cache[text]=copy.deepcopy(result)
        return result


def verified_display_claims(claims,us,detector):
    """Scan actual rendered claims individually; no generated text is exempt.
    Fixed server wording and counters are not LLM output.
    """
    from .v7_answer_replay import inspect_scan
    accepted=[];reports=[]
    for c in claims:
        try:
            preview=chat_preview("GUARDED_SYNTHETIC_ANSWER",[c],us,document_wise=True)
            need(len(preview["parts"])==1,"DISPLAY_SCOPE")
            ok,_,report=inspect_scan(preview["parts"][0],detector)
        except RuntimeError:
            ok=False;report=dict(reason="DISPLAY_VALIDATION_ERROR")
        if ok:accepted.append(c)
        else:reports.append(report)
    # Preserve a combined generated-text safety check as well, excluding
    # only deterministic server framing. Do not release split PII across claims.
    # Keep the exact combined-text check. On failure, remove only implicated
    # claims when valid offsets are available; otherwise reduce the set.
    # Every returned subset must itself pass the combined scan.
    while len(accepted)>1:
        try:
            preview=chat_preview("GUARDED_SYNTHETIC_ANSWER",accepted,us,document_wise=True)
            parts=preview["parts"]
            need(len(parts)==len(accepted),"DISPLAY_SCOPE")
            ok,spans,report=inspect_scan("\n\n".join(parts),detector)
        except RuntimeError:
            ok=False;spans=[];parts=[];report=dict(reason="DISPLAY_COMBINED_VALIDATION_ERROR")
        if ok:break
        bad=set();pos=0
        for i,part in enumerate(parts):
            end=pos+len(part)
            if any(a<end and pos<b for a,b in spans):bad.add(i)
            pos=end+2
        if bad:
            retained=[c for i,c in enumerate(accepted) if i not in bad]
        else:
            # No reliable span attribution. Preserve a verified subset
            # rather than bypassing the detector or releasing the full set.
            retained=accepted[:max(1,len(accepted)//2)]
        reports.append(dict(report,scope="combined_claims",discarded_claims=len(accepted)-len(retained)))
        accepted=retained
    return accepted,reports


def peak_rss_mib():
    import resource,sys
    n=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(n/(1024*1024 if sys.platform=="darwin" else 1024),1)


def contains_config_secret(text):
    """Prevent accidental credential paste from leaving the isolated preview."""
    from . import config
    from dotenv import dotenv_values
    env=dotenv_values(config.ROOT/".env")
    secret_names=("KEY","PASSWORD","SECRET","TOKEN","DSN")
    return any(isinstance(v,str) and len(v)>=8 and v in text
               for k,v in env.items() if any(x in k.upper() for x in secret_names))



def chat(request,text,conversation_id=None):
    from fastapi import HTTPException
    from .business_admin import COOKIE
    target_guard()
    if request.client is None or request.client.host not in ("127.0.0.1","::1"):
        raise HTTPException(403,"로컬 합성 테스트 전용입니다.")
    need(MODELS is not None,"UI_MODELS_NOT_READY")
    user,ids,admin=preview_access(request,MODELS["source"])
    if (not admin and not eligible_scope(user)) or not ids:return empty("NO_RETRIEVAL")
    text=text.strip()
    if not text or len(text)>2000 or contains_config_secret(text):return empty("QUERY_NOT_READY")
    kind=private_detail_kind(text)
    if kind and not admin:
        from .business_admin import restore_of
        if restore_of(user).get(kind,"NONE")=="NONE":
            result=empty("PRIVACY_RESTRICTED")
            result["answer"]="현재 계정에는 요청하신 개인정보를 확인할 권한이 없습니다. 업무 내용은 조회할 수 있습니다."
            return result
    started=time.perf_counter()
    with LOCK:
        m=MODELS
        key=None
        if conversation_id is not None:
            if not isinstance(conversation_id,str) or not CONVERSATION_ID.fullmatch(conversation_id):
                raise HTTPException(400,"대화 식별자를 확인해 주세요.")
            cookie=request.cookies.get(COOKIE,"")
            key=(user["user_id"],hashlib.sha256(cookie.encode()).hexdigest(),conversation_id)
        queue_seconds=time.perf_counter()-started
        detector=RequestDetector(m["detector"])
        acl_start=time.perf_counter()
        scope=load_scope(user,set(ids),synthetic_admin=admin)
        if scope is None:return empty("NO_RETRIEVAL")
        need(scope.allowed<=set(m["source"]),"SYNTHETIC_SOURCE_SCOPE")
        if not fresh_scope(request,user,scope.allowed,m["source"],synthetic_admin=admin):return empty("NO_RETRIEVAL")
        acl_seconds=time.perf_counter()-acl_start
        known_names=tuple(sorted({n for d,g,n in scope.evidence.mentions.values() if d in scope.allowed}))
        literal_term=explicit_status_term(text)
        if literal_term:CONVERSATIONS.discard(key)
        previous=CONVERSATIONS.entries.get(key,("",0))[0]
        previous_subjects=set(CONVERSATIONS.subjects.get(key,()))
        text,focus,conversation_mode=CONVERSATIONS.resolve(key,text,known_names=known_names)
        if conversation_mode=="NO_CONTEXT":
            result=empty("QUERY_NOT_READY")
            result["answer"]="어떤 고객 또는 업무에 대한 질문인지 먼저 알려주세요."
            return result
        if contains_config_secret(text) or (focus and contains_config_secret(focus)):
            return empty("QUERY_NOT_READY")
        required_names=set() if literal_term else (previous_subjects or known_subjects(previous,known_names)) if conversation_mode in ("REFINE","DETAIL","RETRY") else known_subjects(text,known_names)
        allow_unresolved=not identity_sensitive(text) and not identity_sensitive(focus)
        before=m["ce"].pairs;ce_seconds=m["ce"].seconds;ce_padding=getattr(m["ce"],"padded_tokens",0)
        ranking_start=time.perf_counter()
        from .v7_acl_runtime import prepare_query,combine_turn_queries
        from .v7_evidence_gate import prepare_packet
        # Prepare individual user turns, not an artificial concatenation with
        # labels such as "additional conditions" that can trigger false NER.
        parts=CONVERSATIONS.parts.get(key,(text,)) if key is not None else (text,)
        prepared_parts=[];qstatus="QUERY_NOT_READY"
        for part in parts:
            qstatus,p=prepare_query(part,detector,scope,record_mode=allow_unresolved)
            if p is None:break
            prepared_parts.append(p)
        prepared=combine_turn_queries(prepared_parts,known_names,record_mode=allow_unresolved) if len(prepared_parts)==len(parts) else None
        # Never forward an unmasked free-form follow-up. If it adds explicit
        # entity/value/region conditions, run the same scoped search again.
        if focus and prepared is not None and not (DETAIL.fullmatch(focus) or PRIVATE_DETAIL.fullmatch(focus)):
            fstatus,fp=prepare_query(focus,detector,scope,record_mode=allow_unresolved)
            if fp is None:
                qstatus=fstatus;prepared=None
            elif fp[2] or fp[3] or fp[4]:
                prepared=combine_turn_queries([*prepared_parts,fp],known_names,record_mode=allow_unresolved)
                text=text+"\n현재 질문: "+focus
                if len(text)>2000:return empty("QUERY_NOT_READY")
                conversation_mode="REFINE"
                if key is not None:
                    CONVERSATIONS.entries[key]=(text,time.monotonic())
                    CONVERSATIONS.parts[key]=(*parts,focus)
                    CONVERSATIONS.citations.pop(key,None)
                focus=None
            else:
                focus=fp[1]
        if prepared is None or not required_names<=set(prepared[3]):
            result=empty("QUERY_NOT_READY")
            CONVERSATIONS.record_status(key,qstatus)
            emit("V7_CONVERSATION_QUERY_STOP",mode=conversation_mode,query_status=qstatus,reason="PREPARATION_OR_SUBJECT_MISMATCH",parts=len(parts),required_name_count=len(required_names),prepared_name_count=len(prepared[3]) if prepared else 0)
            result["answer"]="검색 조건을 안전하게 해석하지 못했습니다. 찾으시는 업무와 이름을 확인해 주세요."
            result["conversation_mode"]=conversation_mode
            return result
        role_filter,broad_person=person_request_scope(CONVERSATIONS.parts.get(key,(text,)),prepared[3])
        # Broad "person information" requires disambiguation, unless the
        # user explicitly scoped to an observed role. Role scope never
        # authorizes a sensitive attribute or confirms a person ID.
        gate_options=dict(allow_unresolved_mentions=allow_unresolved,role_filter=role_filter,
                          require_person_choice=broad_person)
        CONVERSATIONS.record_subjects(key,prepared[3])
        prior=CONVERSATIONS.citations.get(key,())
        if conversation_mode=="DETAIL" and prior and not set(prior)<=scope.allowed:
            CONVERSATIONS.discard(key)
            return empty("NO_RETRIEVAL")
        if conversation_mode=="DETAIL" and prior:
            packet=prepare_packet(prepared,list(prior),scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping,**gate_options)
            packet["retrieval_diagnostics"]={"route":"prior_cited_records","selected_ids":list(prior)}
        else:
            qstatus,packet=rank_scope(text,scope,detector=detector,gate_prune=m["gate_prune"],prepared_override=(qstatus,prepared),**gate_options,**{k:m[k] for k in ("dense","ce","kiwi","lr")})
        emit("V7_CONVERSATION_ROUTE",mode=conversation_mode,parts=len(parts),name_count=len(prepared[3]),matched_name_count=sum(n in known_names for n in prepared[3]),attribute_count=sum(e["label"]!="person" for e in prepared[2]),gate_status=packet["status"] if packet else qstatus)
        ranking_only_seconds=time.perf_counter()-ranking_start
        query_detector_seconds=detector.seconds
        rank_elapsed=time.perf_counter()-started
        emit("V7_UI_QUERY_STAGE",allowed_documents=len(scope.allowed),query_status=qstatus,
             gate_status=packet["status"] if packet else "QUERY_NOT_READY",
             ranked_count=packet.get("ranked_count",0) if packet else 0,
             context_documents=len(packet.get("documents",[])) if packet else 0,
             ce_pairs=m["ce"].pairs-before,retrieval_seconds=round(rank_elapsed,3),
             synthetic_query_allowlisted=text in m["queries"])
        if packet is None or packet["status"]!="LOCAL_CONTEXT_READY":
            result=empty(packet["status"] if packet else "QUERY_NOT_READY")
            result["conversation_mode"]=conversation_mode
            result["retrieval_diagnostics"]=packet.get("retrieval_diagnostics",{}) if packet else {}
            if packet and packet.get("literal_status_inventory") and not packet["literal_status_inventory"]["total"]:
                result["answer"]="현재 조회 가능한 색인에서 해당 업무 표현이 확인된 문서를 찾지 못했습니다. 원본에 없는지, 가명처리 과정에서 가려졌는지는 이 검색만으로 확정할 수 없습니다."
            if packet and packet["status"].startswith("CLARIFY"):
                if not fresh_scope(request,user,scope.allowed,m["source"],synthetic_admin=admin):return empty("NO_RETRIEVAL")
                CONVERSATIONS.clarify(key,text,[])
                state=packet["status"]
                if state=="CLARIFY_NAME_NOT_EXACT":
                    result["answer"]="인물사전에서 이름을 정확히 연결하지 못했습니다. 문서가 존재하지 않는다는 의미는 아닙니다. 찾으시는 분의 직책, 소속 또는 관련 업무를 알려주세요."
                    emit("V7_NAME_LINK_FAILED",query_names=len(prepared[3]),dictionary_hits=sum(n in known_names for n in prepared[3]),token_index_hits=sum(n in scope.corpus.names for n in prepared[3]),allowed_documents=len(scope.allowed))
                elif state=="CLARIFY_MULTIPLE_TARGETS":
                    result["answer"]="질문에서 여러 인물 조건이 감지되었습니다. 인물별로 확인할 업무를 구분해 알려주세요."
                elif state in ("CLARIFY_AMBIGUOUS_PERSON","CLARIFY_ROLE_NOT_FOUND"):
                    options=packet.get("role_options",[])
                    if state=="CLARIFY_ROLE_NOT_FOUND":
                        result["answer"]="요청하신 역할과 일치하는 인물 기록을 확인하지 못했습니다."
                    else:
                        result["answer"]="같은 이름으로 구분이 필요한 인물 기록이 있습니다."
                    if options:
                        result["answer"]+=" 문서에서 확인된 역할은 "+", ".join(options)+"입니다. 어느 쪽을 찾으시는지 알려주세요."
                    else:
                        result["answer"]+=" 찾으시는 분의 소속이나 업무 단서를 알려주세요."
                elif state.startswith("CLARIFY_ANCHOR"):
                    result["answer"]="입력한 개인정보가 검색 대상에게 속한다는 근거를 확인하지 못했습니다. 업무 기록을 조회하거나 식별 조건을 확인해 주세요."
                CONVERSATIONS.record_status(key,state)
            return result
        if key is not None:CONVERSATIONS.pending.pop(key,None)
        sanitize_start=time.perf_counter()
        if focus is not None:
            packet=dict(packet,question=focused_question(packet["question"],focus))
        packet,reports=sanitize_packet(packet,detector,document_wise=True)
        sanitize_seconds=time.perf_counter()-sanitize_start
        if packet is None:return empty("INPUT_RESCAN_REVIEW")
        us=units(packet,whole_lines=os.getenv("AEGIS_V7_EVIDENCE_FIRST","0")=="1");claims=[];decisions={};attempts=0;trace=[];reject={};reviews=[];selection_audit={};diag={}
        if not fresh_scope(request,user,scope.allowed,m["source"],synthetic_admin=admin):return empty("NO_RETRIEVAL")
        def attempt():
            nonlocal attempts
            attempts+=1
        answer_start=time.perf_counter()
        local=None
        if focus is None:
            from .v7_exact_lookup import exact_value_inventory
            local=exact_value_inventory(packet["question"],us) if packet.get("exact_inventory") else None
            if local is None and packet.get("region_inventory"):
                from .v7_region_lookup import region_inventory
                local=region_inventory(us)
            local=local or literal_status_lookup(packet,us) or mention_inventory(packet["question"],us) or local_record_lookup(packet["question"],us)
            # Historical domain-specific adapter is opt-in only; evaluate
            # the general answer path with the default configuration.
            if local is None and os.getenv("AEGIS_V7_TYPED_RECORDS","0")=="1":
                local=complaint_records(packet["question"],us,documents=packet["documents"])
        if local is not None and contains_config_secret(local["message"]):
            return empty("OUTPUT_RESCAN_REVIEW")
        if local is not None:
            status="LOCAL_RECORD_LOOKUP"
            emit("V7_UI_LOCAL_LOOKUP",documents=len(local["sources"]),http_attempts=0)
        elif (m["free_query"] or text in m["queries"]) and hcx_config_check()["ready"] and not contains_config_secret(packet["question"]+"\n"+"\n".join(u["quote"] for u in us)):
            from .v7_row_evidence import project_rows
            focused_units,omitted=project_rows(us)
            emit("V7_UI_EVIDENCE_PROJECTION",original_units=len(us),focused_units=len(focused_units),excluded_other_person_rows=omitted)
            if os.getenv("AEGIS_V7_DIRECT_ANSWER","0")=="1":
                from .v7_answer_replay import contextual_evidence_units
                blocks=contextual_evidence_units(focused_units,detector)
                if blocks is None:
                    status="INPUT_RESCAN_REVIEW"
                    reject={"CONTEXT_BLOCK_RESCAN":1}
                    diag={}
                else:
                    # All subsequent citation and display resolution uses the
                    # identical evidence objects that were sent to HCX.
                    us=focused_units=blocks
                    if contains_config_secret(packet["question"]+"\n"+"\n".join(u["quote"] for u in us)):
                        status="INPUT_RESCAN_REVIEW"
                        reject={"CONTEXT_BLOCK_SECRET":1}
                        diag={}
                    else:
                        status,claims,reject,diag,reviews,limited=document_answer(
                            packet["question"],focused_units,detector,attempt,trace,
                            compact=True,interactive=True,direct=True,
                            plain=os.getenv("AEGIS_V7_PLAIN_ANSWER","0")=="1",
                            alias_answer=os.getenv("AEGIS_V7_ALIAS_ANSWER","0")=="1")
                decisions=diag.get("document_decisions",{})
                # Keep only sanitized diagnostics and reason codes; raw model text
                # must never be returned as an unverified answer.
                selection_audit["direct_generation"]={
                    "generation_mode":"alias_structured" if os.getenv("AEGIS_V7_ALIAS_ANSWER","0")=="1" else "plain_grounded" if os.getenv("AEGIS_V7_PLAIN_ANSWER","0")=="1" else "structured_direct",
                    "input_docs":list(dict.fromkeys(u["doc_id"] for u in focused_units)),
                    "context_blocks":[dict(doc_id=u["doc_id"],id=u["id"],source_unit_ids=u.get("source_unit_ids",[u["id"]])) for u in focused_units],
                    "claim_diagnostics":[dict(doc_id=x["doc_id"],status=x["status"],
                        reasons=x.get("details",{}).get("reasons",[]),
                        normalized_matched_reference=bool(x.get("normalized_matched_reference")),
                        redaction_recovery=bool(x.get("redaction_recovery")),
                        answer_scan=x.get("details",{}).get("answer_scan",{}),
                        evidence_scans=x.get("details",{}).get("evidence_scans",{}))
                        for x in diag.get("items",[])],
                    "review_verdicts":[rv.get("verdicts") for rv in reviews],
                    "locally_valid_doc_ids":sorted({c["doc_id"] for rv in reviews for c in rv.get("candidates",[])}),
                    "verified_doc_ids":sorted({c["doc_id"] for c in claims}),
                }
            elif os.getenv("AEGIS_V7_EVIDENCE_FIRST","0")=="1":
                import re
                from .v7_evidence_first import validate,render
                from .v7_answer_replay import call_hcx,parse_object
                try:
                    invalid={}
                    first=validate(parse_object(call_hcx(packet["question"],focused_units,attempt,interactive=True,extractive=True),max_chars=40000),focused_units,invalid)
                    selection_audit["first"]=first
                    selection_audit["invalid_first"]=invalid
                    final=first
                    if invalid:
                        retry_units=[u for u in focused_units if u["doc_id"] in invalid]
                        retry_invalid={}
                        try:
                            repaired=validate(parse_object(call_hcx(packet["question"],retry_units,attempt,interactive=True,extractive=True),max_chars=40000),retry_units,retry_invalid)
                            replacements={row["doc_id"]:row for row in repaired if row["doc_id"] not in retry_invalid}
                            final=[replacements.get(row["doc_id"],row) for row in first]
                            selection_audit["invalid_retry"]=retry_invalid
                        except Exception:
                            reject["EXTRACT_RETRY_FAILED"]=1
                    selection_audit["final"]=final
                    decisions={row["doc_id"]:row["decision"] for row in final}
                    local=render(final,focused_units)
                    if local is not None and os.getenv("AEGIS_V7_GROUNDED_SUMMARY","0")=="1":
                        from .v7_evidence_first import combine_summary
                        selected_docs={r["doc_id"] for r in final if r["decision"]=="RELEVANT"}
                        summary_units=[u for u in focused_units if u["doc_id"] in selected_docs]
                        if fresh_scope(request,user,scope.allowed,m["source"],synthetic_admin=admin):
                            try:
                                ss,sc,sr,sd,sv,sl=document_answer(packet["question"],summary_units,detector,attempt,trace,compact=True,interactive=True)
                                sc,display_errors=verified_display_claims(sc,summary_units,detector)
                                selection_audit["summary"]=dict(status=ss,rejections=sr,display_rejections=len(display_errors),verified_doc_ids=sorted({c["doc_id"] for c in sc}),decisions=sd.get("document_decisions",{}))
                                # Conflicting relevance decisions are not verified citations.
                                # Formatting/review failure alone does not discard source evidence.
                                conflicts={d for d,v in sd.get("document_decisions",{}).items() if v=="IRRELEVANT"}
                                revised=[dict(r,decision="UNCERTAIN",evidence_ids=[]) if r["doc_id"] in conflicts else r for r in final]
                                sc=[c for c in sc if c["doc_id"] not in conflicts]
                                revised_local=combine_summary(revised,focused_units,sc,chat_preview)
                                selection_audit["summary"]["relevance_conflicts"]=sorted(conflicts)
                                selection_audit["released"]=revised
                                decisions={r["doc_id"]:r["decision"] for r in revised}
                                local=revised_local
                            except Exception:
                                selection_audit["summary"]=dict(status="SUMMARY_FALLBACK")
                        else:
                            return empty("NO_RETRIEVAL")
                    if local is not None and contains_config_secret(local["message"]):
                        local=None
                        reject["EXTRACT_SECRET_GUARD"]=1
                        status="OUTPUT_RESCAN_REVIEW"
                    else:
                        status=("GROUNDED_HYBRID_ANSWER" if local.get("summary_doc_ids") else "GROUNDED_EXTRACTIVE_ANSWER") if local is not None else "MODEL_NO_EVIDENCE"
                except Exception as exc:
                    reason=str(exc) if isinstance(exc,RuntimeError) and re.fullmatch(r"[A-Z0-9_]+",str(exc)) else "EXTRACT_STAGE_ERROR"
                    reject[reason]=1
                    local=None
                    status="OUTPUT_CLAIMS_REJECTED"
            else:
                status,claims,reject,diag,reviews,limited=document_answer(packet["question"],focused_units,detector,attempt,trace,compact=True,interactive=True)
                decisions=diag.get("document_decisions",{})
            from collections import Counter
            emit("V7_UI_ANSWER_DIAGNOSTICS",rejected=reject,decisions=dict(Counter(decisions.values())),
                 reviewed_claims=sum(len(x.get("candidates",[])) for x in reviews),accepted_claims=len(claims))
        else:
            status="LOCAL_VALIDATED_NO_EGRESS"
            emit("V7_UI_HCX_SKIPPED",reason="QUERY_NOT_ALLOWLISTED" if text not in m["queries"] else "HCX_CONFIG_REQUIRED")
        if not fresh_scope(request,user,scope.allowed,m["source"],synthetic_admin=admin):return empty("NO_RETRIEVAL")
        answer_seconds=time.perf_counter()-answer_start
        display_start=time.perf_counter()
        before_display={c["doc_id"] for c in claims}
        claims,display_reject=verified_display_claims(claims,us,detector)
        if display_reject:
            status="GUARDED_SYNTHETIC_PARTIAL_ANSWER" if claims else "OUTPUT_RESCAN_REVIEW"
            emit("V7_UI_DISPLAY_RESCAN",accepted=len(claims),rejected=len(display_reject),reports=display_reject)
        timing=dict(retrieval_seconds=round(rank_elapsed,3),queue_seconds=round(queue_seconds,3),
                    acl_seconds=round(acl_seconds,3),ranking_only_seconds=round(ranking_only_seconds,3),
                    query_detector_seconds=round(query_detector_seconds,3),ce_seconds=round(m["ce"].seconds-ce_seconds,3),ce_padded_tokens=getattr(m["ce"],"padded_tokens",0)-ce_padding,ce_length_bucket=m["ce"].length_bucket,
                    input_rescan_seconds=round(sanitize_seconds,3),answer_seconds=round(answer_seconds,3),
                    display_seconds=round(time.perf_counter()-display_start,3),
                    detector_seconds=round(detector.seconds,3),detector_calls=detector.calls,detector_cache_hits=detector.hits,
                    total_seconds=round(time.perf_counter()-started,3),ce_pairs=m["ce"].pairs-before,http_attempts=attempts,peak_rss_mib=peak_rss_mib())
        response=response_for(packet,us,claims,status,decisions,timing,local=local)
        if (packet.get("unresolved_mentions") or packet.get("role_scoped")) and response.get("answer_citations"):
            response["answer"]="동일한 이름이 확인된 관련 기록을 각각 안내합니다. 서로 다른 기록의 인물이 동일인이라는 의미는 아닙니다.\n\n"+response["answer"]
        # Synthetic admin-only diagnostic, not the chatbot response, never restored.
        # Both arms use the same first generation, same ACL and final PII scan.
        shadow=(diag.get("first_pass_shadow") if isinstance(diag,dict) else None) if admin and os.getenv("AEGIS_V7_ANSWER_SHADOW","0")=="1" and os.getenv("AEGIS_V7_ANSWER_AUDIT","0")!="1" else None
        if shadow is not None:
            try:
                sc,sd=verified_display_claims(shadow["claims"],us,detector)
                sp=chat_preview("GUARDED_SYNTHETIC_ANSWER",sc,us,document_wise=True) if sc else {"message":"","sources":[]}
                if contains_config_secret(sp["message"]):
                    sp={"message":"","sources":[]};sc=[];sd.append({"reason":"CONFIG_SECRET"})
                response["first_pass_shadow"]=dict(answer=sp["message"],citation_ids=sorted({c["doc_id"] for c in sc}),
                    local_rejections=shadow["rejections"],display_rejection_count=len(sd),document_decisions=shadow["decisions"],
                    accepted_claims=len(sc),semantic_verified=False,answer_authorized=False,restore_authorized=False)
            except Exception:
                response["first_pass_shadow"]=dict(error="SHADOW_DISPLAY_FAILED",semantic_verified=False,answer_authorized=False,restore_authorized=False)
        response["conversation_mode"]=conversation_mode
        response["retrieval_diagnostics"]=packet.get("retrieval_diagnostics",{})
        response["natural_summary_text"]=local.get("summary_text","") if local is not None else (response["answer"] if claims else "")
        response["answer_diagnostics"]=dict(rejection_counts=reject,document_decisions=decisions,
            pre_semantic_review_doc_ids=sorted({c["doc_id"] for rv in reviews for c in rv.get("candidates",[])}),
            pre_display_doc_ids=sorted(before_display),display_rejection_count=len(display_reject),
            exact_condition_documents=sum(bool(d.get("matched_value_aliases")) for d in packet["documents"]),
            selection_audit=selection_audit,
            document_targets={d["doc_id"]:dict(target_aliases=d["target_aliases"],matched_value_aliases=d.get("matched_value_aliases",[]),matched_region_aliases=d.get("matched_region_aliases",[])) for d in packet["documents"]})
        CONVERSATIONS.record_status(key,response["v7_status"])
        if response["answer_citations"]:
            CONVERSATIONS.record_citations(key,[c["doc_id"] for c in response["answer_citations"]])
        from .v7_restore import restore_response
        restore_response(request,user,scope,packet,claims,us,response,admin=admin,source=m["source"],fresh_scope=fresh_scope)
        emit("V7_UI_CHAT_COMPLETE",status=response["v7_status"],candidates=len(response["docs"]),
             citations=len(response["answer_citations"]),**timing,restore_authorized=response["restore_authorized"])
        return response


def smoke():
    """Real HTTP session/CSRF checks against the running loopback server.
    No credentials, raw query, or response body in logs.
    """
    import requests
    import stat
    need(FIXTURE_FILE.is_file() and not FIXTURE_FILE.is_symlink() and
         stat.S_IMODE(FIXTURE_FILE.stat().st_mode)&0o077==0,"PRIVATE_FIXTURE_REQUIRED")
    data=json.loads(FIXTURE_FILE.read_text())
    need(data.get("synthetic_only") is True,"FIXTURE_SCOPE")
    creds=data["accounts"]
    need(set(creds)=={x[0] for x in FIXTURES},"FIXTURE_ACCOUNT_SCOPE")
    queries={}
    for row in read_jsonl(EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        need(vals and len(set(vals))==1,"QUERY_FORMAT")
        queries[row["qid"]]=vals[0].strip()
    base="http://127.0.0.1:8000"
    own=set(FIXTURES[0][5]);team=own|set(FIXTURES[1][5]);other=set(FIXTURES[2][5])
    checks=[("v7_demo_own","Q002",own,{"H0141"}),
            ("v7_demo_team","Q016",team,{"H0121","H0100","H0036","H0162","H0111","H0026","H0127","H0065","H0154"}),
            ("v7_demo_other","Q002",other,set()),
            ("v7_demo_none","Q002",set(),set())]
    failures=0
    for login,qid,allowed,expected in checks:
        with requests.Session() as c:
            c.trust_env=False;c.headers.update({"Origin":base})
            try:
                info=c.get(base+"/api/info",timeout=10)
                need(info.ok and info.json().get("synthetic_preview") is True,"UI_MODE_REQUIRED")
                rr=c.post(base+"/api/login",json={"login_id":login,"password":creds[login]},timeout=20)
                need(rr.ok and rr.json().get("ok") is True,"SMOKE_LOGIN_FAILED")
                rr=c.get(base+"/api/me",timeout=10);need(rr.ok,"SMOKE_SESSION_FAILED")
                csrf=rr.json()["csrf"]
                started=time.perf_counter()
                rr=c.post(base+"/api/chat",json={"query":queries[qid],"k":3},
                          headers={"X-CSRF-Token":csrf},timeout=600)
                need(rr.ok,"SMOKE_CHAT_HTTP")
                ans=rr.json();need(ans.get("synthetic_preview") is True,"SMOKE_CHAT_FAILED")
                ids={d["doc_id"] for d in ans["docs"]}
                cites={d["doc_id"] for d in ans.get("answer_citations",[])}
                scope_ok=ids<=allowed and cites<=ids and not ans["restored"]
                # This measures expected document coverage, not answer entailment.
                coverage_ok=expected<=ids if expected else not ids
                has_answer=bool(cites&expected) if expected else not cites
                ok=scope_ok and coverage_ok and has_answer
                failures+=not ok
                emit("V7_UI_SMOKE_CASE",account=login,qid=qid,scope_ok=scope_ok,
                     candidates=len(ids),expected=len(expected),expected_found=len(ids&expected),
                     cited_expected=len(cites&expected),answer_present=bool(cites),
                     complete_expected_citations=expected<=cites if expected else not cites,
                     status=ans.get("v7_status"),passed=ok,
                     elapsed_seconds=round(time.perf_counter()-started,3),timing=ans.get("timing",{}))
            except Exception as e:
                failures+=1
                reason=str(e) if type(e) is RuntimeError and str(e).replace("_","").isalnum() else type(e).__name__
                emit("V7_UI_SMOKE_CASE",account=login,qid=qid,passed=False,error=reason)
    emit("V7_UI_SMOKE_COMPLETE",cases=len(checks),failures=failures,
         semantic_accuracy_verified=False,restoration_tested=False)
    if failures:raise SystemExit(1)


def admin_smoke():
    """Use actual HTTP login. Compare candidate coverage with existing Gold
    only after the requests. Never log password or provider response body."""
    import getpass
    import requests
    base="http://127.0.0.1:8000"
    queries={}
    for row in read_jsonl(EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        need(vals and len(set(vals))==1,"QUERY_FORMAT")
        queries[row["qid"]]=vals[0]
    expected={"Q002":{"H0141"},"Q016":{"H0121","H0100","H0036","H0162","H0111","H0026","H0127","H0065","H0154"}}
    # Expected IDs are used only for evaluation, not sent with queries.
    password=getpass.getpass("기존 businessadmin 비밀번호: ")
    failures=0;rows=[]
    with requests.Session() as session:
        session.trust_env=False;session.headers.update({"Origin":base})
        rr=session.post(base+"/api/login",json={"login_id":"businessadmin","password":password},timeout=20)
        del password
        need(rr.ok and rr.json().get("ok") is True,"ADMIN_LOGIN_FAILED")
        me=session.get(base+"/api/me",timeout=10)
        need(me.ok and me.json().get("synthetic_admin_preview") is True,"ADMIN_PREVIEW_NOT_ENABLED")
        csrf=me.json()["csrf"]
        for qid,gold in expected.items():
            started=time.perf_counter()
            try:
                rr=session.post(base+"/api/chat",json={"query":queries[qid],"k":3},headers={"X-CSRF-Token":csrf},timeout=240)
                need(rr.ok,"ADMIN_CHAT_HTTP")
                data=rr.json()
                if not data.get("synthetic_preview"):
                    emit("V7_ADMIN_SMOKE_ERROR",qid=qid,error=data.get("error","UNKNOWN")[:180])
                    failures+=1;continue
                docs={d["doc_id"] for d in data["docs"]}
                cited={d["doc_id"] for d in data.get("answer_citations",[])}
                ok=gold<=docs and gold<=cited and cited<=docs
                failures+=not ok
                row=dict(qid=qid,expected=len(gold),found=len(docs&gold),cited=len(cited&gold),
                    candidate_count=len(docs),citation_count=len(cited),
                    status=data["v7_status"],answer_mode=data.get("answer_mode"),
                    passed=ok,elapsed_seconds=round(time.perf_counter()-started,3),timing=data.get("timing",{}))
                rows.append(dict(row,answer=data["answer"],candidate_ids=sorted(docs),citation_ids=sorted(cited)))
                emit("V7_ADMIN_SMOKE_CASE",**row)
            except Exception as exc:
                failures+=1;emit("V7_ADMIN_SMOKE_ERROR",qid=qid,error=type(exc).__name__)
    # Private synthetic answer review only; omit all session and account details.
    path=AUDIT/"e2e_runtime"/("admin_smoke_"+str(time.time_ns())+".json")
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as out:json.dump(dict(rows=rows,failures=failures,semantic_accuracy_verified=False),out,ensure_ascii=False,indent=2)
    emit("V7_ADMIN_SMOKE_COMPLETE",cases=len(expected),failures=failures,private_report=str(path))
    if failures:raise SystemExit(1)


def name_audit():
    """Offline developer diagnostic, not an HTTP endpoint or identity proof."""
    import getpass
    import re
    import psycopg
    from .business_admin import connection
    preflight()
    source=source_hashes()
    name=getpass.getpass("합성 데이터의 검색 이름 (출력되지 않음): ").strip()
    canonical=re.sub(r"\s+","",name)
    need(bool(re.fullmatch("[가-힣]{2,6}",canonical)),"SYNTHETIC_NAME_FORMAT")
    pattern=re.compile(r"\s*".join(map(re.escape,canonical)))
    hits={str(row["id"]) for row in read_jsonl(EVAL/"holdout_labeled.jsonl") if pattern.search(row["text"])}
    need(hits<=set(source),"SOURCE_SCOPE")
    with connection() as conn:
        conn.execute(READ_ONLY_SNAPSHOT)
        rows=conn.execute("SELECT document_id,privacy_status,metadata_status,owner_employee_id,team_id FROM rag.document_info").fetchall()
        ready={r["document_id"] for r in rows if r["privacy_status"]=="READY"}
        scoped={}
        for login,emp,team,pos,scope,docs in FIXTURES:
            user=conn.execute("""SELECT u.status,u.must_change_password,u.employee_id,e.team_id,e.verification_status,t.is_active AS team_active,p.search_scope
                FROM auth.user_info u JOIN auth.employee_info e USING(employee_id)
                JOIN auth.team_info t USING(team_id) LEFT JOIN auth.team_position_policy p ON p.team_id=e.team_id AND p.position_code=e.position_code
                WHERE u.login_id=%s""",(login,)).fetchone()
            criterion=eligible_scope(user) if user else None
            allowed={r["document_id"] for r in rows if criterion and r["privacy_status"]=="READY" and r["metadata_status"]=="CONFIRMED" and (criterion[0]=="ALL" or r[criterion[0]]==criterion[1])}
            scoped[login]=dict(allowed=len(allowed),literal_name_hits=len(hits&allowed))
    emit("V7_UI_NAME_AUDIT",source_literal_matches=len(hits),ready_literal_matches=len(hits&ready),
         accounts=scoped,identity_confirmed=False,db_writes=False,external_calls=False)


def self_test():
    us=[dict(id="S1",doc_id="H1",quote="업무 접수",target_aliases=[]),
        dict(id="S2",doc_id="H2",quote="업무 결과",target_aliases=[])]
    packet={"question":"업무 조회","documents":[{"doc_id":"H1","text":"업무 접수"},{"doc_id":"H2","text":"업무 결과"}]}
    c=dict(doc_id="H1",answer="업무가 접수되었습니다.",evidence_ids=["S1"],identity_context_ids=[])
    r=response_for(packet,us,[c],"GUARDED_SYNTHETIC_ANSWER",{"H1":"RELEVANT","H2":"IRRELEVANT"},{})
    assert len(r["docs"])==2 and len(r["answer_citations"])==1
    assert r["restored"]=={} and not r["restore_authorized"]
    assert r["docs"][1]["masked_text"].endswith("업무 결과")
    assert r["docs"][1]["masked_text"].startswith("검색 후보")
    assert empty("ACCESS_DENIED")["answer"]==empty("NO_RETRIEVAL")["answer"]
    assert len(FIXTURE_DOCS)==sum(len(x[5]) for x in FIXTURES)
    class Dummy:
        def detect(self,t):return [],{"x":[]}
    d=RequestDetector(Dummy());a=d.detect("same");a[1]["x"].append(1)
    assert d.detect("same")==([],{"x":[]}) and d.calls==1 and d.hits==1
    # Both claims pass individually, but the combined text flags only the
    # second. Never discard the first or skip the final safety check.
    class CombinedDetector:
        def detect(self,t):
            es=[]
            if "업무가 접수" in t and "업무 결과" in t:
                i=t.index("업무 결과");es=[dict(start=i,end=i+5,label="person")]
            return es,dict(mask_intervals=es,review_events=[],status="READY_FOR_LOCAL_PSEUDONYMIZATION",
                           unmapped_non_o_uncovered_tokens=0)
    c2=dict(doc_id="H2",answer="업무 결과 확인.",evidence_ids=["S2"],identity_context_ids=[])
    kept,reports=verified_display_claims([c,c2],us,CombinedDetector())
    assert kept==[c] and reports[-1]["discarded_claims"]==1
    class UnmappedCombined(CombinedDetector):
        def detect(self,t):
            es,m=super().detect(t)
            m["mask_intervals"]=[]
            m["unmapped_non_o_uncovered_tokens"]=int(bool(es))
            return [],m
    kept,reports=verified_display_claims([c,c2],us,UnmappedCombined())
    assert kept==[c] and reports[-1]["reason"]=="UNMAPPED"
    from .v7_record_lookup import self_test as record_test
    record_test()
    from .v7_exact_lookup import self_test as exact_lookup_test
    exact_lookup_test()
    from .v7_evidence_first import self_test as evidence_first_test
    evidence_first_test()
    from .v7_typed_records import self_test as typed_record_test
    typed_record_test()
    from .v7_conversation import self_test as conversation_test
    conversation_test()
    print("V7_UI_PREVIEW_SELF_TEST_PASS",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--apply-fixture",action="store_true")
    p.add_argument("--http-smoke",action="store_true")
    p.add_argument("--admin-smoke",action="store_true",help="Actual existing admin login, two representative queries, no repeated retrieval benchmark")
    p.add_argument("--name-audit",action="store_true",help="Read-only local synthetic corpus / fixture scope check; interactive name, aggregate output only")
    a=p.parse_args();self_test()
    if a.self_test:pass
    elif a.http_smoke:smoke()
    elif a.admin_smoke:admin_smoke()
    elif a.name_audit:name_audit()
    else:fixture(a.apply_fixture)
