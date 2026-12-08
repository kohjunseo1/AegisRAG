"""Fresh raw-to-initial-index preparation for isolated V7 development.
No previous target spans, target relation scores, registry, gold, DB writes
or external calls. Reuses pinned models and a verified persisted GB fit.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile
from .v7_er_final_policy import need, pair, scoped, snapshot, resolve, atomic_json
from .v7_ingestion_stage import build, scope, TOKEN
from .s2_pseudonymizer import prepare_from_detection, make_hmac_token, READY
from .v7_retrieval_final_v3 import Registry
from . import v7_reer_bridge as J
from .v7_ranking import emit

HOME=Path.home()
AUDIT=HOME/"aegis_private_audit"


def read_source(path):
    raw={}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        row=json.loads(line)
        did=str(row["id"])
        need(did.strip() and did not in raw and len(did)<=128 and isinstance(row["text"],str),"RAW_DOC_SCHEMA")
        raw[did]=dict(text=row["text"],doc_type=row.get("doc_type"))
    need(raw,"RAW_EMPTY_SOURCE")
    return raw


def load_detector(a):
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    from huggingface_hub import snapshot_download
    manifest=read_manifest(Path.cwd()/"models/v7_model_release.json")
    need(manifest["revision"]==J.REV,"RAW_MODEL_REV")
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(
        m["repo_id"],revision=m["revision"],allow_patterns=sorted(m["sha256"]),
        local_files_only=True,token=False))
    return ContextValidatedOnepass(folder)


def detect_source(raw,detector,key,*,prediction_rows=None):
    from .s2_project_projection import project
    from .v7_answer_replay import SECRET
    prepared={};excluded=[];rows=[];states=Counter();reasons=Counter();by_type=Counter();events=Counter()
    for i,(did,row) in enumerate(sorted(raw.items()),1):
        text=row["text"]
        prediction=dict(id=did,entities=[],detector_status="NOT_RUN")
        if prediction_rows is not None:prediction_rows.append(prediction)
        if SECRET.search(text):
            prediction.update(gate_status="BLOCKED",gate_reason="secret_guard")
            reasons["BLOCKED:secret_guard"]+=1;by_type[(str(row.get("doc_type")),"BLOCKED")]+=1
            excluded.append(dict(doc_id=did,status="BLOCKED",reason="secret_guard"))
            states["BLOCKED"]+=1
            continue
        try:typed,meta=detector.detect(text)
        except Exception:
            prediction.update(detector_status="DETECTOR_FAILED",gate_status="BLOCKED",gate_reason="detector_failed")
            reasons["BLOCKED:detector_failed"]+=1;by_type[(str(row.get("doc_type")),"BLOCKED")]+=1
            excluded.append(dict(doc_id=did,status="BLOCKED",reason="detector_failed"))
            states["BLOCKED"]+=1
            continue
        if prediction_rows is not None:
            prediction.update(entities=[{k:e[k] for k in ("label","start","end")} for e in typed],detector_status="DETECTED")
        result=prepare_from_detection(text,typed,meta,hmac_key=key)
        gate="READY" if result.decision==READY else result.decision
        prediction.update(gate_status=gate,gate_reason=result.reason,
            review_events=[dict(label=e.get("label"),source=e.get("source"),start=e.get("start"),end=e.get("end")) for e in meta.get("review_events",[])],
            unmapped_count=meta.get("unmapped_non_o_uncovered_tokens",0))
        reasons[gate+":"+result.reason]+=1
        by_type[(str(row.get("doc_type")),gate)]+=1
        for e in prediction["review_events"]:events[(str(e["label"]),str(e["source"]))]+=1
        if result.decision!=READY:
            need(result.decision in ("REVIEW_REQUIRED","BLOCKED"),"RAW_GATE_STATE")
            excluded.append(dict(doc_id=did,status=result.decision,reason=result.reason))
            states[result.decision]+=1
        else:
            view=project(text,result.output,meta,key=key).search
            def spans(p):
                return sorted([{k:e[k] for k in ("label","start","end")} for e in p.safe_token_manifest],
                              key=lambda e:(e["start"],e["end"]))
            es=spans(view)
            need(es==spans(result.output),"RAW_PROJECT_TYPED_DRIFT")
            prepared[did]=view;rows.append((did,text,es));states["READY"]+=1
        if i%20==0 or i==len(raw):
            emit("V7_RAW_DETECTION_PROGRESS",done=i,total=len(raw),status_counts=dict(states))
    need(set(prepared)|{x["doc_id"] for x in excluded}==set(raw),"RAW_GATE_COVERAGE")
    emit("V7_RAW_GATE_DIAGNOSTICS",states=dict(states),reasons=dict(reasons),by_type=[dict(doc_type=k[0],status=k[1],count=v) for k,v in sorted(by_type.items())],review_events=[dict(label=k[0],source=k[1],count=v) for k,v in sorted(events.items())])
    return rows,prepared,excluded,dict(states)


def validate_locked_policies(policies):
    # The frozen checkpoint stores unique_alias as key/value pairs, not a
    # JSON object. Match the already validated append/bridge inference path.
    locked=dict(policies["unique_alias"])
    need(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"RAW_RE_POLICY")
    return policies


def load_relation_policies(a):
    return validate_locked_policies(json.loads((a.checkpoint/"policies.json").read_text()))


def infer_registry(a,rows,key,*,fit=None,on_f2=None):
    import benchmark_a187_finish as Z
    import benchmark_a187_scope as S
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    from .v7_reer_eval import validate,pairs
    B,H,G,I,F,P,D,C,R,E=S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
    need(C.SHA==J.DATA_SHA and J.sha(a.checkpoint/"best.safetensors")==C.CK,"RAW_RE_CHECKPOINT")
    policies=load_relation_policies(a)
    model={"locked_policies":policies}
    payload=json.loads(J.locate_payload(a.data).read_text())
    need(payload["base_revision"]==J.REV and payload["source_revision"]==E.REV,"RAW_TRAIN_PAYLOAD")
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
    rev={did:hashlib.sha256(text.encode()).hexdigest() for did,text,_ in rows}
    with threadpool_limits(limits=a.threads):
        if fit is None:
            from .v7_gb_store import load
            fit=load(a,key,S)
        d,b,docs,mapping=J.build(rows,own,t4,token,refine,nodes_for,suffix,model,B)
        emit("V7_RAW_F2_START",documents=len(docs),relation_rows=len(mapping),target_score_cache=False)
        from . import config
        unavailable=set()
        if docs and config.V7_HOLDOUT2:
            from .v7_f2_inference import inference
            ld=dict(documents=0,windows=0,unscored_pairs=[])
            probs=inference(a,S,payload,docs,long_diagnostics=ld)
            # Do not treat a missing pair score as evidence for ownership.
            # Withhold ownership of the affected attribute conservatively.
            unavailable={mapping[i][0] for i,_ in ld["unscored_pairs"]}
            emit("V7_RAW_F2_UNAVAILABLE_ATTRIBUTES",count=len(unavailable))
        else:probs=B.score(a,payload,docs) if docs else []
        need(len(probs)==len(mapping) and all(len(probs[i])==len(ms) and
             all(0<=x<=1 for x in probs[i]) for i,(_,ms,_) in mapping.items()),"RAW_F2_OUTPUT")
        emit("V7_RAW_F2_COMPLETE",relation_rows=len(mapping))
        if on_f2 is not None:
            on_f2(docs,mapping,probs)
        if not d["nodes"]:return snapshot(key,rev,[],([],{},{}),([],{},{}))
        ranked=B.fill(d,mapping,probs)
        n,ps,fs=C.design(d,b,suffix,"confidence")
        sc=C.scores_for(fit,(n,ps,fs)) if ps else {}
        _,_,flags=D.repair(d,ranked,suffix)
        flags["union"].update(set(d["attrs"])-set(ranked))
        ev=F.Fusion(d,suffix,flags["union"],n,sc=sc,t=.3)
        screen=P.local_links(d,b,ev)["screened"];best=R.proposals(d,"best_f1")
        strong,blocked,holder,_=S.occurrence_rules(d,own,token,refine)
        links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
        if unavailable:links={v:ms for v,ms in links.items() if v not in unavailable}
        h=E.cluster(n,sc,.5,True);f=H.features(d);obs=Z.filtered_evidence(d,links,ev)
        groups,_=Z.graph(n,sc,h,f,obs,.35,"rank",suffix)
    gs=[set(g) for g in groups.values()]
    ls={v:tuple(sorted(ms)) for v,ms in links.items()}
    validate(gs,ls,set(d["nodes"]),d["attrs"])
    names={(did,e["start"],e["end"]):token(None,"person",text[e["start"]:e["end"]])[1]
           for did,text,es in rows for e in es if e["label"]=="person"}
    scores={pair(*p):float(v) for p,v in sc.items()}
    core,final=resolve(gs,names,d["attrs"],ls,scores,pairs(d["local"].values()),rows)
    if unavailable:final=(final[0],{v:ms for v,ms in final[1].items() if v not in unavailable},final[2])
    validate(final[0],final[1],set(names),d["attrs"])
    snap=snapshot(key,rev,gs,core,final)
    Registry(snap,rows,key,rev)
    emit("V7_RAW_REGISTRY_READY",groups=len(snap["groups"]),mentions=len(snap["mentions"]),
         owned_occurrences=len(snap["ownership"]),pending=len(snap["pending"]))
    return snap


def storage_plan(raw,prepared,excluded,rows,registry,key):
    ready={r["document_id"]:r["source_hash"] for r in registry["source_index"]}
    Registry(registry,rows,key,ready)
    refs={m["mention_ref"]:"<PERSON_"+scope(key,"mention",[m["document_id"],m["source_hash"],m["start"],m["end"]])+">"
          for m in registry["mentions"]}
    group_for={};groups=[]
    for g in registry["groups"]:
        ts=sorted(refs[m] for m in g["mention_refs"]);gid=scope(key,"candidate_group",ts)
        groups.append(dict(candidate_group_id=gid,mention_tokens=ts,status="PROVISIONAL"))
        for t in ts:
            need(t not in group_for,"RAW_GROUP_COLLISION");group_for[t]=gid
    owner={e["occurrence_ref"]:e for e in registry["ownership"]}
    documents=[];evidence=[]
    for did,text,es in rows:
        p=prepared[did];records=[]
        for e in p.safe_token_manifest:
            a,b,l,t=e["start"],e["end"],e["label"],e["token"]
            need(make_hmac_token(key,l,text[a:b])[0]==t,"RAW_MANIFEST_DRIFT")
            rec=dict(start=a,end=b,label=l,value_token=t,view_token=t)
            if l=="person":
                v=refs[scoped(key,"mention",[did,ready[did],a,b])]
                rec.update(view_token=v,candidate_group_id=group_for[v])
            else:
                ref=scoped(key,"attribute_occurrence",[did,ready[did],l,a,b])
                if ref in owner:
                    evidence.append(dict(doc_id=did,label=l,start=a,end=b,value_token=t,
                        owner_mention_candidates=sorted(refs[m] for m in owner[ref]["mention_refs"]),
                        status="PROVISIONAL",restore_authorized=False))
            records.append(rec)
        index=p.sanitized_text;found=list(TOKEN.finditer(index))
        need([m.group() for m in found]==[r["value_token"] for r in records],"RAW_TOKEN_ORDER")
        pieces=[];end=0
        for m,r in zip(found,records):
            pieces.extend([index[end:m.start()],r["view_token"]]);end=m.end()
        pieces.append(index[end:])
        documents.append(dict(doc_id=did,index_text=index,mention_text="".join(pieces),
                              records=records,external_transfer_approved=False))
    plan=dict(schema="aegisrag_local_ingestion_v1",scope="A187_DEVELOPMENT_ONLY",
              external_transfer_approved=False,cross_doc_auto_transfer_enabled=False,
              documents=documents,candidate_groups=groups,excluded_documents=excluded,
              ownership_evidence=evidence)
    docs,chunks,mapping,mentions,counts=build(plan,raw,key,make_hmac_token)
    need(len(docs)==len(raw) and set(ready)=={d for d,x in docs.items() if x[2]=="READY"},"RAW_STORAGE_SCOPE")
    need(all(c[1] in ready for c in chunks) and all(m["doc_id"] in ready for m in mentions),"RAW_NONREADY_STORAGE")
    need(counts["ownership_evidence"]==len(owner),"RAW_OWNERSHIP_COVERAGE")
    return plan,counts


def self_test():
    # Exercise both actual serialized pair-list and mapping representations.
    for policy in ([["best_f1",[.3,0]],["p95",[.95,0]]],
                   {"best_f1":[.3,0],"p95":[.95,0]}):
        validate_locked_policies({"unique_alias":policy})
    from .s2_pseudonymizer import pseudonymize_local
    text="가상민 연락처 010-1234-5678";phone=text.index("010")
    es=[dict(label="person",start=0,end=3),dict(label="phone_number",start=phone,end=len(text))]
    key=b"T"*32
    raw={"A":dict(text=text,doc_type="test"),"B":dict(text="검토 대기",doc_type="test")}
    p=pseudonymize_local(text,dict(decision=READY,entities=es,entities_for_pseudonymization=es,
                           mask_intervals=es,redaction_intervals=[]),hmac_key=key)
    rows=[("A",text,es)];g=[{("A",0,3)}];links={("A","phone_number",phone,len(text)):(("A",0,3),)}
    rev={"A":hashlib.sha256(text.encode()).hexdigest()}
    s=snapshot(key,rev,g,(g,links,{}),(g,links,{}))
    _,counts=storage_plan(raw,{"A":p},[dict(doc_id="B",status="REVIEW_REQUIRED",reason="test")],rows,s,key)
    need(counts["ready"]==1 and counts["review"]==1 and counts["ownership_evidence"]==1,"RAW_SELF_TEST")
    emit("V7_RAW_INGESTION_SELF_TEST_PASS")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--documents",type=Path,default=HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=HOME/"Downloads/a187_finish")
    p.add_argument("--data",type=Path)
    from .v7_gb_store import DEFAULT_ARTIFACT
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--checkpoint",type=Path,default=AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--model-dir",type=Path);p.add_argument("--out",type=Path)
    p.add_argument("--predictions",type=Path,help="Holdout2-only local typed offsets; never used by ingestion")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();self_test()
    if a.self_test:return
    need(a.out is not None and a.out.resolve().is_relative_to(AUDIT.resolve()) and not a.out.exists(),"RAW_OUTPUT_PATH")
    need(1<=a.threads<=8 and 1<=a.batch<=16,"RAW_ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    from .v7_acl_runtime import target_guard
    from . import config
    target_guard();key=bytes.fromhex(config.HMAC_KEY)
    if a.predictions is not None:
        need(config.V7_HOLDOUT2 and a.predictions.resolve().is_relative_to(AUDIT.resolve()) and not a.predictions.exists(),"RAW_PREDICTION_PATH")
    before=J.sha(a.documents);raw=read_source(a.documents)
    emit("V7_RAW_INGESTION_START",documents=len(raw),target_gold_read=False,target_snapshot_read=False,db_writes=False)
    # Fail on incompatible relation assets before the expensive NER pass.
    load_relation_policies(a)
    payload_path=J.locate_payload(a.data)
    need((a.checkpoint/"best.safetensors").is_file() and payload_path.is_file(),"RAW_RE_ASSETS")
    with tempfile.TemporaryDirectory(prefix="v7-raw-inference-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        from .v7_gb_store import load
        fit=load(a,key,S)
        emit("V7_RAW_RELATION_PREFLIGHT_OK")
        detector=load_detector(a)
        if config.V7_HOLDOUT2:
            # Same existing detector adapter as the final incremental service.
            from .v7_email_boundary import EmailBoundaryDetector
            detector=EmailBoundaryDetector(detector)
        predictions=[] if a.predictions is not None else None
        rows,prepared,excluded,states=detect_source(raw,detector,key,prediction_rows=predictions)
        if predictions is not None:
            from .v7_gb_store import write_new
            need(len(predictions)==len(raw),"RAW_PREDICTION_COVERAGE")
            write_new(a.predictions,("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in predictions)).encode())
            gate_path=a.predictions.with_name("gate_summary.json")
            type_states=Counter((str(raw[r["id"]].get("doc_type")),r["gate_status"]) for r in predictions)
            atomic_json(gate_path,dict(documents=len(predictions),states=states,
                reasons=dict(Counter(r["gate_status"]+":"+r["gate_reason"] for r in predictions)),
                by_type=[dict(doc_type=k[0],status=k[1],count=v) for k,v in sorted(type_states.items())],
                review_event_types=dict(Counter(str(e.get("label"))+":"+str(e.get("source"))
                    for r in predictions for e in r.get("review_events",[])))))
            emit("V7_RAW_TYPED_PREDICTIONS_SAVED",documents=len(predictions),gate_summary=str(gate_path))
        need(rows,"RAW_NO_READY_DOCUMENTS")
        del detector
        # Persist the scores from the original inference, rather than repeat
        # F2 to initialize incremental ingestion after the first load.
        from .v7_rebuild_append_preflight import capture_batch,identity,seal
        f2_records=[]
        registry=infer_registry(a,rows,key,fit=fit,
            on_f2=lambda docs,mapping,probs:capture_batch(key,f2_records,docs,mapping,probs))
        f2_records.sort(key=lambda r:tuple(r["occurrence"]))
        f2_seed=json.loads(seal(key,dict(meta=identity(a,S,registry,None),records=f2_records)))
    ingestion,counts=storage_plan(raw,prepared,excluded,rows,registry,key)
    need(J.sha(a.documents)==before,"RAW_SOURCE_CHANGED")
    atomic_json(a.out,dict(schema="v7_raw_initial_candidate_v1",source_sha256=before,states=states,
        counts=counts,registry=registry,ingestion=ingestion,f2_seed=f2_seed,
        target_gold_read=False,target_snapshot_read=False,target_score_cache_read=False,
        db_writes=False,external_transfer_approved=False))
    emit("V7_RAW_INGESTION_RESULT",states=states,counts=counts,groups=len(registry["groups"]),
         pending_identities=len(registry["pending"]),db_writes=False,target_gold_read=False,
         target_score_cache_read=False,target_snapshot_read=False,
         review_ids=[x["doc_id"] for x in excluded if x["status"]=="REVIEW_REQUIRED"],
         blocked_ids=[x["doc_id"] for x in excluded if x["status"]=="BLOCKED"],
         artifact=str(a.out))


if __name__=="__main__":main()
