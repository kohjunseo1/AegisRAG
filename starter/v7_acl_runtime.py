"""V7 ACL adapter for the existing team authorization system.

Development-only, v1 BUILDING. No external LLM, user-facing release, restoration
or DB writes. Existing business_admin authenticates the real request; caller
cannot supply a role or document list. Scoped corpus is built BEFORE retrieval.
"""
from dataclasses import dataclass, field
from collections import defaultdict
import json
import os
from pathlib import Path

from . import config


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def emit(tag, **kw):
    print(tag,json.dumps(kw,ensure_ascii=False,sort_keys=True),flush=True)


def target_guard():
    from dotenv import dotenv_values
    env=dotenv_values(config.ROOT/".env")
    need(config.ROOT.name==Path.cwd().name=="privacy-rag-e2e"
         and config.DB_HOST==env.get("DB_HOST")=="127.0.0.1"
         and config.DB_PORT==5545 and env.get("DB_PORT")=="5545"
         and config.DB_NAME==env.get("POSTGRES_DB")=="aegisrag_v7_e2e"
         and config.DATA_VERSION=="v1" and config.EMBED_DIM==1024,"DB_TARGET_GUARD")
    need(config.HMAC_KEY==env.get("HMAC_KEY") and len(bytes.fromhex(config.HMAC_KEY))==32,"KEY_GUARD")
    return env


def eligible_scope(user):
    scope=user.get("search_scope")
    if (user.get("status")!="ACTIVE" or user.get("must_change_password")
            or user.get("verification_status")!="CONFIRMED"
            or user.get("team_active") is not True
            or scope not in ("OWN","TEAM")):
        return None
    if not user.get("employee_id") or not user.get("team_id"):
        return None
    return ("owner_employee_id",user["employee_id"]) if scope=="OWN" else ("team_id",user["team_id"])


def synthetic_admin_enabled(user):
    """Explicit local test privilege; never a persisted business policy."""
    if not (os.getenv("AEGIS_V7_SYNTHETIC_UI")=="1" and os.getenv("AEGIS_V7_ADMIN_PREVIEW")=="1"
            and user.get("role_code")=="ADMIN" and user.get("can_manage_users") is True
            and user.get("status")=="ACTIVE" and user.get("must_change_password") is False):
        return False
    target_guard()
    return True


def ready_scope(cur,user,team_allowed,*,synthetic_admin=False):
    if synthetic_admin:
        need(synthetic_admin_enabled(user),"SYNTHETIC_ADMIN_REQUIRED")
        if not team_allowed:return set()
        cur.execute("SELECT document_id FROM rag.document_info WHERE privacy_status='READY' AND document_id=ANY(%s)",(sorted(team_allowed),))
        return {r[0] for r in cur.fetchall()}
    criterion=eligible_scope(user)
    if not criterion or not team_allowed:return set()
    col,value=criterion
    # col comes exclusively from the two literals in eligible_scope().
    cur.execute("SELECT document_id FROM rag.document_info WHERE "
                "metadata_status='CONFIRMED' AND privacy_status='READY' "
                "AND "+col+"=%s AND document_id=ANY(%s)",(value,sorted(team_allowed)))
    return {r[0] for r in cur.fetchall()}


@dataclass(repr=False)
class ScopedCorpus:
    allowed: set
    corpus: object
    evidence: object
    mapping: dict
    vectors: dict
    views: dict


