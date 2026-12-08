"""Temporary A187 live-query smoke using the frozen V3 + Safe Final modules.
Single local operator, synthetic data only. No live ACL, restoration, review writes,
conversation memory, HTTP server, gold, or fixed evaluation query allowlist.
Snapshot drift stops the process; approvals require a rebuilt registry.
"""
import argparse, hashlib, json, os, re, time
from pathlib import Path
from collections import defaultdict, Counter
from types import SimpleNamespace
from .v7_retrieval_final_v3 import (
    Registry, Corpus, review_audit, supplement_regions, Dense, Lexical, kiwi_terms,
    cached_vectors, passage_views, LocalCE, canonicalize, make_hmac_token,
    from_detector, project, marked_view, ranked, fusion, condition_ranks, cov,
    registry_ranks, adaptive_k, best_passages, focused_prefix, rank_with_ce,
    provisional_selection, clear_gap, rescue_top1, reserve_candidates, require, emit)
from . import v7_answer_safe_final_lab as A
from .v7_evidence_gate_lab import gate_query
from .v7_ranking import suffix
from .v7_grounded_response import extractive_response, protect_generated

def registry_audit_stamp(cur,base,ready):
    """Exact committed-chain inputs, fingerprinted in PostgreSQL.
    Use only AFTER validating the whole chain in the same snapshot.
    This is a drift check, never a replacement for initial validation.
    """
    from .v7_review_registry import source_index,APPROVAL,AUTO_ACTION,AUTO_PREFIX
    extra=set(ready)-set(source_index(base))
    if not extra:return ()
    cur.execute("SELECT document_id,privacy_reason FROM rag.document_info WHERE document_id=ANY(%s) AND privacy_status='READY' ORDER BY document_id",(sorted(extra),))
    reasons=cur.fetchall()
    require({d for d,_ in reasons}==extra and len(reasons)==len(extra),"DB_REGISTRY_DRIFT")
    wanted={}
    for doc,reason in reasons:
        require(isinstance(reason,str) and re.fullmatch(r"(?:manual_review_validated|auto_gate_validated):[0-9]+",reason),"DB_REGISTRY_DRIFT")
        log_id=int(reason.split(":")[-1])
        require(log_id not in wanted,"DB_REGISTRY_DRIFT")
        wanted[log_id]=AUTO_ACTION if reason.startswith(AUTO_PREFIX) else APPROVAL
    cur.execute("""SELECT log_id,action,encode(sha256(convert_to(after_value::text,'UTF8')),'hex')
        FROM auth.permission_change_log WHERE log_id=ANY(%s) ORDER BY log_id""",(sorted(wanted),))
    audits=cur.fetchall()
    require(len(audits)==len(wanted) and all(wanted.get(i)==a and isinstance(h,str) and len(h)==64 for i,a,h in audits),"DB_REGISTRY_DRIFT")
    return tuple(reasons),tuple(audits)


