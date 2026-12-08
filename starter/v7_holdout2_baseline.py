"""Independent Holdout2 baseline orchestrator. No training, tuning, review
approval, external LLM calls or writes to the original databases.
Gold files are kept in a private subdirectory; retrieval receives only a
qid/query projection. Scores are calculated only after inference is frozen.
"""
import argparse
from collections import Counter,defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

ROOT=Path.home()/"aegis_private_audit/holdout2"
FILES=("holdout2_public.jsonl","holdout2_labeled.jsonl","holdout2_retrieval_queries_gold.jsonl")
EXPECTED_DOCS=756
EXPECTED_QUERIES=155
FROZEN="d64ffb03a0ebdef92b8045c9efd88b8c0d4dc654"

def need(ok,code):
    if not ok:raise RuntimeError(code)

def emit(tag,**data):print(tag,json.dumps(data,ensure_ascii=False,sort_keys=True),flush=True)
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def read_jsonl(p):
    with p.open(encoding="utf-8-sig") as f:return [json.loads(l) for l in f if l.strip()]
def put(p,data):
    with p.open("xb") as f:f.write(data.encode() if isinstance(data,str) else data)
def jsonout(p,obj):put(p,json.dumps(obj,ensure_ascii=False,indent=2)+"\n")
def jsonlout(p,rows):put(p,"".join(json.dumps(r,ensure_ascii=False)+"\n" for r in rows))
def command(*args):return subprocess.check_output(args,text=True).strip()

def prepare(a,d):
    need(a.zip is not None and a.zip.is_file(),"H2_ZIP_REQUIRED")
    need(not d.exists(),"H2_RUN_ALREADY_EXISTS")
    d.mkdir(mode=0o700,parents=True)
    (d/"gold").mkdir(mode=0o700)
    with zipfile.ZipFile(a.zip) as z:
        for name in FILES:
            found=[x for x in z.infolist() if not x.is_dir() and Path(x.filename).name==name and not x.filename.startswith("__MACOSX/")]
            need(len(found)==1 and found[0].file_size<100_000_000,"H2_ZIP_LAYOUT")
            dest=d/name if name==FILES[0] else d/"gold"/name
            put(dest,z.read(found[0]))
    rows=read_jsonl(d/FILES[0])
    need(len(rows)==EXPECTED_DOCS and len({r["id"] for r in rows})==len(rows)
        and all(isinstance(r["text"],str) for r in rows),"H2_PUBLIC_FORMAT")
    jsonout(d/"manifest.json",dict(code_commit=command("git","rev-parse","HEAD"),
        frozen_algorithm_parent=FROZEN,zip_sha256=digest(a.zip),
        public_sha256=digest(d/FILES[0]),documents=len(rows),blank_documents=sum(not r["text"].strip() for r in rows),
        model_or_threshold_changes=False,execution_fix="F2 512-token pair windows",db="aegisrag_v7_holdout2",port=5547,
        name_ce4=True,relevance_gate=True,email_boundary=True,external_llm=False))
    emit("H2_PREPARED",documents=len(rows),blank_documents=sum(not r["text"].strip() for r in rows),run=str(d))

def run_module(d,name,args,logname):
    # Existing module stdout is the same local audit output used in Holdout1.
    # Never commit logs or private candidates to GitHub.
    with (d/logname).open("x",encoding="utf-8") as log:
        p=subprocess.Popen([sys.executable,"-u","-m",name,*map(str,args)],stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,text=True,bufsize=1)
        for line in p.stdout:
            log.write(line);log.flush();print(line,end="",flush=True)
        code=p.wait()
    need(code==0,"H2_STAGE_FAILED_"+name.rsplit(".",1)[-1].upper())

def check_manifest(d):
    m=json.loads((d/"manifest.json").read_text())
    need(m["code_commit"]==command("git","rev-parse","HEAD"),"H2_CODE_DRIFT")
    need(m["public_sha256"]==digest(d/FILES[0]),"H2_PUBLIC_DRIFT")
    need(not command("git","status","--porcelain","--untracked-files=no"),"H2_TRACKED_CODE_DIRTY")
    return m