def load_scope(user,team_allowed,*,synthetic_admin=False):
    """Internal only: team_allowed must originate from business_admin.chat_access.
    Uses separate existing DB roles. No migration role or global vault lookup.
    """
    target_guard()
    from .db import rag_conn,vault_conn
    from .v7_db_retrieval import Corpus
    from .v7_retrieval_evidence import Evidence
    import numpy as np
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        allowed=ready_scope(cur,user,team_allowed,synthetic_admin=synthetic_admin)
        if not allowed:return None
        cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens,c.mention_text,c.embedding::text "
                    "FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id "
                    "WHERE d.privacy_status='READY' "+("" if synthetic_admin else "AND d.metadata_status='CONFIRMED' ")+
                    "AND c.doc_id=ANY(%s) ORDER BY c.doc_id,c.chunk_idx",(sorted(allowed),))
        cr=cur.fetchall()
    need({r[1] for r in cr}==allowed,"ACL_CHUNK_SCOPE")
    # Current release expects one chunk per document; do not silently change
    # ranking representation. Multi-chunk support is a separate task.
    need(len(cr)==len(allowed),"MULTI_CHUNK_NOT_SUPPORTED")
    tokens=sorted({t for r in cr for t in r[4] if not t.startswith("region_v1_")})
    with vault_conn() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        mapping={}
        if tokens:
            cur.execute("SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)",(tokens,))
            mapping={t:(l,n) for t,l,n in cur.fetchall()}
        need(set(mapping)==set(tokens),"ACL_MAPPING_SCOPE")
        cur.execute("SELECT doc_id,mention_token,candidate_group_id,name_token,evidence "
                    "FROM vault.person_mention WHERE doc_id=ANY(%s)",(sorted(allowed),))
        er=cur.fetchall()
    need(all(d in allowed for d,*_ in er),"ACL_EVIDENCE_SCOPE")
    # No originals, confirmed PID creation or restore permissions are loaded.
    evidence=Evidence(er,mapping,allowed)
    groups=[(d,g,t) for d,m,g,t,e in er if m is not None]
    corpus=Corpus([r[:5] for r in cr],mapping,groups,bytes.fromhex(config.HMAC_KEY),allowed)
    vectors={r[1]:json.loads(r[6]) for r in cr}
    need(all(np.asarray(v).shape==(1024,) and np.isfinite(v).all() for v in vectors.values()),"VECTOR_SCOPE")
    views={r[1]:r[5] for r in cr}
    need(all(isinstance(v,str) and v.strip() for v in views.values()),"MENTION_VIEW_MISSING")
    return ScopedCorpus(allowed,corpus,evidence,mapping,vectors,views)


def local_search_manifest(strict_manifest, projection):
    """A recognized region-only address is a hierarchy condition, not an
    additional exact full-address condition. Keep all original privacy masks.
    Never discard an address merely because its exact token has no match."""
    if not projection.region_keys:
        return list(strict_manifest)
    regional={(e["start"],e["end"]) for e in projection.released
              if e["reason"]=="regional_typed_candidate"}
    return [e for e in strict_manifest if not
            (e["label"]=="address" and (e["start"],e["end"]) in regional)]


def prepare_query(text,detector,scope):
    from .v7_db_retrieval import from_detector,project,canonicalize,marked_view
    class Capture:
        def detect(self,text):
            self.typed,self.meta=detector.detect(text)
            return self.typed,self.meta
    cap=Capture();key=bytes.fromhex(config.HMAC_KEY);c=scope.corpus
    dec=from_detector(text,cap,key=key,lookup=c.index.__contains__,region_lookup=c.regions.__contains__)
    if dec.output is None or dec.status not in ("SEARCH_READY","RECOVERED_LOCAL"):
        return dec.status,None
    need(dec.external_transfer_approved is False,"QUERY_EGRESS")
    m=dec.output.safe_token_manifest
    names=list(dict.fromkeys(canonicalize("person",text[e["start"]:e["end"]]) for e in m if e["label"]=="person"))
    proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=c.regions.__contains__)
    regs=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)))
    m=local_search_manifest(m,proj)
    masks=cap.meta["mask_intervals"]
    qplain=" ".join("".join(" " if any(e["start"]<=j<e["end"] for e in masks) else ch
                           for j,ch in enumerate(text)).split())
    qm=marked_view(text,{"mask_intervals":masks,"entities":cap.typed},names)
    return dec.status,(qplain,qm,m,names,regs)


