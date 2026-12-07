"""Read-only development query rejection calibration. No production gate change.

Use the 88 existing A187 development queries (not Holdout2) and a small
synthetic out-of-domain challenge set. Gold is read only after scoring.
The original 187-document source scope is selected from the immutable file;
supplemental documents are excluded from retrieval, not removed from the DB.
"""
import argparse
import json
import time
from pathlib import Path
from collections import Counter
from .v7_final_live_smoke import load_runtime,scoped_runtime,query_packet
from .v7_raw_ingestion import read_source
from .v7_ranking import require,emit

NEGATIVES=[
    "화성에 있는 호텔 추천해줘",
    "목성의 위성 유로파에 얼음이 있는 이유는?",
    "토마토 파스타 레시피 알려줘",
    "삼각형 넓이 공식이 뭐야?",
    "피아노 왼손 운지법 알려줘",
    "고양이 털 관리하는 방법은?",
    "조선시대 도자기 제작 기법 알려줘",
    "축구 오프사이드 규칙 설명해줘",
    "감자 심는 적절한 계절은 언제야?",
    "프랑스어로 좋은 아침이라고 말해줘",
    "해양 심층수의 염분은 왜 다른가?",
    "별자리 관측에 좋은 망원경은?",
    "안녕하세요",
    "고마워",
    "asdfqwerty",
    "?!",
    "/ help",
]

def reject(diag,dense,ce,require_bm25_zero):
    s=diag.get("relevance_signals")
    return bool(diag.get("route")=="semantic" and s and not s["condition_present"]
        and (not require_bm25_zero or s["max_bm25"]<=0) and s["max_dense"]<dense
        and s["max_ce"] is not None and s["max_ce"]<ce)


