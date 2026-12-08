"""Search-only comparison of optional query improvements on the same 5548 DB.
Do not overwrite previous scores or re-run ingestion. No external LLM."""
import argparse,json,os
from types import SimpleNamespace
from . import config,v7_holdout2_baseline as H
from .v7_ranking import require
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",default="improved_search_v2")
    p.add_argument("--region-only",action="store_true")
    p.add_argument("--local-prior-v4",action="store_true",help="Condition-local RRF and adaptive CE up to 8 for crowded single-name queries")
    p.add_argument("--final-v5",action="store_true",help="Preserve semantic recall signal, blend crowded-name reranking, expand semantic tail")
    p.add_argument("--semantic-v6",action="store_true",help="Preserve original semantic evidence; compare dense and hybrid discovery without extra inference")
    p.add_argument("--evidence-v7",action="store_true",help="Cap-aware actual evidence reranking and conservative name selection")
    p.add_argument("--query-recovery-v8",action="store_true",help="Only role-marked exact name and metropolitan district query recovery")
    a=p.parse_args()
    require(not a.query_recovery_v8 or a.evidence_v7,"H2_V8_REQUIRES_V7")
    require(not a.evidence_v7 or a.semantic_v6,"H2_V7_REQUIRES_V6")
    require(not a.semantic_v6 or a.final_v5,"H2_V6_REQUIRES_V5")
    require(not a.final_v5 or a.local_prior_v4,"H2_V5_REQUIRES_LOCAL_PRIOR")
    require(a.run.isascii() and a.run.replace("_","").replace("-","").isalnum(),"H2_SEARCH_RUN_NAME")
    require(config.V7_HOLDOUT2_FINAL,"H2_SEARCH_FINAL_ONLY")
    os.umask(0o077)
    src=H.ROOT/"improved_v1";dst=H.ROOT/a.run
    require(not dst.exists(),"H2_SEARCH_RESULT_EXISTS")
    seal=json.loads((src/"ingestion_complete.json").read_text())
    require(seal["candidate_sha256"]==H.digest(src/"candidate.json") and seal["prediction_sha256"]==H.digest(src/"detection_predictions.jsonl"),"H2_SEARCH_SOURCE_DRIFT")
    dst.mkdir(mode=0o700);(dst/"gold").mkdir(mode=0o700)
    for name in (H.FILES[0],"candidate.json","detection_predictions.jsonl","gate_summary.json","ingestion_complete.json"):
        H.put(dst/name,(src/name).read_bytes())
    for name in H.FILES[1:]:H.put(dst/"gold"/name,(src/"gold"/name).read_bytes())
    m=json.loads((src/"manifest.json").read_text())
    m.update(code_commit=H.command("git","rev-parse","HEAD"),prior_commit=m["code_commit"],
        retrieval_experiment="observed region key" if a.region_only else "observed region key + ambiguous name local passage",
        region_query_v2=True,name_context_v2=not a.region_only,local_prior_v4=a.local_prior_v4,retrieval_v5=a.final_v5,semantic_v6=a.semantic_v6,evidence_v7=a.evidence_v7,query_recovery_v8=a.query_recovery_v8)
    H.jsonout(dst/"manifest.json",m)
    os.environ.update(AEGIS_V7_REGION_QUERY_V2="1",AEGIS_V7_NAME_CONTEXT_V2="0" if a.region_only else "1",
        AEGIS_V7_LOCAL_PRIOR_V4="1" if a.local_prior_v4 else "0",AEGIS_V7_RETRIEVAL_V5="1" if a.final_v5 else "0",AEGIS_V7_SEMANTIC_V6="1" if a.semantic_v6 else "0",AEGIS_V7_EVIDENCE_V7="1" if a.evidence_v7 else "0",AEGIS_V7_QUERY_RECOVERY_V8="1" if a.query_recovery_v8 else "0")
    a=SimpleNamespace(threads=4,batch=4)
    H.retrieve(a,dst);H.score(a,dst)
if __name__=="__main__":main()