def load_runtime(a,*,resident=None):
    from dotenv import dotenv_values
    from . import config
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    import psycopg
    from .v7_acl_runtime import target_guard
    env=target_guard();key=bytes.fromhex(config.HMAC_KEY)
    require(not config.V7_REBUILD_E2E or getattr(a,"rebuild_db",False),"REBUILD_NATIVE_MODE_GUARD")
    require(resident is None or getattr(a,"rebuild_db",False),"RESIDENT_REFRESH_GUARD")
    from .v7_review_registry import committed_snapshot
    rebuild=getattr(a,"rebuild_db",False)
    if rebuild:
        from . import v7_rebuild_runtime as RB
        def connect():return RB.connect(env)
        def guard(cur):RB.guard(cur)
    else:
        from . import v7_reer_eval as V
        require(V.sha(a.documents)==V.DOC_SHA,'DOCUMENT_HASH')
        detected,dk,ready=V.read_detected(a.documents);require(dk==key,'READY_SCOPE')
        base_snapshot=json.loads(a.snapshot.read_text())
        def connect():return psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5)
        def guard(cur):
            cur.execute('SELECT version_num FROM public.alembic_version');require(cur.fetchall()==[('0010',)],'MIGRATION_GUARD');cur.execute("SELECT status FROM auth.data_version WHERE version='v1'");require(cur.fetchall()==[('BUILDING',)],'NOT_BUILDING')
    def read(cur):
        cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id,c.chunk_idx");return cur.fetchall()
    with connect() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        if rebuild:
            base_snapshot,embedding_meta,source_sha=RB.read_base(cur,a.documents,key)
            detected,ready=RB.read_detected(cur,a.documents,key)
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==ready,"DB_READY_DRIFT")
        snap=committed_snapshot(cur,base_snapshot,detected,key,ready)
        chain_stamp=registry_audit_stamp(cur,base_snapshot,ready) if rebuild else None
        registry=Registry(snap,detected,key,ready,allow_append_preflight=True)
        if not rebuild:status_counts=review_audit(cur,ready)
        else:
            cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status")
            emit("V7_REBUILD_RUNTIME_SCOPE",status_counts=dict(cur.fetchall()),registry_ready_docs=len(ready))
        rows=read(cur);allowed={r[1] for r in rows};require(allowed==set(ready),"A187_READY_SCOPE")
        ts=sorted({t for r in rows for t in r[4] if not t.startswith('region_v1_')})
        cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,))
        mapping={t:(l,n) for t,l,n in cur.fetchall()};require(set(mapping)==set(ts),"MAPPING_SCOPE")
        bydoc=defaultdict(set)
        for _,did,_,_,tokens in rows:bydoc[did].update(t for t in tokens if not t.startswith('region_v1_'))
        require(all(registry.doc_tokens[d]==bydoc[d] for d in allowed),"REGISTRY_CHUNK_TOKEN_DRIFT")
    corpus=Corpus(rows,mapping,registry.group_rows,key,allowed)
    region_update=supplement_regions(corpus,detected,ready,key)
    emit('V7_REGION_SUPPLEMENT',**region_update)
    dids=sorted(corpus.plain)
    emit("V7_PERSON_CORPUS_READY",docs=len(dids),chunks=len(rows),registry=registry.counts,scope="offline_all_READY_not_live_ACL")
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',PII_SPANS_CACHE='',PII_SPANS_FALLBACK='0',PII_SPANS_FILTER='0',PII_NUM_THREADS=str(a.threads))
    manifest=read_manifest(Path.cwd()/'models/v7_model_release.json');require(manifest['revision']=='8ff10e86137c4abb2f402a0fd91264b7c02f6404','V7_REVISION')
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:
        from huggingface_hub import snapshot_download
        folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(m['repo_id'],revision=m['revision'],allow_patterns=sorted(m['sha256']),local_files_only=True,token=False))
    t0=time.perf_counter()
    if resident:detector=resident["detector"]
    else:
        detector=ContextValidatedOnepass(folder)
        if rebuild:
            from .v7_email_boundary import EmailBoundaryDetector
            detector=EmailBoundaryDetector(detector)
    ner_init=time.perf_counter()-t0;prepared={};states=Counter();query_prep={}
    class Capture:
        def detect(self,text):self.typed,self.meta=detector.detect(text);return self.typed,self.meta
    from kiwipiepy import Kiwi
    t0=time.perf_counter();kiwi=resident["kiwi"] if resident else Kiwi(num_workers=1);lex=Lexical({d:kiwi_terms(kiwi,corpus.plain[d]) for d in dids});lex_init=time.perf_counter()-t0
    t0=time.perf_counter();dense=resident["dense"] if resident else Dense(a.batch,a.threads);dense_init=time.perf_counter()-t0
    t0=time.perf_counter();passages=[];indices={}
    for d in dids:
        views=passage_views(corpus.text[d],mapping)
        indices[d]=list(range(len(passages),len(passages)+len(views)));passages.extend(views)
    if rebuild:
        with connect() as conn,conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require(RB.read_base(cur,a.documents,key,source_sha=source_sha)==(base_snapshot,embedding_meta,source_sha),"REBUILD_RUNTIME_BASE_DRIFT")
            cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
            require(dict(cur.fetchall())==ready and read(cur)==rows,"REBUILD_RUNTIME_SCOPE_DRIFT")
            dv,pv=RB.load_vectors(cur,embedding_meta,dense,dids,corpus,passages,indices)
    else:
        dv,_=cached_vectors(dense,[corpus.plain[d] for d in dids],"document",a.embedding_cache)
        pv,_=cached_vectors(dense,[v[0] for v in passages],"passage",a.embedding_cache)
    ce=resident["ce"] if resident else LocalCE(a.batch,a.threads)
    from .v7_evidence_gate_lab import occurrence_index
    ordered=[(d,raw,sorted(es,key=lambda e:(e["start"],e["end"]))) for d,raw,es in detected]
    mentions,attrs=occurrence_index(snap,ordered,key,ready)
    for d,raw,es in ordered:
        expected=[make_hmac_token(key,e["label"],raw[e["start"]:e["end"]])[0] for e in es]
        require(A.TOKEN.findall(corpus.text[d])==expected,"DOC_SOURCE_TOKEN_ORDER_DRIFT")
    def verify_current():
        with connect() as conn,conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            guard(cur)
            if rebuild:
                require(RB.read_base(cur,a.documents,key,source_sha=source_sha)==(base_snapshot,embedding_meta,source_sha),"REBUILD_RUNTIME_BASE_DRIFT")
            cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
            require(dict(cur.fetchall())==ready,"DB_READY_DRIFT")
            if rebuild:
                require(registry_audit_stamp(cur,base_snapshot,ready)==chain_stamp,"DB_REGISTRY_DRIFT")
            else:require(committed_snapshot(cur,base_snapshot,detected,key,ready)==snap,"DB_REGISTRY_DRIFT")
            require(read(cur)==rows,"DB_CHUNK_DRIFT")
            cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,))
            require({t:(l,n) for t,l,n in cur.fetchall()}==mapping,"DB_MAPPING_DRIFT")
    return dict(detector=detector,Capture=Capture,registry=registry,corpus=corpus,key=key,
        ready=ready,allowed=allowed,mapping=mapping,mentions=mentions,attrs=attrs,rows=rows,
        dids=dids,kiwi=kiwi,lex=lex,dense=dense,dv=dv,pv=pv,passages=passages,indices=indices,ce=ce,verify_current=verify_current,env=env,
        detected=detected,snapshot=snap,base_snapshot=base_snapshot,connect=connect,guard=guard,read=read)


