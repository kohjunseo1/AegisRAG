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
    env=dotenv_values(config.ENV_PATH)
    if config.V7_TEAM_STAGING:
        need(config.ROOT.name==Path.cwd().name=="privacy-rag-e2e"
             and config.V7_REBUILD_E2E and not config.V7_HOLDOUT2
             and env.get("AEGIS_V7_TEAM_STAGING")=="1"
             and config.DB_HOST==env.get("DB_HOST")=="127.0.0.1"
             and config.DB_PORT==5549 and env.get("DB_PORT")=="5549"
             and config.DB_NAME==env.get("POSTGRES_DB")=="aegisrag_v7_team_stage"
             and config.DATA_VERSION=="v1" and config.EMBED_DIM==1024,
             "TEAM_STAGING_TARGET_GUARD")
        need(config.HMAC_KEY==env.get("HMAC_KEY") and len(bytes.fromhex(config.HMAC_KEY))==32,"KEY_GUARD")
        return env
    native=getattr(config,"V7_REBUILD_E2E",False)
    expected=(5548,"aegisrag_v7_holdout2_final") if getattr(config,"V7_HOLDOUT2_FINAL",False) else (5547,"aegisrag_v7_holdout2") if getattr(config,"V7_HOLDOUT2",False) else (5546,"aegisrag_v7_rebuild") if native else (5545,"aegisrag_v7_e2e")
    need(config.ROOT.name==Path.cwd().name=="privacy-rag-e2e"
         and config.DB_HOST==env.get("DB_HOST")=="127.0.0.1"
         and (config.DB_PORT,config.DB_NAME)==expected
         and env.get("DB_PORT")=="5545" and env.get("POSTGRES_DB")=="aegisrag_v7_e2e"
         and config.DATA_VERSION=="v1" and config.EMBED_DIM==1024,"DB_TARGET_GUARD")
    need(config.HMAC_KEY==env.get("HMAC_KEY") and len(bytes.fromhex(config.HMAC_KEY))==32,"KEY_GUARD")
    return env


def eligible_scope(user):
    scope=user.get("search_scope")
    if (user.get("status")!="ACTIVE" or user.get("must_change_password")
            or user.get("verification_status")!="CONFIRMED"
            or user.get("team_active") is not True
            or scope not in ("OWN","TEAM","ALL")):
        return None
    if not user.get("employee_id") or not user.get("team_id"):
        return None
    if scope=="ALL":return ("ALL",None)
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
    if col=="ALL":
        cur.execute("SELECT document_id FROM rag.document_info WHERE metadata_status='CONFIRMED' AND privacy_status='READY' AND document_id=ANY(%s)",(sorted(team_allowed),))
        return {r[0] for r in cur.fetchall()}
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



def reconcile_record_subjects(text,prepared,typed,masks,known_names):
    """Service-only exact mention recovery; retain every privacy mask.
    An unmatched detected person is not assumed to be the matched individual.
    Explicit attribute/region conditions and strict offline callers are untouched.
    """
    import re
    from .v7_conversation import known_subject_spans
    plain,marked,manifest,names,regions=prepared
    if regions or any(e["label"]!="person" for e in manifest):return prepared
    spans=known_subject_spans(text,known_names)
    actual=list(dict.fromkeys(n for a,b,n in spans))
    if len(actual)!=1:return prepared
    # The scoped dictionary is independent evidence of a recorded name, even
    # if NER missed it. Mask every dictionary match before constructing either
    # query representation. It does not establish cross-record identity.
    if any(n in known_names and n!=actual[0] for n in names):return prepared
    # Do not discard an independently supplied second person outside a simple
    # single-subject request. Overlapping boundary errors are repairable.
    def overlaps_subject(e):
        return any(e["start"]<b and a<e["end"] for a,b,n in spans)
    unrelated=[e for e in typed if e["label"]=="person" and not overlaps_subject(e)]
    if unrelated and not all(text[e["start"]:e["end"]] in {"정보","관련","업무"} for e in unrelated):
        return prepared
    intervals=sorted([(e["start"],e["end"]) for e in masks]+[(a,b) for a,b,n in spans])
    merged=[]
    for a,b in intervals:
        need(0<=a<b<=len(text),"SUBJECT_MASK_RANGE")
        if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else:merged.append((a,b))
    out=[];clean=[];pos=0
    for a,b in merged:
        out.append(text[pos:a]);clean.append(text[pos:a])
        target=any(a<=x<y<=b for x,y,n in spans)
        out.append(" 검색인물1 " if target else " [REDACTED_UNCLASSIFIED] ")
        clean.append(" ");pos=b
    out.append(text[pos:]);clean.append(text[pos:])
    return (" ".join("".join(clean).split())," ".join("".join(out).split()),manifest,actual,regions)


