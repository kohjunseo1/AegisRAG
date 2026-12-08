"""Isolated 5546 writer rehearsal. Always rolls back, never approves a document.

For the synthetic corpus only: unresolved review items are conservatively
MASKed for this test (not administrator adjudication). Executes actual storage
SQL, verifies the approval chain, vector provenance, F2 scores and duplicate
guard inside one transaction, then rolls everything back. No HTTP/auth bypass
or commit option is provided. Real authenticated approval is a later step.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from collections import defaultdict
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import (connect,guard,LOCK,DB,PORT,COL_NAMES,canonical,sha,
    vector_meta,encode_inputs,vec_sql,vec_hash)
from .v7_rebuild_runtime import read_base,read_detected,load_vectors
from .v7_rebuild_append_preflight import state,identity,seal,DEFAULT_CACHE
from .v7_rebuild_append_lab import read_scores,rehearse
from .v7_gb_store import DEFAULT_ARTIFACT,load
from .v7_raw_ingestion import read_source,load_detector
from .v7_review_registry import committed_snapshot,source_index,validate_transition,FIELD,AUTO_ACTION,AUTO_PREFIX,AUTO_LOGIN
from .v7_retrieval_final_v3 import Dense,Corpus,Registry,plain,passage_views
from .v7_document_review import (detector_protection,review_items,review_choices,
    prepare_document,APPROVAL,REASON_PREFIX)
from .v7_ingestion_stage import build,scope,TOKEN,POLICY
from .v7_er_final_policy import scoped
from .s2_pseudonymizer import make_hmac_token
from .v7_ranking import require,emit

TEST_ACTOR=9223372036854770000
TEST_LOG=9223372036854770001
TABLES=("auth.user_info","auth.role_info","auth.permission_change_log","rag.document_info",
        "rag.chunks","rag.v7_embedding","vault.person_mention","vault.person",
        "vault.token_map","vault.v7_registry_base","vault.v7_f2_meta","vault.v7_f2_score",
        "auth.data_version")


def fingerprint(cur):
    # Digest rows on the server; no raw vault values are logged.
    out={}
    for table in TABLES:
        cur.execute("SELECT count(*),md5(coalesce(string_agg(h,',' ORDER BY h),'')) "
                    "FROM (SELECT md5(to_jsonb(t)::text) AS h FROM "+table+" t) x")
        out[table]=cur.fetchone()
    return out


def old_storage(cur,ready):
    cur.execute("SELECT doc_id,kind,ordinal,input_sha256,model_fingerprint,vector_sha256,embedding::text "
                "FROM rag.v7_embedding WHERE doc_id=ANY(%s) ORDER BY doc_id,kind,ordinal",(sorted(ready),))
    vectors=cur.fetchall()
    cur.execute("SELECT chunk_id,doc_id,chunk_idx,masked_text,tokens,mention_text,embedding::text "
                "FROM rag.chunks WHERE doc_id=ANY(%s) ORDER BY chunk_id",(sorted(ready),))
    chunks=cur.fetchall()
    cur.execute("SELECT "+",".join(COL_NAMES)+",pid FROM vault.person_mention "
                "WHERE doc_id=ANY(%s) ORDER BY doc_id,owner_key",(sorted(ready),))
    mentions=cur.fetchall()
    return vectors,chunks,mentions


def storage_plan(doc,row,typed,initial_chunks,snap,key):
    """Rebuild only the new document's held rows from the validated append registry."""
    ordered=sorted(initial_chunks,key=lambda c:c[2])
    require(ordered and [c[2] for c in ordered]==list(range(len(ordered))) and
            all(c[1]==doc for c in ordered),"REVIEW_CHUNK_SEQUENCE")
    index,view="\n".join(c[4] for c in ordered),"\n".join(c[6] for c in ordered)
    rev=source_index(snap)[doc]
    refs={m["mention_ref"]:"<PERSON_"+scope(key,"mention",[m["document_id"],m["source_hash"],m["start"],m["end"]])+">"
          for m in snap["mentions"]}
    groups=[];group_for={}
    for g in snap["groups"]:
        tokens=sorted(refs[x] for x in g["mention_refs"])
        local=sorted(refs[x] for x in g["mention_refs"] if any(
            m["mention_ref"]==x and m["document_id"]==doc for m in snap["mentions"]))
        # Stage only new local members; global membership remains in the
        # authoritative signed registry. Existing held rows are immutable.
        if local:
            gid=scope(key,"candidate_group",local)
            groups.append(dict(candidate_group_id=gid,mention_tokens=local,status="PROVISIONAL"))
            group_for.update({t:gid for t in local})
    ownership={e["occurrence_ref"]:e for e in snap["ownership"]}
    records=[];evidence=[]
    for e in typed:
        a,b,l=e["start"],e["end"],e["label"]
        t,_=make_hmac_token(key,l,row["text"][a:b])
        r=dict(start=a,end=b,label=l,value_token=t,view_token=t)
        if l=="person":
            mt=refs[scoped(key,"mention",[doc,rev,a,b])]
            r.update(view_token=mt,candidate_group_id=group_for[mt])
        else:
            owner=ownership.get(scoped(key,"attribute_occurrence",[doc,rev,l,a,b]))
            if owner:
                evidence.append(dict(doc_id=doc,label=l,start=a,end=b,value_token=t,
                    owner_mention_candidates=sorted(refs[x] for x in owner["mention_refs"]),
                    status="PROVISIONAL",restore_authorized=False))
        records.append(r)
    require(TOKEN.findall(index)==[r["value_token"] for r in records],"APPEND_RENDER_TOKEN_ORDER")
    plan=dict(schema="aegisrag_local_ingestion_v1",scope="A187_DEVELOPMENT_ONLY",
        external_transfer_approved=False,cross_doc_auto_transfer_enabled=False,
        documents=[dict(doc_id=doc,index_text=index,mention_text=view,records=records,
                        external_transfer_approved=False)],
        candidate_groups=groups,excluded_documents=[],ownership_evidence=evidence)
    _,rebuilt,mapping,mentions,counts=build(plan,{doc:row},key,make_hmac_token)
    # Preserve the original prepared chunk boundaries and embedding inputs.
    # Group refinement changes metadata, not the index/mention rendering.
    require("\n".join(c[4] for c in rebuilt)==index and "\n".join(c[6] for c in rebuilt)==view,"APPEND_CHUNK_RENDER_DRIFT")
    require(all(c[0]==f"{doc}#{i}" and c[5]==sorted(set(TOKEN.findall(c[4]))) for i,c in enumerate(ordered)),"APPEND_CHUNK_TOKEN_DRIFT")
    counts["chunks"]=len(ordered)
    return ordered,mapping,mentions,counts


