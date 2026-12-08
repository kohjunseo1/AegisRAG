"""Fast, post-Holdout2 improvement. Reuse the sealed baseline, re-detect only
excluded docs, run F2 only on recovered docs, preserve old identity graph and
copy exact matching verified vectors from a read-only baseline DB. New DB 5548.
No gold used until the same retrieval evaluator runs. No automatic cross-batch
identity merge; uncertain attributes are not restored."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
import numpy as np
from . import v7_holdout2_baseline as H
from .v7_ranking import require,emit
from .v7_er_final_policy import scoped
from .v7_raw_ingestion import read_source,load_detector,infer_registry,storage_plan,load_relation_policies
from .v7_ingestion_stage import build
from .s2_pseudonymizer import make_hmac_token
from .v7_retrieval_final_v3 import Registry,plain
from .v7_gb_store import DEFAULT_ARTIFACT
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload

def verify_source(d):
    m=json.loads((d/"manifest.json").read_text())
    seal=json.loads((d/"ingestion_complete.json").read_text())
    require(m["public_sha256"]==H.digest(d/H.FILES[0]) and seal["candidate_sha256"]==H.digest(d/"candidate.json")
        and seal["prediction_sha256"]==H.digest(d/"detection_predictions.jsonl"),"H2_RECOVERY_BASELINE_DRIFT")
    require((d/"baseline_summary.json").is_file() and (d/"inference_frozen.json").is_file(),"H2_RECOVERY_BASELINE_INCOMPLETE")
    return m

def merge_registry(old,new,key):
    out=dict(old);out.pop("snapshot_revision")
    for field in ("source_index","mentions","groups","pending","ownership"):
        out[field]=old[field]+new[field]
    out["snapshot_revision"]=scoped(key,"snapshot",out)
    return out

def build_candidate(a,d,origin,key):
    m=verify_source(origin)
    raw=read_source(d/H.FILES[0]);old=json.loads((origin/"candidate.json").read_text())
    pred=H.read_jsonl(origin/"detection_predictions.jsonl");byid={r["id"]:r for r in pred}
    require(len(raw)==len(byid)==756 and set(raw)==set(byid),"H2_RECOVERY_SCOPE")
    old_plan=old["ingestion"];old_rows=[(x["doc_id"],raw[x["doc_id"]]["text"],
        [{k:r[k] for k in ("label","start","end")} for r in x["records"]]) for x in old_plan["documents"]]
    ready={x["document_id"]:x["source_hash"] for x in old["registry"]["source_index"]}
    Registry(old["registry"],old_rows,key,ready)
    from .v7_restricted_recovery import recover,VALUE_ERRORS
    from .v7_email_boundary import EmailBoundaryDetector
    det=EmailBoundaryDetector(load_detector(a));prepared={};rows=[];excluded=[];diag=Counter();audit=[]
    t=time.perf_counter()
    for i,x in enumerate(old_plan["excluded_documents"],1):
        did=x["doc_id"];row=raw[did];out=None
        if x["reason"]=="detector_review" or x["reason"] in VALUE_ERRORS:
            try:
                typed,meta=det.detect(row["text"])
                actual={(e["label"],e["start"],e["end"]) for e in typed}
                previous={(e["label"],e["start"],e["end"]) for e in byid[did]["entities"]}
                require(actual==previous,"H2_RECOVERY_DETECTION_DRIFT")
                out,info=recover(did,row,typed,meta,det,key)
            except Exception as e:
                info=dict(reason="recovery_failed_"+(str(e) if type(e) is RuntimeError and str(e).replace("_","").isalnum() else type(e).__name__))
        else:info=dict(reason=x["reason"])
        diag[info["reason"]]+=1
        if out is None:excluded.append(x)
        else:
            prepared[did]=out
            es=[{k:e[k] for k in ("label","start","end")} for e in out.safe_token_manifest]
            rows.append((did,row["text"],es))
            byid[did].update(gate_status="READY",gate_reason="restricted_mask_ready")
            audit.append(dict(id=did,previous_status=x["status"],previous_reason=x["reason"],**info,
                protection=[{k:e[k] for k in ("start","end","kind")} for e in out.replacement_intervals]))
        emit("H2_RECOVERY_PROGRESS",done=i,total=len(old_plan["excluded_documents"]),recovered=len(rows),reason=info["reason"])
    del det
    H.jsonlout(d/"recovery_protection.jsonl",audit)
    H.jsonout(d/"recovery_summary.json",dict(recovered=len(rows),outcomes=dict(diag),seconds=time.perf_counter()-t,
        old_ready=len(ready),cross_batch_identity_merge=False,manual_approval=False))
    # Do not fit or rebuild previously validated old identity groups.
    if rows:
        load_relation_policies(a)
        with tempfile.TemporaryDirectory(prefix="v7-h2-recover-") as td:
            J.install_imports(a.source,Path(td))
            import benchmark_a187_scope as S
            from .v7_gb_store import load
            fit=load(a,key,S);new=infer_registry(a,rows,key,fit=fit)
        subraw={r[0]:raw[r[0]] for r in rows}
        new_plan,_=storage_plan(subraw,prepared,[],rows,new,key)
        registry=merge_registry(old["registry"],new,key)
        plan=dict(old_plan,excluded_documents=excluded)
        for field in ("documents","candidate_groups","ownership_evidence"):
            plan[field]=old_plan[field]+new_plan[field]
    else:registry=old["registry"];plan=old_plan
    allrows=old_rows+rows
    Registry(registry,allrows,key,{x["document_id"]:x["source_hash"] for x in registry["source_index"]})
    _,_,_,_,counts=build(plan,raw,key,make_hmac_token)
    states=dict(Counter(r["gate_status"] for r in pred))
    require(states["READY"]==counts["ready"] and sum(states.values())==756,"H2_RECOVERY_COUNT")
    final=dict(old,registry=registry,ingestion=plan,counts=counts,states=states,
        holdout2_informed_improvement=True,old_identity_graph_preserved=True)
    # An old batch seed cannot describe a separately rebuilt recovery graph.
    # Historical Holdout2 recovery uses its explicit batch replay bootstrap.
    final.pop('f2_seed',None)
    H.jsonout(d/"candidate.json",final)
    H.jsonlout(d/"detection_predictions.jsonl",pred)
    bytype=Counter((str(raw[r["id"]]["doc_type"]),r["gate_status"]) for r in pred)
    H.jsonout(d/"gate_summary.json",dict(documents=len(pred),states=states,
        reasons=dict(Counter(r["gate_status"]+":"+r["gate_reason"] for r in pred)),
        by_type=[dict(doc_type=k[0],status=k[1],count=v) for k,v in sorted(bytype.items())]))
    emit("H2_RECOVERY_CANDIDATE",states=states,recovered=len(rows),old_ready=len(ready))

def reuse(origin,env,key):
    from . import v7_rebuild_store as S
    def vectors(dense,meta,inputs,chunks):
        import psycopg
        from .data_version import fingerprint
        old=SimpleNamespace(candidate=origin/"candidate.json",documents=origin/H.FILES[0])
        _,_,oldchunks,_,_,_,oldinputs=S.load_candidate(old,key)
        want={(x[0],x[1],x[2]):S.sha(x[3].encode()) for x in oldinputs}
        oldchunk={x[0]:S.sha(plain(x[4]).encode()) for x in oldchunks}
        byhash={}
        def add(h,v):
            require(v.dtype==np.float32 and v.shape==(1024,) and np.isfinite(v).all() and abs(float(np.linalg.norm(v))-1)<1e-4,"H2_REUSE_VECTOR")
            require(h not in byhash or S.vec_hash(byhash[h])==S.vec_hash(v),"H2_REUSE_HASH_CONFLICT")
            byhash[h]=v
        with psycopg.connect(host="127.0.0.1",port=5547,dbname="aegisrag_v7_holdout2",
             user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as con,con.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SELECT current_database(),current_user")
            require(cur.fetchone()==("aegisrag_v7_holdout2","migration_user"),"H2_REUSE_DB")
            cur.execute("SELECT version,key_fingerprint,status FROM auth.data_version")
            require(cur.fetchall()==[("v1",fingerprint(key.hex()),"BUILDING")],"H2_REUSE_VERSION")
            cur.execute("SELECT candidate_sha256,embedding_meta FROM vault.v7_registry_base WHERE version='v1'")
            require(cur.fetchall()==[(H.digest(origin/"candidate.json"),meta)],"H2_REUSE_META")
            cur.execute("SELECT doc_id,kind,ordinal,input_sha256,model_fingerprint,vector_sha256,embedding::text FROM rag.v7_embedding")
            seen=set();fp=S.sha(S.canonical(meta))
            for doc,kind,idx,h,m,vh,text in cur.fetchall():
                k=(doc,kind,idx);v=S.vec_parse(text)
                require(want.get(k)==h and m==fp and S.vec_hash(v)==vh,"H2_REUSE_INDEX")
                seen.add(k);add(h,v)
            require(seen==set(want),"H2_REUSE_INDEX_SCOPE")
            cur.execute("SELECT chunk_id,masked_text,embedding::text FROM rag.chunks")
            seen=set()
            for cid,text,v in cur.fetchall():
                h=S.sha(plain(text).encode());require(oldchunk.get(cid)==h,"H2_REUSE_CHUNK")
                seen.add(cid);add(h,S.vec_parse(v))
            require(seen==set(oldchunk),"H2_REUSE_CHUNK_SCOPE")
        texts=list(dict.fromkeys([x[3] for x in inputs]+[plain(c[4]) for c in chunks]))
        cached={t:byhash[S.sha(t.encode())] for t in texts if S.sha(t.encode()) in byhash}
        missing=[t for t in texts if t not in cached]
        if missing:
            v=dense.encode(missing,"rebuild_unique")
            require(v.shape==(len(missing),1024) and v.dtype==np.float32 and np.isfinite(v).all() and np.allclose(np.linalg.norm(v,axis=1),1,atol=1e-4),"H2_NEW_VECTORS")
            cached.update(zip(missing,v))
        emit("H2_VECTOR_REUSE",reused=len(texts)-len(missing),new=len(missing),baseline_db_read_only=True)
        return cached
    return vectors

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage",choices=("all","build","store","retrieve","score"),default="all")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=4)
    a=p.parse_args()
    from . import config,v7_rebuild_store as S
    from .v7_acl_runtime import target_guard
    require(config.V7_HOLDOUT2_FINAL and (S.PORT,S.DB)==(5548,"aegisrag_v7_holdout2_final"),"H2_FINAL_TARGET")
    require(1<=a.threads<=8 and 1<=a.batch<=16,"H2_FINAL_ARGS")
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    origin=H.ROOT/"baseline_v2";d=H.ROOT/"improved_v1"
    a.source=RELATION_SOURCE;a.data=relation_payload()
    a.checkpoint=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123"
    a.cache=J.AUDIT/"epr17/epr18c3_cpu_scores";a.root=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47"
    a.gb_artifact=DEFAULT_ARTIFACT;a.model_dir=None;a.allow_download=False
    if a.stage in ("all","build"):
        m=verify_source(origin);require(not d.exists(),"H2_IMPROVED_EXISTS")
        d.mkdir(mode=0o700);(d/"gold").mkdir(mode=0o700)
        for name in H.FILES:
            src=origin/name if name==H.FILES[0] else origin/"gold"/name
            dst=d/name if name==H.FILES[0] else d/"gold"/name
            H.put(dst,src.read_bytes())
        m.update(code_commit=H.command("git","rev-parse","HEAD"),baseline_commit=m["code_commit"],
            db=S.DB,port=S.PORT,holdout2_informed_improvement=True,
            change="restricted residual masking; baseline identity and vectors reused; no cross-batch merge")
        H.jsonout(d/"manifest.json",m)
        H.check_manifest(d);build_candidate(a,d,origin,key)
    if a.stage in ("all","store"):
        H.check_manifest(d);S.migrate(env)
        a.candidate=d/"candidate.json";a.documents=d/H.FILES[0]
        plan=S.load_candidate(a,key)
        S.apply(a,env,key,plan,reuse_vectors=reuse(origin,env,key))
        H.jsonout(d/"ingestion_complete.json",dict(candidate_sha256=H.digest(a.candidate),
            prediction_sha256=H.digest(d/"detection_predictions.jsonl")))
        emit("H2_IMPROVED_STORAGE_COMPLETE",run=str(d))
    if a.stage in ("all","retrieve"):H.retrieve(a,d)
    if a.stage in ("all","score"):
        H.score(a,d)
        # Gold is accessed only here, after retrieval and prediction hashes
        # are sealed. No masking/serving decision uses these annotations.
        gold={str(r["id"]):H.span_set(r) for r in H.read_jsonl(d/"gold"/H.FILES[1])}
        recovered=H.read_jsonl(d/"recovery_protection.jsonl")
        counts=Counter()
        for r in recovered:
            spans=gold[r["id"]]
            wanted={i for _,a,b in spans for i in range(a,b)}
            protected={i for e in r["protection"] for i in range(e["start"],e["end"])}
            counts["documents"]+=1;counts["gold_characters"]+=len(wanted)
            counts["protected_gold_characters"]+=len(wanted&protected)
            counts["uncovered_gold_characters"]+=len(wanted-protected)
            counts["documents_with_uncovered_gold"]+=bool(wanted-protected)
        result=dict(counts)
        result["recovered_character_mask_recall"]=counts["protected_gold_characters"]/counts["gold_characters"] if counts["gold_characters"] else None
        result["scope"]="recovered_documents_only_not_full_corpus"
        H.jsonout(d/"recovery_mask_audit.json",result)
        emit("H2_RECOVERY_MASK_AUDIT",**result)
if __name__=="__main__":main()