def bounded_identity_candidates(selected, rr4, eligible, *, name_count, limit=12):
    """Keep all locally eligible docs for a small single-name scope.
    Relevance still needs evidence selection; this is NOT a citation decision."""
    if name_count!=1 or eligible is None or not 0<len(eligible)<=limit:
        return list(selected)
    need(set(selected)<=eligible and set(rr4)<=eligible,"EXPANSION_SCOPE")
    return list(dict.fromkeys([*selected,*rr4,*sorted(eligible)]))


def rank_scope(text,scope,*,detector,dense,ce,kiwi,lr,gate_prune=False,allow_unresolved_mentions=False):
    """Same ranking as frozen offline runtime, with scope built before scoring."""
    import numpy as np
    from .v7_db_retrieval import Lexical,kiwi_terms
    from .v7_local_runtime import rank_prepared
    from .v7_evidence_gate import prepare_packet
    status,prepared=prepare_query(text,detector,scope)
    if prepared is None:return status,None
    dids=sorted(scope.allowed)
    need(set(dids)==set(scope.corpus.plain)==set(scope.vectors),"ACL_CORPUS_SCOPE")
    eligible=None
    audit=dict(allowed_count=len(dids),name_count=len(prepared[3]),attribute_count=sum(e['label']!='person' for e in prepared[2]),region_count=len(prepared[4]))
    def traced(packet,**stages):
        packet['retrieval_diagnostics']=dict(audit,**stages)
        return packet
    if gate_prune and (prepared[2] or prepared[3] or prepared[4]):
        # Evaluate the same strict condition/identity gate on the entire
        # authenticated scope before spending CE compute. Keep full scope
        # for ambiguity checks, never use a subset to resolve identity.
        early=prepare_packet(prepared,dids,scope.allowed,scope.corpus,
                             scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions)
        if early["status"]!="LOCAL_CONTEXT_READY":
            emit("V7_FAST_GATE",allowed=len(dids),eligible=0,status=early["status"])
            return status,traced(early,gate_status=early['status'],eligible_ids=[])
        eligible={d["doc_id"] for d in early["documents"]}
        audit.update(gate_status=early['status'],eligible_ids=sorted(eligible))
        from .v7_region_lookup import inventory_intent
        from .s2_query_controller import region_paths,_key
        paths=region_paths(text) if prepared[4] and not prepared[2] and not prepared[3] else []
        if len(paths)==1 and len(eligible)<=20 and set(prepared[4])=={_key(bytes.fromhex(config.HMAC_KEY),paths[0][2])} and inventory_intent(text,paths[0][:2]) and all(d.get("matched_region_aliases") for d in early["documents"]):
            early["region_inventory"]=True
            emit("V7_FAST_REGION_INVENTORY",documents=len(eligible),ce_pairs=0)
            return status,traced(early,route="region_inventory",selected_ids=sorted(eligible))
        from .v7_exact_lookup import exact_value_intent
        if (not prepared[3] and not prepared[4] and len(prepared[2])==1
                and prepared[2][0]["label"]!="person" and exact_value_intent(early["question"])
                and len(eligible)<=20 and all(d.get("matched_value_aliases") for d in early["documents"])):
            early["exact_inventory"]=True
            emit("V7_FAST_EXACT_VALUE",documents=len(eligible),ce_pairs=0)
            return status,traced(early,route="exact_value",selected_ids=sorted(eligible))
        from .v7_record_lookup import exact_record_candidates,mention_inventory_intent
        # Exhaustive mention listing is not a relevance classification task.
        # Keep strict full-scope identity resolution; never infer a person's role.
        if len(prepared[3])==1 and not prepared[4] and not any(e["label"]!="person" for e in prepared[2]) and mention_inventory_intent(early["question"]) and len(eligible)<=20:
            emit("V7_FAST_MENTION_INVENTORY",documents=len(eligible),ce_pairs=0)
            return status,traced(early,route="mention_inventory",selected_ids=sorted(eligible))
        exact=exact_record_candidates(early)
        if 0<len(exact)<=20:
            packet=prepare_packet(prepared,exact,scope.allowed,scope.corpus,
                                  scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions)
            need(packet["status"]=="LOCAL_CONTEXT_READY","EXACT_RECORD_SCOPE")
            emit("V7_FAST_RECORD_LOOKUP",eligible=len(eligible),matched=len(exact),ce_pairs=0)
            return status,traced(packet,route="record_match",selected_ids=exact)
        emit("V7_FAST_GATE",allowed=len(dids),eligible=len(eligible),status=early["status"])
    lex=Lexical({d:kiwi_terms(kiwi,scope.corpus.plain[d]) for d in dids})
    qv=dense.encode([prepared[0]],"query")
    scores=qv@np.asarray([scope.vectors[d] for d in dids],dtype=np.float32).T
    base,rr4,selected=rank_prepared(prepared,scope.corpus,dids,scope.mapping,
        dict(zip(dids,map(float,scores[0]))),lex,kiwi,ce,lr,eligible_docs=eligible)
    need(all(set(r)<=scope.allowed for r in (base,rr4,selected)),"ACL_RANK_SCOPE")
    retained=bounded_identity_candidates(selected,rr4,eligible,name_count=len(prepared[3])) if os.getenv("AEGIS_V7_E2E_RECALL","0")=="1" else selected
    packet=prepare_packet(prepared,retained,scope.allowed,scope.corpus,
                                 scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions)
    return status,traced(packet,route="ranked",base_ids=base,rr4_ids=rr4,selected_ids=selected,retained_ids=retained,final_ids=[d["doc_id"] for d in packet["documents"]])


