"""Read-only 5546 append preflight and one-time authenticated F2 baseline cache.

No approval, DB writes, NER, embedding inference, target Gold, or GB training.
Only the initial READY scope is supported at this stage; never use the 5545
experiment cache as the rebuilt corpus cache.
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
from collections import Counter
from . import v7_reer_bridge as J
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect, canonical, digest, sha, DB, PORT
from .v7_rebuild_runtime import read_base, read_detected
from .v7_review_registry import source_index, prior_tuple
from .v7_rebuild_parity import compare
from .v7_er_final_policy import row_manifest, scoped
from .v7_er_append_guard_v3 import probabilities_by_occurrence
from .v7_raw_ingestion import infer_registry, load_relation_policies
from .v7_gb_store import DEFAULT_ARTIFACT, read_private, write_new, private_path, load, metadata
from .s2_pseudonymizer import make_hmac_token
from .v7_ranking import require, emit

DEFAULT_CACHE=J.AUDIT/"e2e_runtime"/"models"/"rebuild_f2_baseline_v1.json"


def state(a,env,key):
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snap,meta,source=read_base(cur,a.documents,key)
        rows,ready=read_detected(cur,a.documents,key)
        require(source_index(snap)==ready,"REBUILD_APPEND_INITIAL_SCOPE")
        prior_tuple(snap,rows,key)
        cur.execute("SELECT document_id,privacy_status FROM rag.document_info ORDER BY document_id")
        states=dict(cur.fetchall())
        cur.execute("SELECT doc_id,kind,ordinal,input_sha256,model_fingerprint,vector_sha256 FROM rag.v7_embedding ORDER BY doc_id,kind,ordinal")
        vectors=cur.fetchall()
        require(all(d in ready and k in ("document","passage") for d,k,*_ in vectors),"APPEND_VECTOR_SCOPE")
        require({d for d,k,i,*_ in vectors if k=="document" and i==0}==set(ready)
                and sum(k=="document" for _,k,*_ in vectors)==len(ready),"APPEND_DOCUMENT_VECTOR_SCOPE")
        require({d for d,k,*_ in vectors if k=="passage"}==set(ready),"APPEND_PASSAGE_SCOPE")
        cur.execute("SELECT count(*) FROM rag.chunks WHERE embedding IS NULL")
        require(cur.fetchone()[0]==0,"APPEND_CHUNK_VECTOR_MISSING")
        cur.execute("SELECT count(*) FROM vault.person")
        require(cur.fetchone()[0]==0,"APPEND_CONFIRMED_PID")
        cur.execute("SELECT count(*) FROM rag.chunks")
        chunks=cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM auth.permission_change_log WHERE action='V7_DOCUMENT_REVIEW_APPROVE'")
        approvals=cur.fetchone()[0]
        require(approvals==0,"APPEND_EXISTING_APPROVALS")
    summary=dict(db=DB,port=PORT,states=dict(Counter(states.values())),
        pending_ids=sorted(d for d,s in states.items() if s=="REVIEW_REQUIRED"),
        chunks=chunks,groups=len(snap["groups"]),mentions=len(snap["mentions"]),
        ownership=len(snap["ownership"]),pending_identities=len(snap["pending"]),
        document_vectors=sum(k=="document" for _,k,*_ in vectors),
        passage_vectors=sum(k=="passage" for _,k,*_ in vectors),db_writes=False)
    fingerprint=sha(canonical([source,snap["snapshot_revision"],sorted(states.items()),vectors,chunks,approvals]))
    return snap,rows,ready,summary,fingerprint


def record_rows(key,docs,mapping,probs):
    manifest=row_manifest(docs,mapping)
    store=probabilities_by_occurrence(manifest,mapping,probs)
    return [{"occurrence":list(v),"input_hmac":scoped(key,"f2_row_v1",sig),
             "probabilities":pp} for v,(sig,pp) in sorted(store.items())]


def validate_rows(key,records,docs,mapping):
    manifest=row_manifest(docs,mapping)
    require(isinstance(records,list),"F2_RECORDS")
    by={tuple(r["occurrence"]):r for r in records}
    require(len(by)==len(records) and set(by)==set(manifest),"F2_BASELINE_COVERAGE")
    result=[None]*len(mapping)
    for v,(i,sig) in manifest.items():
        r=by[v];pp=r["probabilities"]
        require(r["input_hmac"]==scoped(key,"f2_row_v1",sig),"F2_BASELINE_INPUT_DRIFT")
        require(isinstance(pp,list) and len(pp)==len(mapping[i][1]) and
                all(type(x) in (int,float) and 0<=x<=1 for x in pp),"F2_BASELINE_SCORE_SHAPE")
        result[i]=pp
    require(all(p is not None for p in result),"F2_BASELINE_ORDER")
    return result


def seal(key,payload):
    return canonical(dict(payload=payload,tag=scoped(key,"rebuild_f2_cache_v1",payload)))


def unseal(key,data):
    obj=json.loads(data);payload=obj["payload"]
    require(hmac.compare_digest(obj["tag"],scoped(key,"rebuild_f2_cache_v1",payload)),"F2_BASELINE_AUTH")
    return payload


def identity(a,S,snap,fp):
    return dict(schema="rebuild_f2_baseline_v1",db=DB,port=PORT,
        base_snapshot_revision=snap["snapshot_revision"],state_fingerprint=fp,
        gb_artifact_sha256=sha(read_private(a.gb_artifact)),model_meta=metadata(a,S),
        raw_inference_sha256=digest(Path(__file__).with_name("v7_raw_ingestion.py")))


def bootstrap_registry(a,env,key,snap,rows,ready,fit,capture):
    """Reproduce the actual frozen construction scope; never change the DB graph."""
    from . import config
    if not config.V7_HOLDOUT2_FINAL:
        return infer_registry(a,rows,key,fit=fit,on_f2=capture)
    from . import v7_holdout2_baseline as H
    from .v7_holdout2_improve import verify_source,merge_registry
    origin=H.ROOT/"baseline_v2";final=H.ROOT/"improved_v1"
    verify_source(origin)
    require(a.documents.resolve()==(final/H.FILES[0]).resolve(),"H2_F2_FINAL_SOURCE")
    manifest=json.loads((final/"manifest.json").read_text())
    seal_info=json.loads((final/"ingestion_complete.json").read_text())
    old=json.loads((origin/"candidate.json").read_text())
    improved=json.loads((final/"candidate.json").read_text())
    require(manifest["public_sha256"]==H.digest(a.documents)
        and H.digest(origin/H.FILES[0])==manifest["public_sha256"]
        and seal_info["candidate_sha256"]==H.digest(final/"candidate.json")
        and seal_info["prediction_sha256"]==H.digest(final/"detection_predictions.jsonl")
        and improved["registry"]==snap and improved["old_identity_graph_preserved"] is True,
        "H2_F2_FINAL_PROVENANCE")
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT candidate_sha256 FROM vault.v7_registry_base WHERE version='v1'")
        require(cur.fetchall()==[(seal_info["candidate_sha256"],)],"H2_F2_FINAL_DB_CANDIDATE")
    old_snap=old["registry"];old_ready=source_index(old_snap)
    require(old_ready and all(ready.get(d)==h for d,h in old_ready.items()),"H2_F2_BASE_SCOPE")
    recovered=set(ready)-set(old_ready)
    # Verify the exact typed inputs of both original inference batches.
    bydoc={d:es for d,_,es in rows}
    from .v7_review_registry import span_keys
    for candidate,ids in ((old,set(old_ready)),(improved,set(ready))):
        plan={d["doc_id"]:d["records"] for d in candidate["ingestion"]["documents"]}
        require(set(plan)==ids and all(span_keys(plan[d])==span_keys(bydoc[d]) for d in ids),"H2_F2_TYPED_INPUT_DRIFT")
    # The original recovery loop followed the order of excluded documents.
    # The baseline ingestion loop used lexicographically sorted IDs.
    lookup={d:(d,t,es) for d,t,es in rows}
    baseline_rows=[lookup[d] for d in sorted(old_ready)]
    recovered_ids=[x["doc_id"] for x in old["ingestion"]["excluded_documents"] if x["doc_id"] in recovered]
    require(len(recovered_ids)==len(recovered) and set(recovered_ids)==recovered,"H2_F2_RECOVERED_SCOPE")
    new_rows=[lookup[d] for d in recovered_ids]
    emit("V7_H2_F2_BATCH_REPLAY",baseline_documents=len(baseline_rows),recovered_documents=len(new_rows),
         cross_batch_merge=False,db_writes=False)
    rebuilt_old=infer_registry(a,baseline_rows,key,fit=fit,on_f2=capture)
    parity=compare(prior_tuple(old_snap,baseline_rows,key),prior_tuple(rebuilt_old,baseline_rows,key),set(old_ready))
    emit("V7_H2_F2_BASE_BATCH_PARITY",**parity)
    require(parity["exact_common_scope_parity"],"H2_F2_BASE_BATCH_DRIFT")
    if not new_rows:return rebuilt_old
    rebuilt_new=infer_registry(a,new_rows,key,fit=fit,on_f2=capture)
    return merge_registry(rebuilt_old,rebuilt_new,key)


def run(a,env,key):
    snap,rows,ready,summary,fp=state(a,env,key)
    emit("V7_REBUILD_APPEND_PREFLIGHT",**summary)
    if a.preflight:return
    path=private_path(a.f2_cache)
    if a.bootstrap:require(not path.exists(),"F2_BASELINE_ALREADY_EXISTS")
    with tempfile.TemporaryDirectory(prefix="v7-rebuild-f2-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        fit=load(a,key,S)
        meta=identity(a,S,snap,fp)
        if a.bootstrap:
            records=[]
            def capture(docs,mapping,probs):
                records.extend(record_rows(key,docs,mapping,probs))
                validate_rows(key,records,docs,mapping)
            emit("V7_REBUILD_F2_BOOTSTRAP_START",ready_documents=len(rows),
                 one_time=True,gb_training=False,ner_inference=False,embedding_inference=False)
            rebuilt=bootstrap_registry(a,env,key,snap,rows,ready,fit,capture)
            records.sort(key=lambda r:tuple(r["occurrence"]))
            # Verify the cached row inputs against the exact future append
            # build across all READY records before installing anything.
            from tools.benchmark_s2_ownership_o4 import refine,nodes_for
            from tools.benchmark_s2_identity_graph import team_source,suffix
            def token(_,lab,val):return make_hmac_token(key,lab,val)
            _,_,docs,mapping=J.build(rows,team_source(False),
                S.E.team4_source(J.AUDIT/"source_cache/team4"/S.E.REV,False),token,
                refine,nodes_for,suffix,{"locked_policies":load_relation_policies(a)},S.B)
            validate_rows(key,records,docs,mapping)
            parity=compare(prior_tuple(snap,rows,key),prior_tuple(rebuilt,rows,key),set(ready))
            emit("V7_REBUILD_F2_REGISTRY_PARITY",**parity)
            require(parity["exact_common_scope_parity"],"F2_BASELINE_REGISTRY_DRIFT")
            require(state(a,env,key)[4]==fp and identity(a,S,snap,fp)==meta,"F2_BASELINE_STATE_DRIFT")
            payload=dict(meta=meta,records=records)
            data=seal(key,payload)
            require(unseal(key,data)==payload,"F2_BASELINE_ROUNDTRIP")
            write_new(path,data)
            require(read_private(path)==data,"F2_BASELINE_READBACK")
            emit("V7_REBUILD_F2_BASELINE_SAVED",relation_rows=len(records),
                 ready_documents=len(rows),artifact_sha256=sha(data),db_writes=False)
        else:
            from tools.benchmark_s2_ownership_o4 import refine,nodes_for
            from tools.benchmark_s2_identity_graph import team_source,suffix
            payload=unseal(key,read_private(path))
            require(payload["meta"]==meta,"F2_BASELINE_META_DRIFT")
            def token(_,lab,val):return make_hmac_token(key,lab,val)
            _,_,docs,mapping=J.build(rows,team_source(False),
                S.E.team4_source(J.AUDIT/"source_cache/team4"/S.E.REV,False),token,
                refine,nodes_for,suffix,{"locked_policies":load_relation_policies(a)},S.B)
            validate_rows(key,payload["records"],docs,mapping)
            require(state(a,env,key)[4]==fp and identity(a,S,snap,fp)==meta,"F2_BASELINE_STATE_DRIFT")
            emit("V7_REBUILD_F2_BASELINE_VERIFIED",ready_documents=len(rows),
                 relation_rows=len(mapping),f2_model_inference=0,gb_training=False,
                 embedding_inference=0,db_writes=False)


def self_test():
    key=b"T"*32
    v=("A","phone_number",4,8);m=("A",0,3)
    mapping={0:(v,[m],[[0]])}
    docs=[dict(text="synthetic",rows=[dict(index=0,groups=[[0]],pairs=[{"f":{}}])])]
    records=record_rows(key,docs,mapping,[[.7]])
    require(validate_rows(key,records,docs,mapping)==[[.7]],"F2_BASELINE_TEST")
    require(unseal(key,seal(key,records))==records,"F2_BASELINE_SEAL_TEST")
    bad=[dict(records[0],input_hmac="wrong")]
    try:validate_rows(key,bad,docs,mapping)
    except RuntimeError as e:require(str(e)=="F2_BASELINE_INPUT_DRIFT","F2_BASELINE_TEST_ERROR")
    else:raise RuntimeError("F2_BASELINE_DRIFT_ACCEPTED")
    try:unseal(b"U"*32,seal(key,records))
    except RuntimeError as e:require(str(e)=="F2_BASELINE_AUTH","F2_BASELINE_TEST_ERROR")
    else:raise RuntimeError("F2_BASELINE_AUTH_ACCEPTED")
    emit("V7_REBUILD_APPEND_SELF_TEST_PASS")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    for mode in ("self-test","preflight","bootstrap","verify"):
        g.add_argument("--"+mode,action="store_true")
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=J.HOME/"Downloads/a187_finish")
    p.add_argument("--data",type=Path)
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--f2-cache",type=Path,default=DEFAULT_CACHE)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();self_test()
    if a.self_test:return
    require(1<=a.threads<=8 and 1<=a.batch<=16,"APPEND_ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    env=target_guard();run(a,env,bytes.fromhex(env["HMAC_KEY"]))


if __name__=="__main__":main()