def refresh_append(root,cur,snapshot,detected):
    """Build the full replacement index before the transaction commits.
    Reuse immutable existing vectors; embed only the new document/passages.
    Nothing is published here.
    """
    import numpy as np
    from .v7_review_registry import committed_snapshot,source_index
    from .v7_evidence_gate_lab import occurrence_index
    key=root["key"];ready=source_index(snapshot);allowed=set(ready)
    root["guard"](cur)
    cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
    require(dict(cur.fetchall())==ready,"APPEND_DB_READY_DRIFT")
    require(committed_snapshot(cur,root["base_snapshot"],detected,key,ready)==snapshot,"APPEND_DB_REGISTRY_DRIFT")
    registry=Registry(snapshot,detected,key,ready,allow_append_preflight=True)
    rows=root["read"](cur)
    require([r for r in rows if r[1] in root["allowed"]]==root["rows"],"APPEND_OLD_CHUNK_DRIFT")
    ts=sorted({t for r in rows for t in r[4] if not t.startswith("region_v1_")})
    cur.execute("SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)",(ts,))
    mapping={t:(l,n) for t,l,n in cur.fetchall()}
    require(set(mapping)==set(ts) and all(mapping.get(t)==v for t,v in root["mapping"].items()),"APPEND_MAPPING_DRIFT")
    bydoc=defaultdict(set)
    for _,d,_,_,tokens in rows:bydoc[d].update(t for t in tokens if not t.startswith("region_v1_"))
    require({r[1] for r in rows}==allowed and all(registry.doc_tokens[d]==bydoc[d] for d in allowed),"APPEND_TOKEN_DRIFT")
    corpus=Corpus(rows,mapping,registry.group_rows,key,allowed)
    supplement_regions(corpus,detected,ready,key)
    ordered=[(d,t,sorted(es,key=lambda e:(e["start"],e["end"]))) for d,t,es in detected]
    mentions,attrs=occurrence_index(snapshot,ordered,key,ready)
    for d,t,es in ordered:
        expected=[make_hmac_token(key,e["label"],t[e["start"]:e["end"]])[0] for e in es]
        require(A.TOKEN.findall(corpus.text[d])==expected,"APPEND_TOKEN_ORDER_DRIFT")
    dids=sorted(corpus.plain);new=[d for d in dids if d not in root["allowed"]]
    require(len(new)==1 and root["allowed"]<=allowed,"APPEND_RUNTIME_SCOPE")
    dense=root["dense"];kiwi=root["kiwi"]
    new_dv=dense.encode([corpus.plain[d] for d in new],"append_document")
    dv_map={d:root["dv"][i] for i,d in enumerate(root["dids"])}
    dv_map.update(zip(new,new_dv))
    passages=[];indices={};pvec=[]
    for d in dids:
        views=passage_views(corpus.text[d],mapping)
        indices[d]=list(range(len(passages),len(passages)+len(views)));passages.extend(views)
        if d in root["allowed"]:
            prior=root["indices"][d]
            require(views==[root["passages"][i] for i in prior],"APPEND_OLD_PASSAGE_DRIFT")
            pvec.extend(root["pv"][prior])
        else:pvec.extend(dense.encode([v[0] for v in views],"append_passage"))
    lex=Lexical({d:kiwi_terms(kiwi,corpus.plain[d]) for d in dids})
    dv=np.stack([dv_map[d] for d in dids]);pv=np.stack(pvec)
    def verify_current():
        with root["connect"]() as conn,conn.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            root["guard"](c)
            c.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
            require(dict(c.fetchall())==ready,"DB_READY_DRIFT")
            require(committed_snapshot(c,root["base_snapshot"],detected,key,ready)==snapshot,"DB_REGISTRY_DRIFT")
            require(root["read"](c)==rows,"DB_CHUNK_DRIFT")
            c.execute("SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)",(ts,))
            require({t:(l,n) for t,l,n in c.fetchall()}==mapping,"DB_MAPPING_DRIFT")
    return dict(root,registry=registry,corpus=corpus,ready=ready,allowed=allowed,mapping=mapping,
                mentions=mentions,attrs=attrs,rows=rows,dids=dids,lex=lex,dv=dv,pv=pv,passages=passages,
                indices=indices,verify_current=verify_current,detected=detected,snapshot=snapshot)


def scoped_runtime(rt,allowed):
    """Build the authorized corpus before retrieval, reuse resident vectors."""
    allowed=set(allowed)
    require(bool(allowed) and allowed<=rt["allowed"],"FINAL_ACL_SCOPE")
    if allowed==rt["allowed"]:return rt
    rows=[r for r in rt["rows"] if r[1] in allowed]
    tokens={t for r in rows for t in r[4] if not t.startswith("region_v1_")}
    mapping={t:rt["mapping"][t] for t in tokens}
    corpus=Corpus(rows,mapping,[r for r in rt["registry"].group_rows if r[0] in allowed],rt["key"],allowed)
    for region,docs in rt["corpus"].regions.items():
        if docs & allowed:corpus.regions[region].update(docs & allowed)
    dids=[d for d in rt["dids"] if d in allowed]
    positions=[i for i,d in enumerate(rt["dids"]) if d in allowed]
    passages=[];indices={};pids=[]
    for d in dids:
        old=rt["indices"][d]
        indices[d]=list(range(len(passages),len(passages)+len(old)))
        passages.extend(rt["passages"][i] for i in old);pids.extend(old)
    return dict(rt,corpus=corpus,mapping=mapping,allowed=allowed,dids=dids,
        dv=rt["dv"][positions],pv=rt["pv"][pids],passages=passages,indices=indices,
        lex=Lexical({d:kiwi_terms(rt["kiwi"],corpus.plain[d]) for d in dids}))

def ambiguous_partial_name(registry,names,manifest,regions):
    """A suffix is a retrieval hint, not evidence that a surname can be inferred.
    Keep the benchmark ranker unchanged. Ask only when a single non-exact
    supplied name can denote multiple recorded names without another condition."""
    if len(names)!=1 or regions or any(e["label"]!="person" for e in manifest):
        return False
    name=names[0]
    if name in registry.by_name:return False
    matches={n for n,gs in registry.by_name.items() if gs and suffix(n,name)}
    return len(matches)>1

def needs_partial_name_refinement(registry,visible_names,names,manifest,regions):
    """Clarification is based on visible candidates only.
    Global ambiguity still constrains synthesized claims, not document ACL."""
    scoped=SimpleNamespace(by_name={n:gs for n,gs in registry.by_name.items() if n in visible_names})
    return ambiguous_partial_name(scoped,names,manifest,regions)

def command_exit(text):
    return bool(re.fullmatch(r"[\\/]+\s*exit\s*[\\/]*",text.strip(),re.IGNORECASE))


def invalid_input(text):
    # Restrict this first guard to empty/symbol-only and explicit command-like
    # input. Do not reject short names, identifiers, or English business terms.
    return not any(c.isalnum() for c in text) or bool(
        re.fullmatch(r"[\\/]+\s*[A-Za-z][A-Za-z0-9_-]*\s*[\\/]*",text.strip()))