def combine_turn_queries(prepared_parts,known_names,*,record_mode=False):
    """Combine individually sanitized turns without detecting generated prefixes.
    Keep all explicit attributes/regions. Never treat prior answers as identity
    evidence; every original user condition still passes the normal gate.
    """
    import re
    if not prepared_parts:return None
    all_names=list(dict.fromkeys(n for p in prepared_parts for n in p[3]))
    attrs=[e for p in prepared_parts for e in p[2]]
    regions=tuple(sorted({r for p in prepared_parts for r in p[4]}))
    exact=[n for n in all_names if n in known_names]
    names=all_names
    if record_mode and len(exact)==1 and not regions and not any(e["label"]!="person" for e in attrs):
        # The original exact subject remains the filter. Other unresolved
        # name-like spans stay masked and are explicitly not resolved.
        names=exact
    marked=[]
    for p in prepared_parts:
        def slot(m):
            i=int(m.group(1))-1
            if not 0<=i<len(p[3]):return "[REDACTED_UNCLASSIFIED]"
            n=p[3][i]
            return "검색인물"+str(names.index(n)+1) if n in names else "[REDACTED_UNCLASSIFIED]"
        marked.append(re.sub(r"검색인물(\d+)",slot,p[1]))
    return (" ".join(p[0] for p in prepared_parts),"\n추가 조건: ".join(marked),attrs,names,regions)


def exact_subject_request(text,known_names):
    """Closed grammar for a recorded-name lookup, not unrestricted NER bypass.
    No additional identifiers or arbitrary text survive this local route.
    """
    import re
    from .v7_conversation import known_subject_spans
    from .v7_person_profile import TITLES
    spans=known_subject_spans(text,known_names)
    if len(spans)!=1:return None
    a,b,name=spans[0]
    roles="|".join(re.escape(x) for x in ["고객","회원","직원","임직원",*TITLES])
    head=text[:a].strip();tail=text[b:].strip()
    if head and not re.fullmatch(roles,head):return None
    pattern=r"(?:님)?\s*(?:(?:"+roles+r")\s*)?(?:의\s*)?(?:(?:관련\s*)?(?:정보|업무|기록|문서|자료|프로필))?\s*(?:알려\s*(?:줘|주세요)|찾아\s*(?:줘|주세요)|조회(?:해\s*(?:줘|주세요))?)?\s*[?.!]*"
    if not re.fullmatch(pattern,tail):return None
    return (" ".join((head+" "+tail).split())," ".join((head+" 검색인물1 "+tail).split()),[],[name],())


def prepare_query(text,detector,scope,*,record_mode=False):
    from .v7_db_retrieval import from_detector,project,canonicalize,marked_view
    known={n for d,g,n in scope.evidence.mentions.values() if d in scope.allowed}
    # Name-only/profile/record lookup has no attribute or ownership condition.
    # Its name is replaced locally even when the detector refuses the query.
    exact=exact_subject_request(text,known)
    if exact is not None:return "SEARCH_READY",exact
    if record_mode:
        from .v7_record_lookup import explicit_status_term
        term=explicit_status_term(text)
        if term:
            # Exact public vocabulary and whole-query literal intent only.
            # No arbitrary unknown name or identifier is released.
            return "SEARCH_READY",(term,term+" 관련 문서 조회",[],[],())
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
    from .v7_protection_policy import effective_masks
    masks=effective_masks(text,cap.typed,cap.meta)
    qplain=" ".join("".join(" " if any(e["start"]<=j<e["end"] for e in masks) else ch
                           for j,ch in enumerate(text)).split())
    qm=marked_view(text,{"mask_intervals":masks,"entities":cap.typed},names)
    prepared=(qplain,qm,m,names,regs)
    # Exact local dictionary recovery must also run on strict named requests;
    # no value/region condition is relaxed and every query mask is preserved.
    prepared=reconcile_record_subjects(text,prepared,cap.typed,masks,known)
    return dec.status,prepared


def bounded_identity_candidates(selected, rr4, eligible, *, name_count, limit=12):
    """Keep all locally eligible docs for a small single-name scope.
    Relevance still needs evidence selection; this is NOT a citation decision."""
    if name_count!=1 or eligible is None or not 0<len(eligible)<=limit:
        return list(selected)
    need(set(selected)<=eligible and set(rr4)<=eligible,"EXPANSION_SCOPE")
    return list(dict.fromkeys([*selected,*rr4,*sorted(eligible)]))