def ingest(a,d):
    check_manifest(d)
    from .v7_acl_runtime import target_guard
    from . import v7_rebuild_store as S
    env=target_guard()
    need((S.PORT,S.DB)==(5547,"aegisrag_v7_holdout2"),"H2_DB_TARGET")
    # Validate and migrate only the dedicated DB, then verify emptiness before
    # any expensive inference. Existing 5546 data is never touched.
    run_module(d,"starter.v7_rebuild_store",["--migrate"],"01_migrate.log")
    with S.connect(env) as con,con.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY");S.empty(cur)
    from .v7_relation_assets import RELATION_SOURCE, relation_payload
    common=["--documents",d/FILES[0],"--threads",a.threads,"--batch",a.batch]
    run_module(d,"starter.v7_raw_ingestion",[*common,"--source",RELATION_SOURCE,"--data",relation_payload(),"--out",d/"candidate.json",
        "--predictions",d/"detection_predictions.jsonl"],"02_ingestion.log")
    run_module(d,"starter.v7_rebuild_store",[*common,"--candidate",d/"candidate.json","--apply"],"03_store.log")
    run_module(d,"starter.v7_rebuild_store",[*common,"--candidate",d/"candidate.json","--check"],"04_readback.log")
    jsonout(d/"ingestion_complete.json",dict(candidate_sha256=digest(d/"candidate.json"),
        prediction_sha256=digest(d/"detection_predictions.jsonl")))
    emit("H2_INGESTION_COMPLETE",run=str(d))

def project_queries(d):
    # The distributed query file also contains gold. Copy only qid and query
    # before retrieval. No label, relevant/confusable/neutral ID is passed to
    # the model or used for ranking.
    rows=[]
    for r in read_jsonl(d/"gold"/FILES[2]):
        v=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        need(v and len(set(v))==1,"H2_QUERY_FORMAT")
        rows.append(dict(qid=r["qid"],query=v[0]))
    need(len(rows)==EXPECTED_QUERIES and len({r["qid"] for r in rows})==len(rows),"H2_QUERY_COUNT")
    jsonlout(d/"queries_only.jsonl",rows)

def retrieve(a,d):
    check_manifest(d)
    seal=json.loads((d/"ingestion_complete.json").read_text())
    need(seal["candidate_sha256"]==digest(d/"candidate.json") and seal["prediction_sha256"]==digest(d/"detection_predictions.jsonl"),"H2_INGESTION_DRIFT")
    if not (d/"queries_only.jsonl").exists():project_queries(d)
    from . import v7_final_live_smoke as live
    from types import SimpleNamespace
    rt=live.load_runtime(SimpleNamespace(threads=a.threads,batch=a.batch,model_dir=None,
        rebuild_db=True,documents=d/FILES[0],snapshot=None,embedding_cache=d/"unused_cache"))
    rt["name_k_override"]=4;rt["relevance_gate"]=True
    q=read_jsonl(d/"queries_only.jsonl")
    need(len(q)==EXPECTED_QUERIES,"H2_QUERY_COUNT")
    with (d/"retrieval_run.jsonl").open("x",encoding="utf-8") as f:
        for i,r in enumerate(q,1):
            t=time.perf_counter()
            try:
                payload,_,diag=live.query_packet(r["query"],rt)
                ranked=diag.get("ranked_ids",[])
                selected=diag.get("selected_ids",[])
                options=diag.get("semantic_options",{})
                need(set(ranked+selected)<=rt["allowed"] and all(set(v)<=rt["allowed"] for v in options.values()),"H2_RETRIEVAL_SCOPE")
                row=dict(qid=r["qid"],ranked_doc_ids=ranked,selected_doc_ids=selected,
                    evidence_doc_ids=[x["document_id"] for x in payload["documents"]],
                    identity_state=payload["identity_state"],route=diag.get("route"),
                    ce_pairs=diag.get("ce_pairs",0),query_gate_reason=diag.get("query_gate_reason"),query_gate_detail=diag.get("query_gate_detail"),
                    phase_seconds=diag.get("phase_seconds",{}),local_prior_applied=diag.get("local_prior_applied",False),semantic_options=options,evidence_v7_pruned=diag.get("evidence_v7_pruned",0),seconds=time.perf_counter()-t,error=None)
            except Exception as e:
                row=dict(qid=r["qid"],ranked_doc_ids=[],selected_doc_ids=[],evidence_doc_ids=[],
                    identity_state="ERROR",route=None,ce_pairs=0,seconds=time.perf_counter()-t,error=type(e).__name__)
            f.write(json.dumps(row,ensure_ascii=False)+"\n");f.flush()
            emit("H2_RETRIEVAL_PROGRESS",done=i,total=len(q),qid=r["qid"],selected=len(row["selected_doc_ids"]),error=row["error"])
    jsonout(d/"inference_frozen.json",dict(predictions_sha256=digest(d/"detection_predictions.jsonl"),
        retrieval_sha256=digest(d/"retrieval_run.jsonl"),queries_sha256=digest(d/"queries_only.jsonl"),
        code_commit=command("git","rev-parse","HEAD"),rank_policy="v7_cap_aware_evidence+scoped_query_recovery" if os.getenv("AEGIS_V7_QUERY_RECOVERY_V8")=="1" else "v7_cap_aware_evidence+relevance_gate" if os.getenv("AEGIS_V7_EVIDENCE_V7")=="1" else "v6_semantic_discovery_preserved_evidence+relevance_gate" if os.getenv("AEGIS_V7_SEMANTIC_V6")=="1" else "v5_blended_local_prior_semantic_tail+relevance_gate" if os.getenv("AEGIS_V7_RETRIEVAL_V5")=="1" else "adaptive_local_prior_CE4to8+relevance_gate" if os.getenv("AEGIS_V7_LOCAL_PRIOR_V4")=="1" else "CE4+relevance_gate",external_llm=False))
    emit("H2_INFERENCE_FROZEN",queries=len(q))