def relevance_rejected(route,signals):
    """Conservative development-calibrated no-answer gate. Not an ACL or PII gate."""
    return bool(route=="semantic" and signals and not signals["condition_present"]
        and signals["max_dense"]<.4 and signals["max_ce"] is not None
        and signals["max_ce"]< -10.0)


def query_packet(text,rt):
    if invalid_input(text):
        return dict(question="[INVALID_QUERY]",identity_state="INVALID_QUERY",
            query_placeholders=[],documents=[]),set(),dict(route="INVALID_QUERY",candidate_count=0,reserve_count=0,ce_pairs=0)
    timings={};tick=time.perf_counter()
    def phase(name):
        nonlocal tick
        now=time.perf_counter();timings[name]=round(now-tick,4);tick=now
    rt["verify_current"]();phase("db_precheck")
    corpus,key,registry=rt["corpus"],rt["key"],rt["registry"]
    allowed,ready,mapping,dids=rt["allowed"],rt["ready"],rt["mapping"],rt["dids"]
    kiwi,lex,ce=rt["kiwi"],rt["lex"],rt["ce"]
    passages,indices=rt["passages"],rt["indices"]
    cap=rt["Capture"]()
    dec=from_detector(text,cap,key=key,lookup=corpus.index.__contains__,region_lookup=corpus.regions.__contains__)
    if os.getenv("AEGIS_V7_QUERY_RECOVERY_V8")=="1" and dec.output is not None:
        from .s2_query_controller import recover_role_name
        dec=recover_role_name(text,dec,cap.meta,key=key,lookup=corpus.index.__contains__)
    phase("query_detection_gate")
    if dec.output is None or dec.status not in ("SEARCH_READY","RECOVERED_LOCAL"):
        return dict(question="[QUERY_DEFERRED]",identity_state="DEFERRED",query_placeholders=[],documents=[]),set(),dict(route="DEFERRED",candidate_count=0,query_gate_reason=dec.reason,query_gate_detail=dec.diagnostic_code,phase_seconds=timings)
    require(dec.external_transfer_approved is False,"QUERY_EGRESS")
    manifest=dec.output.safe_token_manifest
    names=list(dict.fromkeys(canonicalize("person",text[e["start"]:e["end"]]) for e in manifest if e["label"]=="person"))
    proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=corpus.regions.__contains__)
    regs=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)))
    mask=cap.meta["mask_intervals"]
    if os.getenv("AEGIS_V7_QUERY_RECOVERY_V8")=="1" and dec.status=="RECOVERED_LOCAL":
        # Newly protected source positions must also be absent from the
        # local semantic representation. Retain all original detector masks.
        mask=list(mask)+list(dec.output.replacement_intervals)
    record={"mask_intervals":mask,"entities":cap.typed}
    qp_=" ".join("".join(" " if any(e["start"]<=j<e["end"] for e in mask) else ch for j,ch in enumerate(text)).split())
    qm=marked_view(text,record,names)
    if needs_partial_name_refinement(registry,corpus.names,names,manifest,regs):
        # Do not disclose candidate names or assume one person's records.
        spans=[(e["start"],e["end"]) for e in manifest if e["label"]=="person"]
        pending=(names[0],spans[0][0],spans[0][1]) if len(spans)==1 else None
        return dict(question="[인물]",identity_state="AMBIGUOUS_PARTIAL_NAME",query_placeholders=[],documents=[]),set(),dict(route="CLARIFY_PARTIAL_NAME",candidate_count=0,partial_subject=pending)
    if not (qp_ or manifest or names or regs):
        return dict(question="[QUERY_DEFERRED]",identity_state="DEFERRED",query_placeholders=[],documents=[]),set(),dict(route="DEFERRED",candidate_count=0)
    phase("query_projection")
    v=rt["dense"].encode([qp_],"single_query")
    phase("dense_query_encoding")
    dense_scores=(v@rt["dv"].T)[0];passage_scores=(v@rt["pv"].T)[0]
    ds=dict(zip(dids,map(float,dense_scores)));kl=lex.score(kiwi_terms(kiwi,qp_));dr=ranked(dids,ds,{});kr=ranked([d for d,v in kl.items() if v>0],kl,{})
    req,ns,exact,rs,route=corpus.conditions(manifest,names,regs);sem=fusion([(dr,2),(kr,1)],20);base,_=condition_ranks(sem,ns,req,rs,exact)
    cond=lambda d:(cov(d,req),cov(d,rs),cov(d,ns));expected=(len(req),len(rs),len(ns))
    state,person_docs=registry.select(names,manifest,allowed)
    k=adaptive_k(base,cond,route,state)
    if route=="name" and rt.get("name_k_override") is not None:k=rt["name_k_override"]
    can_ce=route in ("name","semantic","mixed") and bool(qp_)
    use_passage=route in ("name","mixed") and can_ce
    n=ce.pairs;logits={};ce_seconds=0.0;local_prior_applied=False
    final_v5=os.getenv("AEGIS_V7_RETRIEVAL_V5")=="1"
    semantic_v6=os.getenv("AEGIS_V7_SEMANTIC_V6")=="1"
    semantic_options={}
    evidence_v7=os.getenv("AEGIS_V7_EVIDENCE_V7")=="1"
    local_scores={};evidence_v7_pruned=0
    semantic_only=route=="semantic" and not any(expected) and not (manifest or names or regs)
    topic_passage=bool(evidence_v7 and semantic_only and qp_)
    topic_views={};topic_dense={}
    if topic_passage:
        from .v7_evidence_selection_v7 import topic_scores
        # The document vectors may dilute relevant sections of a long record.
        # Reuse existing masked passage vectors, with identical ACL scope.
        ps,topic_views=best_passages(passage_scores,passages,indices,())
        require(set(ps)==set(dids)<=allowed,"V7_TOPIC_PASSAGE_SCOPE")
        topic_dense=dict(document_max=max(ds.values(),default=-1.),
                         passage_max=max(ps.values(),default=-1.))
        pr=ranked(dids,ps,{})
        sem=fusion([(dr,1),(pr,2),(kr,1)],20)
        base,_=condition_ranks(sem,ns,req,rs,exact)
        ds=topic_scores(ds,ps)
        dr=ranked(dids,ds,{})
    phase("candidate_generation")
    if use_passage:
        ps,views=best_passages(passage_scores,passages,indices,names)
        # Independent target-local score for a single known name. Keep the
        # original document/passsage scores and use this only as a rank hint.
        if evidence_v7 and route=="name" and len(names)==1 and not req and not rs:
            for d in dids:
                ix=[i for i in indices[d] if any(n==v or suffix(v,n) for n in names for v in passages[i][1])]
                if ix:
                    i=max(ix,key=lambda j:(float(passage_scores[j]),-j))
                    local_scores[d]=float(passage_scores[i]);views[d]=passages[i][0]
        # Experimental reranking only, not identity resolution. For ambiguous
        # exact names, score the best passage containing that name rather than
        # a semantically similar passage belonging to another person.
        if os.getenv("AEGIS_V7_NAME_CONTEXT_V2")=="1" and state in ("AMBIGUOUS_NAME","UNRESOLVED_NAME") and len(names)==1:
            for d in dids:
                ix=[i for i in indices[d] if any(n==v or suffix(v,n) for n in names for v in passages[i][1])]
                if ix:
                    i=max(ix,key=lambda j:(float(passage_scores[j]),-j))
                    # A local name view may be useful for CE without erasing
                    # the independent semantic recall signal of the document.
                    if not final_v5:ps[d]=float(passage_scores[i])
                    views[d]=passages[i][0]
        pr=ranked(dids,ps,{})
        sem2=fusion([(dr,1),(pr,1),(kr,1)],20)
        pbase,_=condition_ranks(sem2,ns,req,rs,exact)
        combined=sorted(set(pbase)|set(base)|person_docs,key=lambda d:(tuple(-v for v in cond(d)),-sem2.get(d,0),-cov(d,exact),d))
        prior=registry_ranks(combined,sem2,person_docs,req,ns,rs,exact)[0]
        if os.getenv("AEGIS_V7_LOCAL_PRIOR_V4")=="1" and route=="name" and len(names)==1 and not req and not rs:
            from .v7_retrieval_local_prior import local_prior
            prior,k,local_prior_applied=local_prior(prior,cond,expected,ds,
                {d:local_scores.get(d,ps[d]) for d in ps} if evidence_v7 else ps,kl,k)
        prefix=focused_prefix(prior,cond,k)
        if len(prefix)>=2:
            ce_start=time.perf_counter();logits=dict(zip(prefix,ce.score([(qp_,views[d]) for d in prefix])));ce_seconds=time.perf_counter()-ce_start
        result=rank_with_ce(prior,prefix,logits,cond)
        if final_v5 and local_prior_applied and logits:
            from .v7_retrieval_final_v5 import blended_name
            result=blended_name(prior,prefix,logits,cond)
    else:
        prefix=base[:k] if can_ce else []
        if len(prefix)>=2 or (len(prefix)==1 and route=="semantic" and rt.get("relevance_gate",False)):
            ce_start=time.perf_counter();logits=dict(zip(prefix,ce.score([(qp_,topic_views[d] if topic_passage else corpus.plain[d]) for d in prefix])));ce_seconds=time.perf_counter()-ce_start
        result=rank_with_ce(base,prefix,logits,cond)
        result,_=registry_ranks(result,sem,person_docs,req,ns,rs,exact)
    signals=dict(max_dense=max(ds.values(),default=-1.),max_bm25=max(kl.values(),default=0.),
        max_ce=max(logits.values()) if logits else None,condition_present=bool(req or ns or rs or manifest or names or regs),
        ce_scored=len(logits),topic_passage=topic_passage,**topic_dense)
    if rt.get("relevance_gate",False) and relevance_rejected(route,signals):
        phase("rerank_and_selection");timings["cross_encoder_subset"]=round(ce_seconds,4)
        return dict(question="[NO_RELEVANT_EVIDENCE]",identity_state="NO_RELEVANT_EVIDENCE",
            query_placeholders=[],documents=[]),set(),dict(route=route,candidate_count=0,reserve_count=0,
            ce_pairs=ce.pairs-n,phase_seconds=timings,ranked_ids=[],selected_ids=[],
            relevance_signals=signals,relevance_rejected=True)
    if evidence_v7 and semantic_only and not signals["condition_present"] and result:
        from .v7_evidence_selection_v7 import semantic_rank
        result=semantic_rank(result,dr,kr,prefix,logits,ds)
    elif final_v5 and not semantic_v6 and route=="semantic" and not signals["condition_present"]:
        from .v7_retrieval_final_v5 import semantic_tail
        result=semantic_tail(result,dr,kr)
    chosen,prov=provisional_selection(result,ds,cond,expected,route)
    if route=="semantic" and not prov:
        rejected=clear_gap(chosen,ds,.02)
        chosen=[d for d in chosen if d not in rejected]

    rescue=None
    if use_passage:chosen,rescue=rescue_top1(result,chosen,cond,expected,ps,prov)
    if evidence_v7 and route=="name" and local_scores:
        from .v7_evidence_selection_v7 import name_prune
        old_count=len(chosen)
        chosen=name_prune(chosen,ds,local_scores,logits,prov,rescue,cond,expected)
        evidence_v7_pruned=old_count-len(chosen)
    reserve=reserve_candidates(result,chosen,cond,expected,route)
    # Keep the existing V4 semantic evidence selection. Candidate expansion
    # happens AFTER selection, so it cannot worsen top-20 evidence or change
    # the HCX packet. Diagnostic discovery lists are not displayed/restored.
    if semantic_v6 and not evidence_v7 and semantic_only and not signals["condition_present"]:
        from .v7_semantic_discovery import semantic_discovery
        result,semantic_options=semantic_discovery(result,dr,kr,ds)
        require(all(set(v)<=allowed for v in semantic_options.values()),"SEMANTIC_ACL_SCOPE")
    require(set(chosen)<=set(result)<=allowed and not set(reserve)&set(chosen),"FINAL_SCOPE")
    row=dict(expected_condition=expected,selected=[dict(document_id=d,source_hash=ready[d],
        condition=cond(d),status="PROVISIONAL_ONLY" if prov or d==rescue else "RETRIEVED_UNVERIFIED") for d in chosen],
        reserve=[dict(document_id=d,source_hash=ready[d],condition=cond(d),status="RESERVE_UNVERIFIED") for d in reserve])
    phase("rerank_and_selection")
    timings["cross_encoder_subset"]=round(ce_seconds,4)
    mentions,attrs=rt["mentions"],rt["attrs"]
    decision=gate_query(row,req,ns,rs,names,manifest,registry,mentions,attrs,allowed)
    # Preserve provisional status in the serving adapter even for top1 rescue.
    provisional={e["document_id"] for e in row["selected"] if e["status"]=="PROVISIONAL_ONLY"}
    for e in decision["decisions"]:
        if e["document_id"] in provisional:
            e["partial_condition"]=True
            e["local_claim_candidates"]=[]
    qtext=dec.output.sanitized_text
    qmeta=A.query_aliases(qtext,manifest)
    payload,aliases=A.build_payload(qtext,decision,corpus.text,mentions,attrs,mapping,chosen,[],names,regs,corpus)
    payload["query_placeholders"]=[dict(alias=v,label=l) for v,l in qmeta.values()]
    payload=A.graph_payload(payload,mentions,attrs,registry,decision,qmeta)
    # Counts only: the locally validated region keys never leave the process.
    payload["query_region_condition_count"]=len(regs)
    payload["competing_groups"]=decision["competing_groups"]
    phase("evidence_and_payload")
    # Reuse identical scores for offline selection/ranking ablations only.
    ab={}
    if rt.get("selection_ab",False):
        from .v7_selection_ab import variants
        ab=variants(route,result,ds,cond,expected,ps if use_passage else None,
            prior if use_passage else None,prefix,logits,chosen,signals)
    # Shadow diagnostics only: do not affect selection or disclosure decisions.
    relevance_preview=[dict(document_id=d,dense=round(ds[d],6),bm25=round(kl.get(d,0.),6),
        ce=round(logits[d],6) if d in logits else None,selected=d in chosen) for d in result[:20]]
    return payload,aliases,dict(route=route,candidate_count=len(chosen),reserve_count=len(reserve),ce_pairs=ce.pairs-n,phase_seconds=timings,relevance_preview=relevance_preview,
        ranked_ids=list(result),selected_ids=list(chosen),relevance_signals=signals,
        relevance_rejected=False,registry_state=state,ce_prefix=list(prefix),selection_ab=ab,query_gate_reason=dec.reason,local_prior_applied=local_prior_applied,semantic_options=semantic_options,evidence_v7_pruned=evidence_v7_pruned)

