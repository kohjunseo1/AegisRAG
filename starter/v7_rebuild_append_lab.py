"""5546 F2 persistence and guarded pending-document append rehearsal.

Install only the authenticated READY baseline. Pending documents remain
REVIEW_REQUIRED; their scores and hypotheses are never persisted here.
No target Gold, GB training, embedding inference, or external model calls.
"""
import argparse
import os
import tempfile
from pathlib import Path
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard,LOCK,DB,PORT,sha
from .v7_rebuild_append_preflight import (
    state,identity,seal,unseal,record_rows,validate_rows,deferred_docs,deferred_occurrences,project_graph_rows,remap_scored_rows,DEFAULT_CACHE,
)
from .v7_gb_store import DEFAULT_ARTIFACT,read_private,load
from .v7_raw_ingestion import load_relation_policies,load_detector,read_source
from .v7_review_registry import prior_tuple,validate_transition
from .v7_rebuild_parity import compare
from .v7_er_append_guard_v3 import guarded_append,guard_self_test,partial_self_test
from .v7_er_final_policy import resolve,pair
from .v7_ranking import require,emit
from .s2_pseudonymizer import make_hmac_token


def table_state(cur):
    cur.execute("SELECT to_regclass('vault.v7_f2_meta'),to_regclass('vault.v7_f2_score')")
    a,b=cur.fetchone()
    require(bool(a)==bool(b),"F2_DB_PARTIAL_SCHEMA")
    return bool(a)


def read_scores(cur,key):
    require(table_state(cur),"F2_DB_NOT_INSTALLED")
    cur.execute("SELECT manifest,auth_tag,artifact_sha256 FROM vault.v7_f2_meta WHERE version='v1'")
    rows=cur.fetchall()
    require(len(rows)==1,"F2_DB_META")
    meta,tag,digest=rows[0]
    cur.execute("""SELECT doc_id,label,start_offset,end_offset,input_hmac,probabilities
        FROM vault.v7_f2_score ORDER BY doc_id,label,start_offset,end_offset""")
    records=[dict(occurrence=[d,l,a,b],input_hmac=h,probabilities=p)
             for d,l,a,b,h,p in cur.fetchall()]
    # Python ordering is the original canonical cache ordering.
    records.sort(key=lambda r:tuple(r["occurrence"]))
    payload=dict(meta=meta,records=records)
    import json
    from .v7_rebuild_store import canonical
    data=canonical(dict(payload=payload,tag=tag))
    require(sha(data)==digest,"F2_DB_DIGEST")
    require(unseal(key,data)==payload,"F2_DB_AUTH")
    return payload,digest


def install_payload(cur,key,payload,ready):
    """Publish F2 scores in the caller's transaction, including first load."""
    import json
    from psycopg.types.json import Jsonb
    records=payload["records"];meta=payload["meta"]
    require(all(r["occurrence"][0] in ready for r in records),"F2_INSTALL_SCOPE")
    data=seal(key,payload);tag=json.loads(data)["tag"]
    created=False
    if not table_state(cur):
        cur.execute("""CREATE TABLE vault.v7_f2_meta (
            version text PRIMARY KEY REFERENCES auth.data_version(version),
            manifest jsonb NOT NULL,auth_tag text NOT NULL,artifact_sha256 text NOT NULL)""")
        cur.execute("""CREATE TABLE vault.v7_f2_score (
            doc_id text NOT NULL REFERENCES rag.document_info(document_id),
            label text NOT NULL,start_offset integer NOT NULL CHECK(start_offset>=0),
            end_offset integer NOT NULL CHECK(end_offset>start_offset),
            input_hmac text NOT NULL,probabilities jsonb NOT NULL,
            PRIMARY KEY(doc_id,label,start_offset,end_offset))""")
        cur.execute("INSERT INTO vault.v7_f2_meta VALUES ('v1',%s,%s,%s)",
                    (Jsonb(meta),tag,sha(data)))
        cur.executemany("INSERT INTO vault.v7_f2_score VALUES (%s,%s,%s,%s,%s,%s)",
            [(*r["occurrence"],r["input_hmac"],Jsonb(r["probabilities"])) for r in records])
        created=True
    require(read_scores(cur,key)==(payload,sha(data)),"F2_INSTALL_READBACK")
    cur.execute("""SELECT count(*) FROM vault.v7_f2_score f
        JOIN rag.document_info d ON d.document_id=f.doc_id
        WHERE d.privacy_status<>'READY'""")
    require(cur.fetchone()[0]==0,"F2_NONREADY_SCORE")
    return created,sha(data)