def request_preview(request,text,**models):
    """Internal preview only. Do not mount as an HTTP response endpoint.
    Real session/CSRF/role resolution is delegated to the team's chat_access.
    """
    from .business_admin import chat_access
    from .v7_answer_replay import user_message
    target_guard()
    user,allowed=chat_access(request)
    scope=load_scope(user,set(allowed))
    if scope is None:
        return dict(status="NO_RETRIEVAL",user_message=user_message("NO_RETRIEVAL"),
                    packet=None,answer_authorized=False)
    status,packet=rank_scope(text,scope,**models)
    # Recheck rights before returning even an internal packet. Final disclosure
    # and metadata changes require a separate transactional authorization gate.
    now,now_allowed=chat_access(request)
    if (now["user_id"]!=user["user_id"] or eligible_scope(now)!=eligible_scope(user)
            or not scope.allowed<=set(now_allowed)):
        return dict(status="NO_RETRIEVAL",user_message=user_message("NO_RETRIEVAL"),
                    packet=None,answer_authorized=False)
    from .db import rag_conn
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        fresh=ready_scope(cur,now,set(now_allowed))
    if not scope.allowed<=fresh:
        return dict(status="NO_RETRIEVAL",user_message=user_message("NO_RETRIEVAL"),
                    packet=None,answer_authorized=False)
    state=packet["status"] if packet is not None else "QUERY_NOT_READY"
    return dict(status=state,user_message=user_message(state),packet=packet,
                answer_authorized=False,restore_authorized=False,external_transfer_approved=False)


