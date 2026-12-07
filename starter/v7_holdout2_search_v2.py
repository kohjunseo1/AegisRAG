"""Search-only comparison of optional query improvements on the same 5548 DB.
Do not overwrite previous scores or re-run ingestion. No external LLM."""
import json,os
from types import SimpleNamespace
from . import config,v7_holdout2_baseline as H
from .v7_ranking import require
def main():
    require(config.V7_HOLDOUT2_FINAL,"H2_SEARCH_FINAL_ONLY")
    os.umask(0o077)
    src=H.ROOT/"improved_v1";dst=H.ROOT/"improved_search_v2"
    require(not dst.exists(),"H2_SEARCH_RESULT_EXISTS")
    seal=json.loads((src/"ingestion_complete.json").read_text())
    require(seal["candidate_sha256"]==H.digest(src/"candidate.json") and seal["prediction_sha256"]==H.digest(src/"detection_predictions.jsonl"),"H2_SEARCH_SOURCE_DRIFT")
    dst.mkdir(mode=0o700);(dst/"gold").mkdir(mode=0o700)
    for name in (H.FILES[0],"candidate.json","detection_predictions.jsonl","gate_summary.json","ingestion_complete.json"):
        H.put(dst/name,(src/name).read_bytes())
    for name in H.FILES[1:]:H.put(dst/"gold"/name,(src/"gold"/name).read_bytes())
    m=json.loads((src/"manifest.json").read_text())
    m.update(code_commit=H.command("git","rev-parse","HEAD"),prior_commit=m["code_commit"],
        retrieval_experiment="observed region key + ambiguous name local passage")
    H.jsonout(dst/"manifest.json",m)
    os.environ.update(AEGIS_V7_REGION_QUERY_V2="1",AEGIS_V7_NAME_CONTEXT_V2="1")
    a=SimpleNamespace(threads=4,batch=4)
    H.retrieve(a,dst);H.score(a,dst)
if __name__=="__main__":main()