def rank_scope(text,scope,*,detector,dense,ce,kiwi,lr,gate_prune=False,allow_unresolved_mentions=False,prepared_override=None,role_filter=None,require_person_choice=False):
    """Same ranking as frozen offline runtime, with scope built before scoring."""
    import numpy as np
    from .v7_db_retrieval import Lexical,kiwi_terms
    from .v7_local_runtime import rank_prepared
    from .v7_evidence_gate import prepare_packet
    status,prepared=prepared_override if prepared_override is not None else prepare_query(text,detector,scope,record_mode=allow_unresolved_mentions)
    if prepared is None:return status,None
    dids=sorted(scope.allowed)
    need(set(dids)==set(scope.corpus.plain)==set(scope.vectors),"ACL_CORPUS_SCOPE")
    eligible=None
    audit=dict(allowed_count=len(dids),name_count=len(prepared[3]),attribute_count=sum(e['label']!='person' for e in prepared[2]),region_count=len(prepared[4]))
    def traced(packet,**stages):
        packet['retrieval_diagnostics']=dict(audit,**stages)
        return packet
    from .v7_record_lookup import explicit_status_term,status_spans
    term=explicit_status_term(text) if allow_unresolved_mentions else None
    if term and not (prepared[2] or prepared[3] or prepared[4]):
        matched=[d for d in dids if status_spans(scope.views[d],term)]
        packet=prepare_packet(prepared,matched[:20],scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping)
        packet["literal_status_inventory"]={"term":term,"total":len(matched)}
        return status,traced(packet,route="literal_business_status",selected_ids=matched[:20],match_count=len(matched))
    if gate_prune and (prepared[2] or prepared[3] or prepared[4]):
        # Evaluate the same strict condition/identity gate on the entire
        # authenticated scope before spending CE compute. Keep full scope
        # for ambiguity checks, never use a subset to resolve identity.
        early=prepare_packet(prepared,dids,scope.allowed,scope.corpus,
                             scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions,role_filter=role_filter,require_person_choice=require_person_choice)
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
                                  scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions,role_filter=role_filter,require_person_choice=require_person_choice)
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
                                 scope.evidence,scope.views,scope.mapping,allow_unresolved_mentions=allow_unresolved_mentions,role_filter=role_filter,require_person_choice=require_person_choice)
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
    all_user=dict(u,search_scope="ALL")
    assert eligible_scope(all_user)==("ALL",None)
    class AllCur:
        def execute(self,q,args):
            assert "privacy_status='READY'" in q and "metadata_status='CONFIRMED'" in q
            assert "document_id=ANY(%s)" in q and args==(["A","B"],)
            assert "owner_employee_id=%s" not in q and "team_id=%s" not in q
        def fetchall(self):return [("A",),("B",)]
    assert ready_scope(AllCur(),all_user,{"A","B"})=={"A","B"}
    for x in (dict(u,search_scope="NONE"),dict(all_user,team_id=None),dict(all_user,verification_status="PENDING"),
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
    a="가상민 관련 업무";typed=[dict(start=0,end=3,label="person"),dict(start=4,end=6,label="person")]
    prep=("업무","검색인물1 검색인물2 업무",typed,["가상민","관련"],())
    fixed=reconcile_record_subjects(a,prep,typed,typed,{"가상민"})
    assert fixed[3]==["가상민"] and "가상민" not in fixed[1] and "관련" not in fixed[1]
    assert fixed[1]=="검색인물1 [REDACTED_UNCLASSIFIED] 업무"
    missed=reconcile_record_subjects("가상민 정보",("가상민 정보","가상민 정보",[],[],()),[],[],{"가상민"})
    assert missed[3]==["가상민"] and missed[1]=="검색인물1 정보" and missed[0]=="정보"
    assert reconcile_record_subjects("가상민 전화번호 123",("","", [{"label":"phone_number"}],[],()),[],[],{"가상민"})[3]==[]
    follow=("고객","검색인물1 고객",[],["가상표현"],())
    joined=combine_turn_queries([fixed,follow],{"가상민"},record_mode=True)
    assert joined[3]==["가상민"] and "검색인물2" not in joined[1]
    assert combine_turn_queries([fixed,follow],{"가상민"},record_mode=False)[3]==["가상민","가상표현"]
    assert exact_subject_request("가상민 정보",{"가상민"})[3]==["가상민"]
    assert exact_subject_request("가상민",{"가상민"})[1]=="검색인물1"
    assert exact_subject_request("고객 가상민 정보",{"가상민"})[3]==["가상민"]
    assert exact_subject_request("가상민 전화번호",{"가상민"}) is None
    assert exact_subject_request("가상민 가상연",{"가상민","가상연"}) is None
    assert exact_subject_request("가상민 정보 123",{"가상민"}) is None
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
