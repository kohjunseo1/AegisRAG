"""Read-only identity regression on the current 5546 registry.

Fixture construction is test-only and uses synthetic stored detections, never
Gold. Actual NER and Privacy Gate determine which new inputs can enter the
append rehearsal. No documents, vectors, F2 scores or audit records are written.
"""
import argparse
import os
from pathlib import Path
import tempfile
import time
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard
from .v7_rebuild_review_ui import state
from .v7_rebuild_writer_rehearsal import fingerprint
from .v7_rebuild_append_preflight import identity
from .v7_rebuild_append_lab import rehearse
from .v7_er_append_guard_v3 import fixtures
from .v7_gb_store import DEFAULT_ARTIFACT,load
from .v7_raw_ingestion import load_detector,detect_source
from .v7_review_registry import prior_tuple
from .s2_pseudonymizer import make_hmac_token
from .v7_ranking import require,emit


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--email-boundary",action="store_true",help="Use candidate boundary expansion on synthetic identity fixtures only")
    p.add_argument("--f2-parity",action="store_true",help="Compare frozen legacy and inference-only F2 on identical new inputs")
    p.add_argument("--inspect-f2",action="store_true",help="Print local inference function source only, no data or database access")
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4)
    p.add_argument("--batch",type=int,default=8)
    a=p.parse_args();require(1<=a.threads<=8 and 1<=a.batch<=16,"IDENTITY_CHECK_ARGS")
    a.f2_mode="parity" if a.f2_parity else "inference"
    a.allow_download=False;os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",
        PII_SPANS_FILTER="0",PII_NUM_THREADS=str(a.threads))
    if a.inspect_f2:
        import inspect
        with tempfile.TemporaryDirectory(prefix="v7-f2-inspect-") as td:
            J.install_imports(a.source,Path(td))
            import benchmark_a187_scope as S
            print("V7_F2_SCORE_SOURCE_BEGIN",flush=True)
            print(inspect.getsource(S.B.score),flush=True)
            print("V7_F2_SCORE_SOURCE_END",flush=True)
            import train_epr16f as T
            print("V7_F2_PREPARE_SOURCE_BEGIN",flush=True)
            seen=set();queue=[T.prepare]
            while queue:
                fn=queue.pop(0)
                if fn.__name__ in seen:continue
                seen.add(fn.__name__)
                print(inspect.getsource(fn),flush=True)
                for name in fn.__code__.co_names:
                    obj=fn.__globals__.get(name)
                    if inspect.isfunction(obj) and obj.__module__==T.__name__ and obj.__name__ not in seen:queue.append(obj)
            print("V7_F2_PREPARE_SOURCE_END",flush=True)
        return
    t0=time.perf_counter()
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        base,prior,meta,rows,ready,payload,fd,docs=state(cur,a,key)
        before=fingerprint(cur)
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    extra,expected=fixtures(rows,token)
    require(not {d for d,_,_ in extra}&{d for d,_,_,_ in docs},"IDENTITY_CHECK_ID_COLLISION")
    # Existing fixture offsets are expectations, not model inputs.
    raw={d:dict(text=t,doc_type="합성 인물 증분 검증") for d,t,_ in extra}
    t1=time.perf_counter()
    detector=load_detector(a)
    if a.email_boundary:
        from .v7_email_boundary import repair, self_test
        self_test()
        underlying=detector
        class Candidate:
            def detect(self,text):
                typed,meta=underlying.detect(text)
                return repair(text,typed,meta)
        detector=Candidate()
    actual,_,excluded,states=detect_source(raw,detector,key)
    del detector
    def span_set(es):return {(e["label"],e["start"],e["end"]) for e in es}
    actual_map={d:(t,es) for d,t,es in actual}
    accepted=[];mismatches=0
    for d,t,es in extra:
        detected=actual_map.get(d)
        exact=detected is not None and span_set(detected[1])==span_set(es)
        if exact:accepted.append((d,t,detected[1]))
        else:
            mismatches+=1
            predicted=span_set(detected[1]) if detected is not None else set()
            emit("V7_REBUILD_IDENTITY_NER_DIFF",doc_id=d,
                 missing=sorted(span_set(es)-predicted),extra=sorted(predicted-span_set(es)),raw_values_logged=False)
        emit("V7_REBUILD_IDENTITY_NER_CASE",doc_id=d,kind=expected[d]["kind"],
             exact_typed_spans=exact,gate_ready=detected is not None,
             expected_spans=len(es),detected_spans=len(detected[1]) if detected else None)
    emit("V7_REBUILD_IDENTITY_NER_COMPLETE",status_counts=states,
         exact_cases=len(accepted),mismatches=mismatches,seconds=round(time.perf_counter()-t1,3))
    outcomes=[]
    if accepted:
        t2=time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="v7-identity-preflight-") as td:
            J.install_imports(a.source,Path(td))
            import benchmark_a187_scope as S
            import benchmark_a187_finish as Z
            fit=load(a,key,S)
            require(payload["meta"]==identity(a,S,base,payload["meta"]["state_fingerprint"]),"APPEND_F2_META_DRIFT")
            snap,records=rehearse(a,key,S,Z,fit,prior,rows,ready,payload["records"],accepted,forward_only=True)
        after=prior_tuple(snap,sorted(rows+accepted),key)
        old=prior_tuple(prior,rows,key)
        old_mentions=set(old[3]);loc={m:i for i,g in enumerate(after[0]) for m in g}
        pending_refs={p["mention_ref"] for p in snap["pending"]}
        pending={(m["document_id"],m["start"],m["end"]) for m in snap["mentions"] if m["mention_ref"] in pending_refs}
        eligible={d for d,_,_ in accepted}
        for d in sorted(eligible):
            e=expected[d];m=e["mention"];anchor=e["source_mention"]
            g=after[0][loc[m]];old_members=g&old_mentions
            repeat={"H9003":"H9005","H9005":"H9003","H9004":"H9006","H9006":"H9004"}.get(d)
            if anchor is not None:
                outcome="MATCHED_EXPECTED" if anchor in g else "UNRESOLVED" if m in pending else "NOT_MATCHED"
            elif old_members:outcome="UNEXPECTED_OLD_MERGE"
            elif repeat in eligible:
                outcome="MATCHED_NEW_REPEAT" if expected[repeat]["mention"] in g else "UNRESOLVED" if m in pending else "NEW_REPEAT_NOT_MATCHED"
            else:outcome="UNRESOLVED" if m in pending else "NEW_SEPARATE"
            outcomes.append(outcome)
            emit("V7_REBUILD_IDENTITY_CASE",doc_id=d,kind=e["kind"],outcome=outcome,
                 old_members=len(old_members),pending=m in pending)
        emit("V7_REBUILD_IDENTITY_RELATION_COMPLETE",new_relation_rows=len(records),
             old_f2_inference=0,gb_training=False,seconds=round(time.perf_counter()-t2,3))
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur);require(fingerprint(cur)==before,"IDENTITY_CHECK_DB_DRIFT")
        require(state(cur,a,key)==(base,prior,meta,rows,ready,payload,fd,docs),"IDENTITY_CHECK_STATE_DRIFT")
    from collections import Counter
    emit("V7_REBUILD_IDENTITY_CHECK_COMPLETE",ready_documents=len(ready),fixtures=len(extra),
         ner_exact_cases=len(accepted),ner_mismatches=mismatches,outcomes=dict(Counter(outcomes)),
         db_unchanged=True,db_writes=False,target_gold_read=False,
         seconds=round(time.perf_counter()-t0,3))


if __name__=="__main__":main()