def pending(cur,doc,rev):
    cur.execute("SELECT privacy_status,source_hash FROM rag.document_info WHERE document_id=%s FOR UPDATE",(doc,))
    require(cur.fetchall()==[("REVIEW_REQUIRED",rev)],"APPEND_NOT_PENDING")
    for table in ("rag.chunks","vault.person_mention","rag.v7_embedding","vault.v7_f2_score"):
        cur.execute("SELECT count(*) FROM "+table+" WHERE doc_id=%s",(doc,))
        require(cur.fetchone()[0]==0,"APPEND_ALREADY_INDEXED")


def write_candidate(cur,doc,rev,typed,choices,excluded,base,snap,chunks,mapping,mentions,
                    inputs,vectors,meta,old_payload,new_records,key,*,actor_id=None,automatic=False):
    from psycopg.types.json import Jsonb
    pending(cur,doc,rev)
    require(not automatic or (actor_id is not None and not choices and not excluded),"AUTO_WRITER_SCOPE")
    audit=dict(doc_id=doc,source_hash=rev,typed=typed,choices=choices,excluded=excluded,
        confirmed=not automatic,rollback_rehearsal_only=actor_id is None,extra_masks=[],
        **({"automatic":True,"gate_decision":"READY_FOR_LOCAL_PSEUDONYMIZATION"} if automatic else {}),
        **{FIELD:dict(previous_revision=base["snapshot_revision"],snapshot=snap)})
    if actor_id is None:
        # Only the rollback rehearsal can use this locked, transaction-local actor.
        cur.execute("""INSERT INTO auth.role_info(role_code,role_name,search_scope,can_manage_users)
            VALUES ('ADMIN','rollback test','NONE',true) ON CONFLICT(role_code) DO NOTHING""")
        cur.execute("""INSERT INTO auth.user_info(user_id,login_id,password_hash,role_code,status,
            must_change_password,can_review_persons) OVERRIDING SYSTEM VALUE
            VALUES (%s,'__v7_rollback_test__','DISABLED_TEST_ONLY','ADMIN','LOCKED',true,false)""",(TEST_ACTOR,))
        cur.execute("""INSERT INTO auth.permission_change_log(log_id,actor_user_id,target_role_code,
            action,reason,after_value) OVERRIDING SYSTEM VALUE VALUES (%s,%s,'ADMIN',%s,%s,%s)""",
            (TEST_LOG,TEST_ACTOR,APPROVAL,"ROLLBACK_REHEARSAL_NOT_REAL_APPROVAL",Jsonb(audit)))
        log_id=TEST_LOG
    elif automatic:
        cur.execute("""SELECT user_id FROM auth.user_info WHERE user_id=%s AND login_id=%s
            AND status=\'LOCKED\' AND must_change_password AND NOT can_review_persons FOR UPDATE""",(actor_id,AUTO_LOGIN))
        require(cur.fetchall()==[(actor_id,)],"AUTO_SERVICE_ACTOR")
        cur.execute("""INSERT INTO auth.permission_change_log(actor_user_id,target_role_code,
            action,reason,after_value) VALUES (%s,\'ADMIN\',%s,%s,%s) RETURNING log_id""",
            (actor_id,AUTO_ACTION,"Privacy Gate 및 독립 잔여 보호 검사 통과",Jsonb(audit)))
        log_id=cur.fetchone()[0]
    else:
        cur.execute("""SELECT u.user_id FROM auth.user_info u JOIN auth.role_info r USING(role_code)
            WHERE u.user_id=%s AND u.role_code='ADMIN' AND u.status='ACTIVE'
            AND NOT u.must_change_password AND u.can_review_persons AND r.can_manage_users
            FOR UPDATE OF u,r""",(actor_id,))
        require(cur.fetchall()==[(actor_id,)],"APPEND_ADMIN_PERMISSION")
        cur.execute("""INSERT INTO auth.permission_change_log(actor_user_id,target_role_code,
            action,reason,after_value) VALUES (%s,'ADMIN',%s,%s,%s) RETURNING log_id""",
            (actor_id,APPROVAL,"관리자 원문 및 보호 범위 검토 완료",Jsonb(audit)))
        log_id=cur.fetchone()[0]
    for t,(l,n,o) in mapping.items():
        cur.execute("SELECT label,normalized,originals FROM vault.token_map WHERE token=%s FOR UPDATE",(t,))
        old=cur.fetchone()
        if old:
            require(old[:2]==(l,n),"APPEND_TOKEN_COLLISION")
            if not o<=set(old[2]):
                cur.execute("UPDATE vault.token_map SET originals=%s WHERE token=%s",(sorted(set(old[2])|o),t))
        else:
            cur.execute("INSERT INTO vault.token_map(token,label,normalized,originals) VALUES (%s,%s,%s,%s)",
                        (t,l,n,sorted(o)))
    cur.executemany("INSERT INTO vault.person_mention("+",".join(COL_NAMES)+
        ",status,policy_version,sensitivity) VALUES ("+",".join(["%s"]*len(COL_NAMES))+",'held',%s,'strict')",
        [tuple(Jsonb(m[n]) if n=="evidence" else m[n] for n in COL_NAMES)+(POLICY,) for m in mentions])
    cur.executemany("INSERT INTO rag.chunks(chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text,embedding) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)",
        [(*c,vec_sql(vectors[plain(c[4])])) for c in chunks])
    fp=sha(canonical(meta))
    cur.executemany("INSERT INTO rag.v7_embedding VALUES (%s,%s,%s,%s,%s,%s,%s::vector)",
        [(d,k,i,sha(t.encode()),fp,vec_hash(vectors[t]),vec_sql(vectors[t])) for d,k,i,t in inputs])
    cur.executemany("INSERT INTO vault.v7_f2_score VALUES (%s,%s,%s,%s,%s,%s)",
        [(*r["occurrence"],r["input_hmac"],Jsonb(r["probabilities"])) for r in new_records])
    combined=dict(meta=old_payload["meta"],records=sorted(old_payload["records"]+new_records,
        key=lambda r:tuple(r["occurrence"])))
    data=seal(key,combined);tag=json.loads(data)["tag"]
    cur.execute("UPDATE vault.v7_f2_meta SET auth_tag=%s,artifact_sha256=%s WHERE version='v1'",(tag,sha(data)))
    require(cur.rowcount==1,"APPEND_F2_META_UPDATE")
    cur.execute("UPDATE rag.document_info SET privacy_status='READY',privacy_reason=%s,pipeline_version=%s "
                "WHERE document_id=%s AND privacy_status='REVIEW_REQUIRED' AND source_hash=%s",
                ((AUTO_PREFIX if automatic else REASON_PREFIX)+str(log_id),POLICY,doc,rev))
    require(cur.rowcount==1,"APPEND_STATE_UPDATE")
    return combined,sha(data)