def normalize_display(payload,out):
    # Source semantics remain separate. Never upgrade an excerpt to a verified
    # claim, never use candidate membership as restoration authorization.
    docs={d["document_id"]:d for d in payload["documents"]}
    cited=list(out.get("source_ids",[]))
    excerpts=list(out.get("excerpt_source_ids",[]))
    require(set(cited+excerpts)<=set(docs),"DISPLAY_SCOPE")
    for e in out.get("excerpts",[]):
        d=docs[e["document_id"]];lines=d["text"].splitlines()
        require(all(type(i) is int and 1<=i<=len(lines) for i in e["line_numbers"]),"EXCERPT_OFFSETS")
        require("\n".join(lines[i-1] for i in e["line_numbers"])==e["quote"],"EXCERPT_SOURCE_DRIFT")
    return dict(out,source_ids=cited,excerpt_source_ids=excerpts,
        display_source_ids=list(dict.fromkeys(cited+excerpts)),
        candidates=A.candidate_cards(payload),restore_authorized=False,
        serving_authorized=False,live_acl_tested=False)

def answer_packet(payload,aliases,call=None):
    reason=None;out=None
    if payload["identity_state"]=="NO_RELEVANT_EVIDENCE":
        return normalize_display(payload,dict(answer="현재 조회 가능한 업무 문서에서 질문과 관련된 근거를 찾지 못했습니다.",
            source_ids=[],used_document_ids=[],status="NO_RELEVANT_EVIDENCE",reason="RELEVANCE_GATE",restore_authorized=False))
    if payload["identity_state"]=="INVALID_QUERY":
        return normalize_display(payload,dict(answer="조회할 업무 내용을 질문해 주세요.",
            source_ids=[],used_document_ids=[],status="INVALID_QUERY",reason="INVALID_QUERY",restore_authorized=False))
    if payload["identity_state"]=="AMBIGUOUS_PARTIAL_NAME":
        return normalize_display(payload,dict(answer="정확한 업무 기록을 확인할 수 있도록 성을 포함한 이름을 알려주시겠어요?",
            source_ids=[],used_document_ids=[],status="CLARIFY_PARTIAL_NAME",reason="AMBIGUOUS_PARTIAL_NAME",restore_authorized=False))
    if payload["documents"] and payload["identity_state"] in ("AMBIGUOUS_OR_PENDING_NAME","AMBIGUOUS_OR_UNOWNED_ANCHOR","MULTI_SUBJECT"):
        # Do not turn a visible record into an assertion about a globally
        # ambiguous subject. Return document-local evidence without synthesis.
        out=extractive_response(payload,"IDENTITY_ATTRIBUTION_UNCERTAIN")
        if out is None:out=A.fallback(payload,"IDENTITY_ATTRIBUTION_UNCERTAIN")
        return normalize_display(payload,out)
    if payload["documents"]:
        owner=A.local_owner_lookup(payload)
        local=owner if owner is not None else A.local_inventory(payload)
        if local is not None and local["source_ids"]:
            try:
                out=A.validate_answer(local,payload,aliases)
                if owner is not None:
                    # Existing RE-linked occurrence validation is unchanged.
                    out["answer"]=out["answer"].replace("입력하신 ","문서에서 확인한 ",1).replace(
                        " 값과 일치하는 문서에서 연결된 인물은 다음과 같습니다.","와 연결된 인물은 다음과 같습니다.",1).replace(
                        "문서에 기재된 관계를 기준으로 한 결과이며, 실제 현재 소유권이나 동일 인물을 확정하는 것은 아닙니다.",
                        "문서에 기재된 정보 기준입니다.")
            except RuntimeError:reason="LOCAL_OUTPUT_VALIDATION"
        elif call is not None:
            try:
                obj,info=call(payload)
                if obj is None:reason=info.get("error","MODEL_NO_OUTPUT")
                else:
                    checked=A.validate_answer(obj,payload,aliases)
                    if checked["status"]=="CLARIFICATION_UNVERIFIED":reason="MODEL_CLARIFICATION"
                    else:
                        reason=protect_generated(payload,checked)
                        if reason=="DOCUMENT_LIST_RELEVANCE_UNCERTAIN":
                            out=extractive_response(payload,reason,restrict_ids=set(checked["source_ids"]))
                        elif not reason:out=checked
            except Exception as e:
                reason=str(e) if type(e) is RuntimeError and str(e).replace("_","").isalnum() else type(e).__name__
        else:reason="OFFLINE_ONLY"
    else:reason="QUERY_DEFERRED" if payload["identity_state"]=="DEFERRED" else "NO_CANDIDATES"
    if out is None:
        out=extractive_response(payload,reason) if payload["documents"] else None
    if out is None:out=A.fallback(payload,reason or "MODEL_NO_OUTPUT")
    if out.get("kind")=="DOCUMENT_LIST" and payload["identity_state"] in ("NAME_ONLY_HYPOTHESIS","OWNER_ANCHORED_HYPOTHESIS"):
        # Do not repeat a generic identity warning for ordinary record lookup.
        # This does not confirm a person ID or permit restoration.
        out["answer"]=out["answer"].removesuffix("\n이름 일치만으로 동일 인물이라고 확정할 수는 없습니다.")
    if not payload["documents"] and payload["identity_state"]!="DEFERRED":
        out["answer"]="현재 조회 가능한 문서에서 질문하신 내용을 확인하지 못했습니다."
    return normalize_display(payload,out)