def metrics(rows,gold,discard,key="selected_ids"):
    hit1=hit3=hit5=rr=tp=total=den=0
    for q,g in gold.items():
        ids=[] if q in discard else rows[q].get(key,[])
        hit1+=bool(ids and ids[0] in g);hit3+=bool(set(ids[:3])&g);hit5+=bool(set(ids[:5])&g)
        rr+=next((1/(i+1) for i,d in enumerate(ids) if d in g),0)
        tp+=len(set(ids)&g);total+=len(ids);den+=len(g)
    n=len(gold)
    return dict(hit1=hit1/n,hit3=hit3/n,hit5=hit5/n,mrr=rr/n,selected_recall=tp/den if den else None,
                selected_precision=tp/total if total else None,mean_k=total/n)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    root=Path.home()/"AegisRAG/step2_privacy_rag/local_eval"
    p.add_argument("--documents",type=Path,default=root/"holdout_labeled.jsonl")
    p.add_argument("--queries",type=Path,default=root/"holdout_retrieval_queries.jsonl")
    p.add_argument("--gold",type=Path,default=root/"holdout_retrieval_queries_gold.jsonl")
    p.add_argument("--reference",type=Path,help="Previous Final V3 JSON evaluation report (optional)")
    p.add_argument("--ce4-live",action="store_true",help="Actual CE4 forward versus baseline plus measured replay parity")
    p.add_argument("--selection-ab",action="store_true",help="Reuse scores for selection and name rank ablations")
    p.add_argument("--name-ab",action="store_true",help="Compare name-route CE depth and original 185-document scope")
    p.add_argument("--snapshot",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json")
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=4)
    a=p.parse_args();a.rebuild_db=True
    require(1<=a.threads<=8 and 1<=a.batch<=16,"LAB_ARGS")
    t=time.perf_counter();rt=load_runtime(a)
    original=set(read_source(a.documents));require(len(original)==187 and original<=rt["allowed"],"DEV_SCOPE")
    rt=scoped_runtime(rt,original)
    require(not(a.name_ab and a.selection_ab),"CHOOSE_ONE_ABLATION")
    require(not a.ce4_live or not(a.name_ab or a.selection_ab),"CHOOSE_ONE_ABLATION")
    rt["selection_ab"]=a.selection_ab or a.ce4_live
    if a.selection_ab or a.ce4_live:
        from .v7_selection_ab import self_test
        self_test()
    qs=[]
    for line in a.queries.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        r=json.loads(line);v=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        require(v and len(set(v))==1,"QUERY_FORMAT");qs.append((r["qid"],v[0]))
    require(len(qs)==len({q for q,_ in qs})==88,"QUERY_COUNT")
    results={};neg={};variants={};scope185=None;ce4_actual={};ce4_timing=[]
    if a.name_ab:
        from .v7_review_registry import source_index
        old_scope=set(source_index(json.loads(a.snapshot.read_text())))
        require(len(old_scope)==185 and old_scope<=original,"LEGACY_SCOPE")
        scope185=scoped_runtime(rt,old_scope)
        variants={"NAME_CE12":{},"NAME_SCOPE185":{}}
    for i,(q,text) in enumerate(qs,1):
        _,_,diag=query_packet(text,rt);results[q]=diag
        if a.ce4_live:
            if diag["route"]=="name" and "NAME_CE4_REPLAY" in diag.get("selection_ab",{}):
                _,_,actual=query_packet(text,dict(rt,name_k_override=4,selection_ab=False))
                replay=diag["selection_ab"]["NAME_CE4_REPLAY"]
                equal=(actual.get("ranked_ids")==replay["ranked_ids"] and actual.get("selected_ids")==replay["selected_ids"])
                ce4_timing.append(dict(qid=q,baseline_pairs=diag.get("ce_pairs",0),actual_pairs=actual.get("ce_pairs",0),
                    baseline_seconds=diag.get("phase_seconds",{}).get("cross_encoder_subset",0.),
                    actual_seconds=actual.get("phase_seconds",{}).get("cross_encoder_subset",0.),replay_equal=equal))
                ce4_actual[q]=actual
                if not equal:emit("V7_CE4_LIVE_REPLAY_DIFF",qid=q)
            else:ce4_actual[q]=diag
        if a.name_ab:
            for mode,variant in variants.items():
                if diag["route"]=="name":
                    test=dict(rt,name_k_override=12) if mode=="NAME_CE12" else scope185
                    _,_,v=query_packet(text,test);variant[q]=v
                else:variant[q]=diag
        if i%10==0 or i==len(qs):emit("V7_RELEVANCE_DEV_PROGRESS",done=i,total=len(qs))
    for i,text in enumerate(NEGATIVES,1):
        _,_,diag=query_packet(text,rt);neg[str(i)]=diag
        emit("V7_RELEVANCE_NEGATIVE_CASE",case=i,route=diag["route"],signals=diag.get("relevance_signals"),
             baseline_candidates=diag["candidate_count"])
    rt["verify_current"]()
    gold={}
    for line in a.gold.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        r=json.loads(line);require(r["qid"] not in gold,"DUP_GOLD");gold[r["qid"]]=set(r["relevant_doc_ids"])
    require(set(gold)==set(results) and all(g<=original for g in gold.values()),"GOLD_SCOPE")
    baseline=metrics(results,gold,set())
    for mode,variant in variants.items():
        lost=[];gained=[];names=[q for q,d in results.items() if d["route"]=="name"]
        for q in names:
            old=results[q].get("ranked_ids",[]);new=variant[q].get("ranked_ids",[])
            b=bool(old and old[0] in gold[q]);n=bool(new and new[0] in gold[q])
            if b and not n:lost.append(q)
            if n and not b:gained.append(q)
            if old[:1]!=new[:1]:emit("V7_NAME_AB_CHANGE",mode=mode,qid=q,baseline_top3=old[:3],variant_top3=new[:3],gold_ids=sorted(gold[q]),baseline_state=results[q].get("registry_state"),variant_state=variant[q].get("registry_state"),baseline_prefix=results[q].get("ce_prefix"),variant_prefix=variant[q].get("ce_prefix"))
        emit("V7_NAME_AB_RESULT",mode=mode,name_queries=len(names),rank=metrics(variant,gold,set(),"ranked_ids"),selected=metrics(variant,gold,set()),lost_hit1=lost,gained_hit1=gained,ce_pairs=sum(variant[q].get("ce_pairs",0) for q in names),baseline_ce_pairs=sum(results[q].get("ce_pairs",0) for q in names),registry_scope="current_augmented",production_enabled=False)
    emit("V7_RELEVANCE_DEV_BASELINE",**baseline,queries=len(qs),retrieval_documents=len(original),
         corpus_scope="original_187",registry_scope="current_augmented",holdout2_accessed=False)
    rank=metrics(results,gold,set(),"ranked_ids")
    emit("V7_RELEVANCE_RANK_BASELINE",hit1=rank["hit1"],hit3=rank["hit3"],
         hit5=rank["hit5"],mrr=rank["mrr"],queries=len(qs),stage="pre_selection")
    ref=a.reference
    if ref is None:
        hits=sorted((Path.home()/"aegis_private_audit").rglob("v7_retrieval_final_v3_1796239764.json"))
        if len(hits)==1:ref=hits[0]
    if ref is not None:
        prior=json.loads(ref.read_text(encoding="utf-8"))
        old=prior["query_trace"]
        require(set(old)==set(gold) and all(set(old[q]["relevant_doc_ids"])==g for q,g in gold.items()),"REFERENCE_GOLD_SCOPE")
        prev={q:dict(ranked_ids=x["rank"],selected_ids=x["selected"]) for q,x in old.items()}
        for key in ("ranked_ids","selected_ids"):
            pm=metrics(prev,gold,set(),key);cm=metrics(results,gold,set(),key)
            lost=[];gained=[]
            for q,g in gold.items():
                pids=prev[q][key];ids=results[q].get(key,[])
                before=bool(pids and pids[0] in g);after=bool(ids and ids[0] in g)
                if before and not after:lost.append(q)
                if after and not before:gained.append(q)
            emit("V7_RELEVANCE_REFERENCE_COMPARISON",stage=key,previous=pm,current=cm,
                lost_hit1=lost,gained_hit1=gained,identical_gold=True,identical_corpus_not_asserted=True)
            for q in sorted(set(lost+gained)):
                emit("V7_RELEVANCE_RANK_CHANGE",stage=key,qid=q,route=results[q]["route"],
                     previous_route=old[q].get("route"),previous_top5=prev[q][key][:5],
                     current_top5=results[q].get(key,[])[:5],gold_ids=sorted(gold[q]))
    else:emit("V7_RELEVANCE_REFERENCE_NOT_FOUND",optional=True)
    if a.ce4_live:
        import statistics
        require(set(ce4_actual)==set(results) and bool(ce4_timing),"CE4_LIVE_COVERAGE")
        emit("V7_CE4_LIVE_COMPLETE",rank=metrics(ce4_actual,gold,set(),"ranked_ids"),selected=metrics(ce4_actual,gold,set()),
             name_queries=len(ce4_timing),replay_equal=sum(r["replay_equal"] for r in ce4_timing),
             baseline_pairs=sum(r["baseline_pairs"] for r in ce4_timing),actual_pairs=sum(r["actual_pairs"] for r in ce4_timing),
             baseline_ce_mean=statistics.mean(r["baseline_seconds"] for r in ce4_timing),
             actual_ce_mean=statistics.mean(r["actual_seconds"] for r in ce4_timing),
             baseline_ce_median=statistics.median(r["baseline_seconds"] for r in ce4_timing),
             actual_ce_median=statistics.median(r["actual_seconds"] for r in ce4_timing),production_enabled=False)
    if a.selection_ab or a.ce4_live:
        from .v7_selection_ab import report
        report(results,neg,gold,metrics)
        emit("V7_RELEVANCE_DEV_COMPLETE",db_writes=False,holdout2_accessed=False,
             baseline_negative_rejected=sum(x["candidate_count"]==0 for x in neg.values()),
             negatives=len(neg),seconds=round(time.perf_counter()-t,3))
        return
    base_neg={q for q,x in neg.items() if x["candidate_count"]==0}
    for bm in (True,False):
        for d in (.35,.4,.45,.5):
            for c in (-10.,-8.,-6.):
                discarded={q for q,x in results.items() if reject(x,d,c,bm)}
                rejected_neg={q for q,x in neg.items() if reject(x,d,c,bm)}
                emit("V7_RELEVANCE_DEV_RULE",dense_max=d,ce_max=c,bm25_zero=bm,
                    rejected_positive_queries=len(discarded),positive_ids=sorted(discarded),
                    negative_rejected=len(rejected_neg|base_neg),negative_total=len(neg),
                    additional_negative_rejected=len(rejected_neg-base_neg),
                    metrics=metrics(results,gold,discarded),production_enabled=False)
    emit("V7_RELEVANCE_DEV_COMPLETE",db_writes=False,holdout2_accessed=False,
         baseline_negative_rejected=sum(x["candidate_count"]==0 for x in neg.values()),
         negatives=len(neg),seconds=round(time.perf_counter()-t,3))


if __name__=="__main__":main()