def verify_candidate(cur,a,key,base,snap,old_ready,doc,dense,meta,old,payload,new_records,combined,*,persistent=False):
    detected,ready=read_detected(cur,a.documents,key)
    require(set(ready)-set(old_ready)=={doc},"APPEND_READY_DELTA")
    require(committed_snapshot(cur,base,detected,key,ready)==snap,"APPEND_CHAIN_READBACK")
    require(read_scores(cur,key)==combined,"APPEND_F2_READBACK")
    require(old_storage(cur,old_ready)==old,"APPEND_OLD_STORAGE_DRIFT")
    cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens FROM rag.chunks c "
                "JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' "
                "ORDER BY c.doc_id,c.chunk_idx")
    rows=cur.fetchall()
    ts=sorted({t for *_,tokens in rows for t in tokens if not t.startswith("region_v1_")})
    cur.execute("SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)",(ts,))
    mapping={t:(l,n) for t,l,n in cur.fetchall()}
    require(set(mapping)==set(ts),"APPEND_MAPPING_COVERAGE")
    registry=Registry(snap,detected,key,ready,allow_append_preflight=True)
    bydoc=defaultdict(set)
    for _,d,_,_,tokens in rows:
        bydoc[d].update(t for t in tokens if not t.startswith("region_v1_"))
    require(set(bydoc)==set(ready) and all(bydoc[d]==registry.doc_tokens[d] for d in ready),"APPEND_TOKEN_SCOPE")
    corpus=Corpus(rows,mapping,registry.group_rows,key,set(ready))
    for d,t,es in detected:
        require(TOKEN.findall(corpus.text[d])==[make_hmac_token(key,e["label"],t[e["start"]:e["end"]])[0]
                    for e in es],"APPEND_TOKEN_ORDER")
    dids=sorted(ready);passages=[];indices={}
    for d in dids:
        views=passage_views(corpus.text[d],mapping)
        indices[d]=list(range(len(passages),len(passages)+len(views)));passages.extend(views)
    dv,pv=load_vectors(cur,meta,dense,dids,corpus,passages,indices)
    for table in ("vault.person_mention","rag.v7_embedding","vault.v7_f2_score"):
        cur.execute("SELECT count(*) FROM "+table+" t JOIN rag.document_info d ON d.document_id=t.doc_id "
                    "WHERE d.privacy_status<>'READY'")
        require(cur.fetchone()[0]==0,"APPEND_NONREADY_STORAGE")
    cur.execute("SELECT count(*) FROM vault.person");require(cur.fetchone()[0]==0,"APPEND_CONFIRMED_PID")
    try:pending(cur,doc,ready[doc])
    except RuntimeError as e:require(str(e)=="APPEND_NOT_PENDING","APPEND_DUPLICATE_GUARD_ERROR")
    else:raise RuntimeError("APPEND_DUPLICATE_ACCEPTED")
    emit("V7_REBUILD_WRITER_INSIDE_TRANSACTION",doc_id=doc,ready=len(ready),
        groups=len(snap["groups"]),mentions=len(snap["mentions"]),document_vectors=len(dv),
        passage_vectors=len(pv),new_f2_rows=len(new_records),old_storage_unchanged=True,
        duplicate_rejected=True,registry_chain_validated=True,persistent_approval=persistent)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--doc",required=True)
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args()
    require(1<=a.threads<=8 and 1<=a.batch<=16,"APPEND_ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"]);doc=a.doc
    base,rows,ready,summary,fp=state(a,env,key)
    require(doc in summary["pending_ids"],"APPEND_NOT_PENDING")
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        before=fingerprint(cur);old=old_storage(cur,ready)
        payload,f2hash=read_scores(cur,key)
        _,meta,_=read_base(cur,a.documents,key)
    raw=read_source(a.documents);row=raw[doc];text=row["text"]
    rev=hashlib.sha256(text.encode()).hexdigest()
    detector=load_detector(a)
    orig,masks,events=detector_protection(text,detector)
    items=review_items(text,orig,masks,events)
    choices={x["id"]:"MASK" for x in items}
    typed,excluded=review_choices(text,orig,masks,events,choices)
    _,initial_chunks,_,_=prepare_document(doc,row,typed,[],detector,key,excluded=excluded)
    del detector
    emit("V7_REBUILD_WRITER_TEST_INPUT",doc_id=doc,review_items=len(items),
         typed_spans=len(typed),unresolved_policy="MASK_TEST_ONLY",approved=False)
    with tempfile.TemporaryDirectory(prefix="v7-writer-test-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        import benchmark_a187_finish as Z
        require(payload["meta"]==identity(a,S,base,fp),"APPEND_F2_META_DRIFT")
        fit=load(a,key,S)
        snap,new_records=rehearse(a,key,S,Z,fit,base,rows,ready,payload["records"],
                                  [(doc,text,typed)],single=True)
    validate_transition(base,snap,sorted(rows+[(doc,text,typed)]),key,doc)
    chunks,mapping,mentions,counts=storage_plan(doc,row,typed,initial_chunks,snap,key)
    mp={t:(l,n) for t,(l,n,_) in mapping.items()}
    masked="\n".join(c[4] for c in sorted(chunks,key=lambda c:c[2]))
    inputs=[(doc,"document",0,plain(masked))]
    inputs.extend((doc,"passage",i,t) for i,(t,_) in enumerate(passage_views(masked,mp)))
    dense=Dense(a.batch,a.threads)
    require(vector_meta(dense)==meta,"APPEND_ENCODER_DRIFT")
    vectors=encode_inputs(dense,inputs,chunks)
    emit("V7_REBUILD_WRITER_NEW_VECTORS",document_vectors=1,passage_vectors=len(inputs)-1,
         unique_inputs=len(vectors),old_embedding_inference=0)
    # No connection context manager that could accidentally commit.
    c=connect(env)
    try:
        with c.cursor() as cur:
            guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            require(fingerprint(cur)==before,"APPEND_TRANSACTION_CAS")
            require(read_scores(cur,key)==(payload,f2hash),"APPEND_F2_CAS")
            combined=write_candidate(cur,doc,rev,typed,choices,excluded,base,snap,
                chunks,mapping,mentions,inputs,vectors,meta,payload,new_records,key)
            verify_candidate(cur,a,key,base,snap,ready,doc,dense,meta,old,payload,new_records,combined)
    finally:
        c.rollback();c.close()
        with connect(env) as c2,c2.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require(fingerprint(cur)==before,"APPEND_ROLLBACK_DRIFT")
            require(read_scores(cur,key)==(payload,f2hash),"APPEND_ROLLBACK_F2")
        emit("V7_REBUILD_WRITER_ROLLBACK_VERIFIED",db=DB,port=PORT,
             all_tables_unchanged=True,document_still_pending=True,persistent_db_writes=False)
    emit("V7_REBUILD_WRITER_REHEARSAL_PASS",doc_id=doc,old_f2_inference=0,gb_training=False,
         old_embedding_inference=0,actual_sql_tested=True,actual_admin_approval=False,
         committed=False)


if __name__=="__main__":main()