def install(a,env,key,meta,ready,fp):
    payload=unseal(key,read_private(a.f2_cache))
    require(payload["meta"]==meta,"F2_INSTALL_META")
    with connect(env) as conn,conn.cursor() as cur:
        guard(cur)
        cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        require(state(a,env,key)[4]==fp,"F2_INSTALL_STATE_DRIFT")
        created,digest=install_payload(cur,key,payload,ready)
    emit("V7_REBUILD_F2_DB_INSTALLED",db=DB,port=PORT,relation_rows=len(payload["records"]),
         created=created,db_writes=created,document_state_changed=False,artifact_sha256=digest)


def review_rows(a,summary,ready):
    from .v7_document_review import detector_protection,review_items
    raw=read_source(a.documents)
    detector=load_detector(a)
    result=[]
    for doc in summary["pending_ids"]:
        require(doc not in ready and doc in raw,"APPEND_PENDING_SCOPE")
        text=raw[doc]["text"]
        typed,masks,events=detector_protection(text,detector)
        items=review_items(text,typed,masks,events)
        result.append((doc,text,typed))
        emit("V7_REBUILD_REVIEW_INPUT",doc_id=doc,typed_spans=len(typed),
             mentions=sum(e["label"]=="person" for e in typed),
             review_items=len(items),approved=False)
    require(result,"APPEND_NO_PENDING")
    return result