def span_set(row):
    fields=[k for k in ("entities","spans","labels","pii_spans","annotations") if isinstance(row.get(k),list)]
    need(len(fields)>=1,"H2_GOLD_SPAN_SCHEMA")
    es=row[fields[0]]
    out=set()
    for e in es:
        lab=e.get("label",e.get("type",e.get("entity_type")))
        a=e.get("start",e.get("start_offset"));b=e.get("end",e.get("end_offset"))
        need(isinstance(lab,str) and type(a) is int and type(b) is int and 0<=a<b,"H2_SPAN_SCHEMA")
        out.add((lab.lower(),a,b))
    return out

def metrics(tp,fp,fn):
    p=tp/(tp+fp) if tp+fp else 0.0;r=tp/(tp+fn) if tp+fn else 0.0
    return dict(tp=tp,fp=fp,fn=fn,precision=p,recall=r,f1=2*p*r/(p+r) if p+r else 0.0)

def detection_score(gold,pred,public):
    g={str(r["id"]):span_set(r) for r in gold}
    p={str(r["id"]):span_set(r) for r in pred}
    texts={str(r["id"]):r["text"] for r in public}
    need(len(gold)==len(pred)==len(g)==len(p)==len(texts)==EXPECTED_DOCS and set(g)==set(p)==set(texts),"H2_DETECTION_ID_SCOPE")
    counts=defaultdict(Counter)
    for did in g:
        need(all(b<=len(texts[did]) for _,_,b in g[did]|p[did]),"H2_SPAN_BOUNDS")
        for kind,spans in (("tp",g[did]&p[did]),("fp",p[did]-g[did]),("fn",g[did]-p[did])):
            for lab,_,_ in spans:counts[lab][kind]+=1;counts["ALL"][kind]+=1
    return {k:metrics(c["tp"],c["fp"],c["fn"]) for k,c in sorted(counts.items())}