def self_test():
    u=dict(status="ACTIVE",must_change_password=False,verification_status="CONFIRMED",
           team_active=True,search_scope="OWN",employee_id="E1",team_id="T1")
    class Cur:
        def execute(self,q,args):
            assert "privacy_status='READY'" in q and "metadata_status='CONFIRMED'" in q
            assert "owner_employee_id=%s" in q
            assert args==("E1",["A","B"])
        def fetchall(self):return [("A",)]
    assert ready_scope(Cur(),u,{"A","B"})=={"A"}
    assert eligible_scope(dict(u,search_scope="TEAM"))==("team_id","T1")
    for x in (dict(u,search_scope="NONE"),dict(u,search_scope="ALL"),
              dict(u,verification_status="PENDING"),dict(u,team_active=False),
              dict(u,status="DISABLED"),dict(u,must_change_password=True)):
        assert eligible_scope(x) is None and ready_scope(None,x,{"A"})==set()
    assert ready_scope(None,u,set())==set()
    assert bounded_identity_candidates(["A"],["B","A"],{"A","B","C"},name_count=1)==["A","B","C"]
    assert bounded_identity_candidates(["A"],["B","A"],{"A","B"},name_count=0)==["A"]
    assert bounded_identity_candidates(["A"],["B","A"],{"A","B"},name_count=1,limit=1)==["A"]
    try:bounded_identity_candidates(["X"],["A"],{"A"},name_count=1)
    except RuntimeError:pass
    else:raise AssertionError("EXPANSION_SCOPE_ACCEPTED")
    from types import SimpleNamespace
    region=dict(label="address",start=0,end=8,token="region-shaped-address")
    detail=dict(label="address",start=10,end=25,token="full-address")
    phone=dict(label="phone_number",start=30,end=42,token="phone")
    manifest=[region,detail,phone]
    pr=SimpleNamespace(region_keys=("local-region-key",),released=(
        dict(start=0,end=8,reason="regional_typed_candidate"),))
    assert local_search_manifest(manifest,pr)==[detail,phone]
    assert len(manifest)==3
    assert local_search_manifest(manifest,SimpleNamespace(region_keys=(),released=pr.released))==manifest
    assert local_search_manifest(manifest,SimpleNamespace(region_keys=pr.region_keys,released=()))==manifest
    print("V7_ACL_ADAPTER_SELF_TEST_PASS",flush=True)


def audit():
    """Read-only aggregate inventory. Migration credentials for offline inventory
    only; the request adapter above never uses them. No employee or doc IDs logged.
    """
    import psycopg
    env=target_guard()
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
            user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        need(cur.fetchall()==[("BUILDING",)],"VERSION_GUARD")
        report={}
        for name,sql in (
            ("document_states","SELECT privacy_status,metadata_status,count(*) FROM rag.document_info GROUP BY 1,2"),
            ("employees","SELECT verification_status,count(*) FROM auth.employee_info GROUP BY 1"),
            ("users","SELECT status,count(*) FROM auth.user_info GROUP BY 1"),
            ("policy_scopes","SELECT search_scope,count(*) FROM auth.team_position_policy GROUP BY 1")):
            cur.execute(sql)
            report[name]=[list(r) for r in cur.fetchall()]
        cur.execute("SELECT count(*) FROM auth.team_info");report["teams"]=cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM rag.document_info WHERE privacy_status='READY' AND metadata_status='CONFIRMED'");report["acl_ready_docs"]=cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM rag.document_info WHERE privacy_status='READY' AND (owner_employee_id IS NULL OR team_id IS NULL)");report["ready_missing_owner_or_team"]=cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM auth.restore_log");report["restore_log_rows"]=cur.fetchone()[0]
    emit("V7_ACL_INVENTORY",**report,db_writes=False,external_calls=False)
    # Try the actual team auth connection without reading or exposing secrets.
    try:
        from .business_admin import connection
        with connection() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SELECT 1")
        emit("V7_TEAM_AUTH_CONNECTION",ready=True)
    except Exception as e:
        emit("V7_TEAM_AUTH_CONNECTION",ready=False,error=type(e).__name__)
    from .db import rag_conn,vault_conn
    for label,connect,table in (("rag",rag_conn,"rag.document_info"),
                                ("vault",vault_conn,"vault.person_mention")):
        try:
            with connect() as conn,conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("SELECT 1 FROM "+table+" LIMIT 0")
            emit("V7_RUNTIME_ROLE_CHECK",role=label,ready=True)
        except Exception as e:
            emit("V7_RUNTIME_ROLE_CHECK",role=label,ready=False,error=type(e).__name__)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    try:
        self_test()
        if not a.self_test:audit()
    except Exception as e:
        import re
        emit("V7_ACL_ADAPTER_FAILED",error=type(e).__name__,
             reason=str(e) if type(e) is RuntimeError and re.fullmatch("[A-Z0-9_]+",str(e)) else getattr(e,"sqlstate",None))
        raise SystemExit(1) from None