def rehearse(a,key,S,Z,fit,base,rows,ready,records,extra,*,single=False,score_only=False,precomputed=None,forward_only=False):
    import json
    import hashlib
    import time
    from threadpoolctl import threadpool_limits
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from .v7_reer_eval import validate,pairs
    from .v7_er_append_guard_v3 import validate_append_candidate
    B,H,F,P,D,C,R,E=S.B,S.H,S.F,S.P,S.D,S.C,S.R,S.E
    policies=load_relation_policies(a)
    model={"locked_policies":policies}
    payload=json.loads(J.locate_payload(a.data).read_text())
    require(payload["base_revision"]==J.REV and payload["source_revision"]==E.REV,"APPEND_PAYLOAD")
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
    def build(scope):return J.build(scope,own,t4,token,refine,nodes_for,suffix,model,B)
    single_complete=single and len(extra)==1 and not score_only
    def infer(scope,prior,all_records):
        t=time.perf_counter()
        scope_ids={d for d,_,_ in scope}
        scoped_records=[r for r in all_records if r["occurrence"][0] in scope_ids]
        if single_complete:require(len(scoped_records)==len(all_records),"APPEND_F2_SCOPE")
        deferred=deferred_docs(scoped_records);held=deferred_occurrences(scoped_records)
        full,base_features,ds,mp=build(scope)
        build_seconds=time.perf_counter()-t;t=time.perf_counter()
        probs=validate_rows(key,scoped_records,ds,mp,allow_deferred=True)
        active=project_graph_rows(scope,held,deferred)
        if held:
            dd,bb,_,projected=build(active)
            probs=remap_scored_rows(mp,probs,projected);mp=projected
        else:dd,bb=full,base_features
        validation_seconds=time.perf_counter()-t;t=time.perf_counter()
        ranked=B.fill(dd,mp,probs)
        nn,ps,fs=C.design(dd,bb,suffix,"confidence")
        sc=C.scores_for(fit,(nn,ps,fs)) if ps else {}
        gb_seconds=time.perf_counter()-t;t=time.perf_counter()
        _,_,flags=D.repair(dd,ranked,suffix)
        flags["union"].update(set(dd["attrs"])-set(ranked))
        ev=F.Fusion(dd,suffix,flags["union"],nn,sc=sc,t=.3)
        screen=P.local_links(dd,bb,ev)["screened"];best=R.proposals(dd,"best_f1")
        strong,blocked,holder,_=S.occurrence_rules(dd,own,token,refine)
        links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
        h=E.cluster(nn,sc,.5,True);f=H.features(dd);obs=Z.filtered_evidence(dd,links,ev)
        groups,_=Z.graph(nn,sc,h,f,obs,.35,"rank",suffix)
        gs=[set(g) for g in groups.values()]
        ls={v:tuple(sorted(ms)) for v,ms in links.items()}
        validate(gs,ls,set(dd["nodes"]),dd["attrs"])
        names={(d,e["start"],e["end"]):token(None,"person",t[e["start"]:e["end"]])[1]
               for d,t,es in active for e in es if e["label"]=="person"}
        scores={pair(*p):float(v) for p,v in sc.items()}
        local=pairs(dd["local"].values())
        graph_seconds=time.perf_counter()-t;t=time.perf_counter()
        _,proposal=resolve(gs,names,dd["attrs"],ls,scores,local,active)
        resolve_seconds=time.perf_counter()-t;t=time.perf_counter()
        attrs=dict(full["attrs"])
        for d,text,es in scope:
            if d not in deferred:continue
            for e in es:
                if e["label"]=="person":
                    names[d,e["start"],e["end"]]=token(None,"person",text[e["start"]:e["end"]])[1]
        rev={d:hashlib.sha256(t.encode()).hexdigest() for d,t,_ in scope}
        gg,ll,snap,diag=guarded_append(key,rev,prior,proposal,attrs,names,scope,local,scores,deferred_docs=deferred,held_occurrences=held)
        validate(gg,ll,set(names),attrs)
        emit('V7_APPEND_RELATION_PROFILE',documents=len(scope),build_seconds=round(build_seconds,4),score_validation_seconds=round(validation_seconds,4),gb_seconds=round(gb_seconds,4),graph_seconds=round(graph_seconds,4),resolve_seconds=round(resolve_seconds,4),append_guard_seconds=round(time.perf_counter()-t,4),old_f2_inference=0)
        return (gg,ll,attrs,names,{},snap),diag
    with threadpool_limits(limits=a.threads):
        if not single_complete:
            _,_,docs,mp=build(rows)
            validate_rows(key,records,docs,mp,allow_deferred=True)
        else:
            require(all(r['occurrence'][0] in ready for r in records),'APPEND_F2_SCOPE')
            emit('V7_APPEND_REDUNDANT_BASE_BUILD_SKIPPED',combined_manifest_validation=True)
        _,_,edocs,emp=build(extra)
        emit("V7_REBUILD_APPEND_F2_START",new_documents=len(extra),
             new_relation_rows=len(emp),reused_relation_rows=len(records))
        if precomputed is None:
            from . import config
            from .v7_f2_inference import score_checked, inference
            if edocs and (config.V7_HOLDOUT2 or config.V7_TEAM_STAGING):
                # Score all complete owner-candidate rows. Never fabricate
                # probabilities for attributes with unavailable competitors.
                ld=dict(documents=0,windows=0,unscored_pairs=[])
                def check_row_plan(deferred_indices):
                    if not deferred_indices:return
                    held={emp[i][0] for i in deferred_indices}
                    full_docs={v[0] for v in held}-{v[0] for i,(v,_,_) in emp.items() if i not in deferred_indices}
                    projected_rows=project_graph_rows(extra,held,full_docs)
                    _,_,_,projected=build(projected_rows)
                    # Check the actual remaining candidate universe before
                    # loading or running F2, without inventing any scores.
                    expected={v:set(ms) for i,(v,ms,_) in emp.items() if i not in deferred_indices}
                    actual={v:set(ms) for v,ms,_ in projected.values()}
                    require(actual==expected,"F2_PROJECTED_CANDIDATE_DRIFT")
                    emit("V7_APPEND_F2_PLAN_VALIDATED",scorable_rows=len(expected),deferred_rows=len(held),
                         model_inference=False,db_writes=False)
                probs=inference(a,S,payload,edocs,long_diagnostics=ld,review_boundary_alignment=True,
                                defer_unscored_rows=True,on_row_plan=check_row_plan)
            else:
                probs=score_checked(a,S,payload,edocs) if edocs else []
            new_records=record_rows(key,edocs,emp,probs,allow_deferred=True)
        else:
            new_records=precomputed
            validate_rows(key,new_records,edocs,emp,allow_deferred=True)
            emit("V7_REBUILD_APPEND_BATCH_SCORES_REUSED",relation_rows=len(new_records),f2_model_inference=0)
        require(not {tuple(r["occurrence"]) for r in records}&
                    {tuple(r["occurrence"]) for r in new_records},"APPEND_F2_COLLISION")
        combined=records+new_records
        emit("V7_REBUILD_APPEND_F2_COMPLETE",new_relation_rows=len(new_records),
             old_f2_inference=0,gb_training=False)
        if score_only:return new_records
        initial=prior_tuple(base,rows,key)
        def sequence(items,tag):
            previous=initial;scope=list(rows)
            for item in items:
                scope=sorted(scope+[item],key=lambda x:x[0])
                if item[0] in deferred_docs(new_records):
                    # New long document: do not recompute the old graph just
                    # to add explicitly unresolved mentions. The old scores
                    # and graph are authenticated, verified and immutable.
                    attrs=dict(previous[2]);names=dict(previous[3])
                    d,text,es=item
                    for e in es:
                        a0,b0,lab=e["start"],e["end"],e["label"]
                        tok,norm=token(None,lab,text[a0:b0])
                        if lab=="person":names[d,a0,b0]=norm
                        else:attrs[d,lab,a0,b0]=(lab,tok)
                    rev={d:hashlib.sha256(t.encode()).hexdigest() for d,t,_ in scope}
                    scoped=[r for r in combined if r["occurrence"][0] in rev]
                    held=deferred_docs(scoped)
                    gg,ll,snap,diag=guarded_append(key,rev,previous,([],{},{}),attrs,names,scope,set(),{},
                                                  deferred_docs=held,held_occurrences=deferred_occurrences(scoped))
                    validate(gg,ll,set(names),attrs)
                    nxt=(gg,ll,attrs,names,{},snap)
                    emit("V7_APPEND_LONG_DOCUMENT_ISOLATED",doc_id=d,ownership_asserted=False,
                         old_graph_recomputed=False,old_f2_inference=0)
                else:nxt,diag=infer(scope,previous,combined)
                validate_transition(previous[-1],nxt[-1],scope,key,item[0])
                checks=validate_append_candidate(key,scope,previous,nxt)
                parity=compare(initial,nxt,set(ready))
                require(parity["exact_common_scope_parity"],"APPEND_BASE_DRIFT")
                emit("V7_REBUILD_APPEND_STEP",sequence=tag,doc_id=item[0],
                     old_f2_inference=0,old_pairs_changed=parity["lost_pairs"]+parity["gained_pairs"],
                     old_owners_changed=parity["changed_owner_occurrences"],
                     new_pending=diag["new_pending"],decisions=diag["decisions"],**checks)
                previous=nxt
            return previous
        forward=sequence(extra,"forward")
        if single:
            require(len(extra)==1,"APPEND_SINGLE_SCOPE")
            return forward[-1],new_records
        if forward_only:return forward[-1],new_records
        reverse=sequence(list(reversed(extra)),"reverse")
    parity=(set(map(frozenset,forward[0]))==set(map(frozenset,reverse[0]))
            and forward[1]==reverse[1]
            and {p["mention_ref"] for p in forward[-1]["pending"]}==
                {p["mention_ref"] for p in reverse[-1]["pending"]})
    emit("V7_REBUILD_APPEND_ORDER",order_parity=parity,
         forward_groups=len(forward[0]),reverse_groups=len(reverse[0]),
         forward_pending=len(forward[-1]["pending"]),reverse_pending=len(reverse[-1]["pending"]))
    return parity,len(new_records)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    for mode in ("self-test","install-f2","verify-f2","review-preflight"):
        g.add_argument("--"+mode,action="store_true")
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--f2-cache",type=Path,default=DEFAULT_CACHE)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();guard_self_test();partial_self_test()
    if a.self_test:return
    require(1<=a.threads<=8 and 1<=a.batch<=16,"APPEND_ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    base,rows,ready,summary,fp=state(a,env,key)
    with tempfile.TemporaryDirectory(prefix="v7-rebuild-append-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        import benchmark_a187_finish as Z
        fit=load(a,key,S)
        meta=identity(a,S,base,fp)
        if a.install_f2:install(a,env,key,meta,ready,fp)
        with connect(env) as conn,conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            guard(cur);payload,digest=read_scores(cur,key)
            require(payload["meta"]==meta,"F2_DB_META_DRIFT")
            require(all(r["occurrence"][0] in ready for r in payload["records"]),"F2_DB_SCOPE")
        from tools.benchmark_s2_ownership_o4 import refine,nodes_for
        from tools.benchmark_s2_identity_graph import team_source,suffix
        def token(_,lab,val):return make_hmac_token(key,lab,val)
        _,_,docs,mp=J.build(rows,team_source(False),
            S.E.team4_source(J.AUDIT/"source_cache/team4"/S.E.REV,False),token,
            refine,nodes_for,suffix,{"locked_policies":load_relation_policies(a)},S.B)
        validate_rows(key,payload["records"],docs,mp)
        emit("V7_REBUILD_F2_DB_VERIFIED",relation_rows=len(mp),ready_documents=len(rows),
             artifact_sha256=digest,f2_model_inference=0,gb_training=False,db_writes=False)
        if a.review_preflight:
            extra=review_rows(a,summary,ready)
            parity,n=rehearse(a,key,S,Z,fit,base,rows,ready,payload["records"],extra)
            require(state(a,env,key)[4]==fp,"APPEND_STATE_DRIFT")
            with connect(env) as conn,conn.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                require(read_scores(cur,key)==(payload,digest),"APPEND_F2_DB_DRIFT")
            emit("V7_REBUILD_REVIEW_PREFLIGHT_RESULT",pending_documents=len(extra),
                 new_relation_rows=n,old_f2_inference=0,gb_training=False,embedding_inference=0,
                 order_parity=parity,approved=False,db_writes=False,target_gold_read=False,
                 actual_approval_writer_tested=False)
            require(parity,"APPEND_ORDER_DRIFT")


if __name__=="__main__":main()