def score(a,d):
    m=check_manifest(d)
    seal=json.loads((d/"inference_frozen.json").read_text())
    need(seal["predictions_sha256"]==digest(d/"detection_predictions.jsonl") and seal["retrieval_sha256"]==digest(d/"retrieval_run.jsonl") and seal["queries_sha256"]==digest(d/"queries_only.jsonl"),"H2_INFERENCE_DRIFT")
    pred=read_jsonl(d/"detection_predictions.jsonl");run=read_jsonl(d/"retrieval_run.jsonl")
    gold=read_jsonl(d/"gold"/FILES[2]);qids={r["qid"] for r in gold}
    need(len(gold)==len(qids)==len(run)==EXPECTED_QUERIES and {r["qid"] for r in run}==qids,"H2_SCORE_QUERY_SCOPE")
    # Official repository's starter-kit retrieval scorer. Also report the
    # actual serving selection rather than just the pre-selection ranking.
    from eval.eval_holdout_retrieval import score as official
    def aggregate(rows):
        result=official(gold,rows)
        return {k:{n:(len(v) if n=="n" else sum(v)/len(v) if v else None) for n,v in x.items()} for k,x in result.items()}
    candidate=json.loads((d/"candidate.json").read_text())
    ds=detection_score(read_jsonl(d/"gold"/FILES[1]),pred,read_jsonl(d/FILES[0]))
    improved=bool(m.get("holdout2_informed_improvement"))
    result=dict(manifest=m,document_states=candidate["states"],storage_counts=candidate["counts"],
        detection_exact_span=ds,detection_method="local exact label/start/end micro; official run_compare not present in branch",
        detector_status=dict(Counter(r["detector_status"] for r in pred)),
        gate_reasons=dict(Counter(r.get("gate_status","UNKNOWN")+":"+r.get("gate_reason","unknown") for r in pred)),
        review_event_types=dict(Counter(str(e.get("label"))+":"+str(e.get("source")) for r in pred for e in r.get("review_events",[]))),
        execution_fix="F2 512-token pair windows; original failed run retained",
        holdout2_informed_improvement=improved,
        gate_by_type=json.loads((d/"gate_summary.json").read_text())["by_type"],
        official_ranked_retrieval=aggregate(run),
        selected_retrieval=aggregate([dict(qid=r["qid"],ranked_doc_ids=r["selected_doc_ids"]) for r in run]),
        evidence_retrieval=aggregate([dict(qid=r["qid"],ranked_doc_ids=r["evidence_doc_ids"]) for r in run]),
        query_errors=sum(bool(r["error"]) for r in run),query_routes=dict(Counter(str(r["route"]) for r in run)),
        mean_query_seconds=sum(r["seconds"] for r in run)/len(run),
        query_count=len(run),first_run=False,first_complete_after_execution_fix=not improved,model_or_threshold_changes=False,review_auto_approved=False,
        hcx_answer_tested=False,live_acl_tested=False)
    jsonout(d/"baseline_summary.json",result)
    emit("H2_BASELINE_COMPLETE",summary=str(d/"baseline_summary.json"),
        states=result["document_states"],detection=ds.get("ALL"),ranked=result["official_ranked_retrieval"]["ALL"],
        selected=result["selected_retrieval"]["ALL"],errors=result["query_errors"])

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--zip",type=Path)
    p.add_argument("--run",default="baseline_v1")
    p.add_argument("--stage",choices=("all","prepare","ingest","retrieve","score"),default="all")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=4)
    a=p.parse_args()
    from . import config
    need(config.V7_HOLDOUT2 and config.V7_REBUILD_E2E and (config.DB_PORT,config.DB_NAME)==(5547,"aegisrag_v7_holdout2"),"H2_FLAGS")
    need(a.run.isascii() and a.run.replace("_","").replace("-","").isalnum() and 1<=a.threads<=8 and 1<=a.batch<=16,"H2_ARGS")
    os.umask(0o077);d=ROOT/a.run
    stages=[("prepare",prepare),("ingest",ingest),("retrieve",retrieve),("score",score)]
    for name,fn in stages:
        if a.stage not in ("all",name):continue
        emit("H2_STAGE_START",stage=name)
        try:fn(a,d)
        except Exception as e:
            emit("H2_STAGE_FAILED",stage=name,error_type=type(e).__name__)
            raise
if __name__=="__main__":main()