def self_test():
    s=dict(max_dense=.32,max_ce=-10.8,condition_present=False)
    require(relevance_rejected("semantic",s) and not relevance_rejected("name",s)
        and not relevance_rejected("semantic",dict(s,condition_present=True))
        and not relevance_rejected("semantic",dict(s,max_ce=None)),"RELEVANCE_GATE_TEST")
    def no_provider(_):raise AssertionError("REJECTED_QUERY_PROVIDER_CALL")
    no=answer_packet(dict(question="[NO_RELEVANT_EVIDENCE]",identity_state="NO_RELEVANT_EVIDENCE",query_placeholders=[],documents=[]),set(),no_provider)
    require(not no["display_source_ids"] and not no["candidates"] and no["status"]=="NO_RELEVANT_EVIDENCE","RELEVANCE_EMPTY_TEST")
    require(all(command_exit(x) for x in ("/exit",r"\exit","\\exit\\","/EXIT/","/ exit",r"\ exit \ ", "/   EXIT /")),"CLI_EXIT_TEST")
    require(all(invalid_input(x) for x in ("","  ","?!","/help","\\exit\\")),"INVALID_INPUT_TEST")
    require(not any(invalid_input(x) for x in ("김가나","2026","AI","카드 결제","010-0000-0000")),"VALID_SHORT_QUERY_TEST")
    invalid,aliases,diag=query_packet("/help",{})
    require(not aliases and diag["candidate_count"]==0 and
        answer_packet(invalid,aliases)["status"]=="INVALID_QUERY","INVALID_NO_SEARCH_TEST")
    p=dict(question="[[Q1]] 처리 상태",identity_state="NAME_ONLY_HYPOTHESIS",
        query_placeholders=[dict(alias="[[Q1]]",label="person")],
        documents=[dict(document_id="D1",text="업무\n[[P1]] | 신청 | 진행 중",partial_condition=False,
            matching_occurrences=[dict(query_alias="[[Q1]]",occurrence="[[P1]]",match="EXACT_NAME_TOKEN",line_number=2)],
            attributes=[],local_person_groups=[])])
    o=answer_packet(p,{"[[Q1]]","[[P1]]"})
    require(o["status"]=="EXTRACTIVE_EVIDENCE" and o["display_source_ids"]==["D1"] and not o["source_ids"] and not o["restore_authorized"],"DISPLAY_FALLBACK_TEST")
    e=answer_packet(dict(p,documents=[]),set())
    require(not e["display_source_ids"] and not e["restore_authorized"],"NO_EVIDENCE_TEST")
    from types import SimpleNamespace
    registry=SimpleNamespace(by_name={"가상민":{"G1"},"나상민":{"G2"}})
    require(ambiguous_partial_name(registry,["상민"],[dict(label="person")],()),"PARTIAL_NAME_TEST")
    require(not ambiguous_partial_name(registry,["가상민"],[dict(label="person")],()),"EXACT_NAME_TEST")
    require(not ambiguous_partial_name(registry,["상민"],[dict(label="person"),dict(label="phone_number")],()),"ANCHORED_NAME_TEST")
    require(not ambiguous_partial_name(SimpleNamespace(by_name={"가상민":{"G1"}}),["상민"],[],()),"UNIQUE_SUFFIX_TEST")
    require(not needs_partial_name_refinement(registry,{"가상민"},["상민"],[],()),"ACL_PARTIAL_SINGLE_VISIBLE")
    require(needs_partial_name_refinement(registry,{"가상민","나상민"},["상민"],[],()),"ACL_PARTIAL_MULTIPLE_VISIBLE")
    require(not needs_partial_name_refinement(registry,{"가상연"},["상민"],[],()),"ACL_NO_VISIBLE_MATCH")
    require(not needs_partial_name_refinement(registry,{"가상민"},["가상민"],[],()),"ACL_EXACT_NAME")
    require(not needs_partial_name_refinement(SimpleNamespace(by_name={"가상민":{"G1"}}),{"가상민"},["상민"],[],()),"ACL_UNIQUE_SUFFIX")
    def unexpected_call(_):raise AssertionError("AMBIGUOUS_MODEL_CALL")
    uncertain=answer_packet(dict(p,identity_state="AMBIGUOUS_OR_PENDING_NAME"),{"[[P1]]","[[Q1]]"},unexpected_call)
    require(uncertain["status"]=="EXTRACTIVE_EVIDENCE" and not uncertain["source_ids"],"AMBIGUOUS_DOCUMENT_ONLY")
    ambiguous=answer_packet(dict(p,identity_state="AMBIGUOUS_PARTIAL_NAME",documents=[]),set(),lambda _:None)
    require(ambiguous["status"]=="CLARIFY_PARTIAL_NAME" and not ambiguous["display_source_ids"],"CLARIFY_RESPONSE_TEST")
    print("V7_FINAL_LIVE_SMOKE_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true");p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=4)
    p.add_argument("--snapshot",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json")
    p.add_argument("--documents",type=Path,default=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--model-dir",type=Path);p.add_argument("--embedding-cache",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/embedding_cache")
    p.add_argument("--send-synthetic",action="store_true")
    p.add_argument("--rebuild-db",action="store_true",help="Read-only 5546 DB and stored BGE vectors; no corpus inference")
    p.add_argument("--startup-only",action="store_true",help="Verify startup and exit without answering")
    p.add_argument("--relevance-gate",action="store_true",help="Opt-in candidate relevance rejection in local smoke only")
    a=p.parse_args()
    self_test()
    if a.self_test:return
    require(1<=a.threads<=8 and 1<=a.batch<=16,"LAB_ARGS")
    os.umask(0o077)
    require(a.embedding_cache.resolve().is_relative_to((Path.home()/"aegis_private_audit").resolve()),"CACHE_SCOPE")
    rt=load_runtime(a)
    rt["relevance_gate"]=a.relevance_gate
    rt["verify_current"]()
    emit("V7_FINAL_RUNTIME_STARTUP_OK",db="aegisrag_v7_rebuild" if a.rebuild_db else "aegisrag_v7_e2e",
         registry_drift_check="validated_chain_sha256" if a.rebuild_db else "full_chain",
         docs=len(rt["ready"]),document_vectors=len(rt["dv"]),passage_vectors=len(rt["pv"]),
         stored_vectors=a.rebuild_db,db_writes=False)
    if a.startup_only:return
    call=None
    if a.send_synthetic:
        import requests
        session=requests.Session();session.trust_env=False
        env=rt["env"]
        api_key=next((env.get(k) for k in ("LLM_API_KEY","CLOVA_STUDIO_API_KEY","CLOVA_API_KEY","HCX_API_KEY") if env.get(k)),None)
        require(api_key and env.get("LLM_MODEL","HCX-007").upper()=="HCX-007","HCX_CONFIG")
        def call(payload):
            return A.call_with_backoff(lambda:A.hcx_call(session,api_key,payload),retries=1,base=30,max_wait=60,
                notify=lambda n,w,err:emit("V7_HCX_429_RETRY",retry=n,wait_seconds=w,provider_code=err.get("provider_code")))
    emit("V7_FINAL_LIVE_READY",docs=len(rt["ready"]),synthetic_only=True,hcx=a.send_synthetic,
        policy="retriever_final_v3+safe_final_v1",live_acl=False,restore=False)
    print("합성 데이터 질문만 입력하세요. 독립 질문 테스트이며 멀티턴은 연결 전입니다. 종료: /exit",flush=True)
    while True:
        try:text=input("질문> ").strip()
        except (EOFError,KeyboardInterrupt):break
        if command_exit(text):break
        if not text or len(text)>2000:continue
        try:
            t=time.perf_counter()
            payload,aliases,diag=query_packet(text,rt)
            retrieval=time.perf_counter()-t
            t_answer=time.perf_counter();out=answer_packet(payload,aliases,call)
            t_verify=time.perf_counter();rt["verify_current"]()
            emit("V7_FINAL_RELEVANCE_SHADOW",route=diag["route"],candidates=diag.get("relevance_preview",[]),policy_changed=a.relevance_gate,rejected=diag.get("relevance_rejected",False))
            emit("V7_FINAL_QUERY_TIMING",route=diag["route"],ce_pairs=diag.get("ce_pairs",0),
                phase_seconds=diag.get("phase_seconds",{}),answer_seconds=round(t_verify-t_answer,4),
                db_postcheck_seconds=round(time.perf_counter()-t_verify,4),
                cross_encoder_subset_of="rerank_and_selection")
            emit("V7_FINAL_LIVE_ANSWER",route=diag["route"],status=out["status"],candidate_count=diag["candidate_count"],
                display_source_ids=out["display_source_ids"],retrieval_seconds=round(retrieval,3),
                total_seconds=round(time.perf_counter()-t,3),restore_authorized=False)
            print(out["answer"],flush=True)
            if out["candidates"]:
                print("\n[검색 후보 — 정답 확정 아님]",flush=True)
                for candidate in out["candidates"]:
                    print(f"- {candidate['document_id']}: {candidate['title']}",flush=True)
        except Exception as e:
            code=str(e) if type(e) is RuntimeError and str(e).replace("_","").isalnum() else type(e).__name__
            emit("V7_FINAL_LIVE_STOP",reason=code)
            break

if __name__=="__main__":main()
