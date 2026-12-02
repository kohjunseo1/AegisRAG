"""Development-only HTTP regression of historical slice or all 88 queries.

Gold is used only after each response. Text probes flag possible omissions,
not semantic entailment. The report deliberately requires manual review.
"""
import argparse
import getpass
import json
import math
import os
import re
import statistics
import time
import uuid

QIDS=tuple(f"Q{i:03d}" for i in range(4,24))
# Business facts derived from the synthetic source documents, not runtime rules.
PROBES={
    "Q004": [r"포인트\s*소멸",r"처리\s*중",r"앱\s*로그인\s*오류",r"처리\s*완료",r"세\s*번째|3\s*번째",r"회신\s*(?:할\s*)?예정"],
    "Q005": [r"메신저",r"지침\s*위반|개인정보.*위반",r"재\s*교육",r"감독\s*강화"],
    "Q006": [r"매월|매달",r"카드\s*결제\s*대금",r"자동\s*(?:출금|이체)",r"동의|신청"],
    "Q007": [r"승인",r"연회비\s*면제",r"안내.*(?:완료|했)"],
    "Q008": [r"8[,]?600",r"USD|달러",r"생활비"],
    "Q009": [r"이사",r"주소\s*변경",r"재\s*발송|다시\s*발송"],
    "Q010": [r"포인트\s*소멸",r"처리\s*중",r"세\s*번째|3\s*번째",r"회신\s*(?:할\s*)?예정"],
    "Q011": [r"카드\s*해지",r"포인트\s*환급",r"위임"],
    "Q012": [r"카드\s*분실",r"재발급",r"배송\s*일정"],
    "Q013": [r"승인",r"연회비\s*면제",r"안내.*(?:완료|했)"],
    "Q014": [r"정산\s*계좌\s*변경",r"가람\s*저축은행",r"온누리\s*은행"],
    "Q015": [r"6[,]?100",r"USD|달러",r"생활비"],
    "Q016": [r"9\s*건"],
    "Q017": [r"콜센터",r"현장\s*점검",r"녹취",r"삭제\s*(?:를\s*)?요청"],
    "Q019": [r"카드\s*해지",r"포인트\s*환급",r"위임"],
}
ANSWER_STATES={"GUARDED_SYNTHETIC_ANSWER","GUARDED_SYNTHETIC_PARTIAL_ANSWER","LOCAL_RECORD_LOOKUP","GROUNDED_EXTRACTIVE_ANSWER","GROUNDED_HYBRID_ANSWER"}

def metrics(rows,field):
    tp=fp=fn=complete=0
    for row in rows:
        g=set(row["expected_ids"]); found=set(row.get(field,[]))
        tp+=len(g&found);fp+=len(found-g);fn+=len(g-found)
        complete+=g<=found
    p=tp/(tp+fp) if tp+fp else 0.0
    r=tp/(tp+fn) if tp+fn else 0.0
    return dict(tp=tp,fp=fp,fn=fn,precision=p,recall=r,f1=2*p*r/(p+r) if p+r else 0.0,
                complete=complete,complete_rate=complete/len(rows) if rows else 0.0)

def summarize(rows):
    citations=metrics(rows,"citation_ids");retrieval=metrics(rows,"candidate_ids")
    facts=[ok for row in rows for ok in row.get("fact_checks",[])]
    natural_facts=[ok for row in rows for ok in row.get("natural_fact_checks",[])]
    natural_rows=[dict(row,summary_ids=sorted({c["doc_id"] for c in row.get("answer_citations",[]) if c.get("source_type")=="HCX_VERIFIED_SUMMARY"} or (set(row.get("citation_ids",[])) if row.get("status") in {"GUARDED_SYNTHETIC_ANSWER","GUARDED_SYNTHETIC_PARTIAL_ANSWER"} else set()))) for row in rows]
    times=sorted(row["elapsed_seconds"] for row in rows)
    answer_count=sum(row.get("status") in ANSWER_STATES and bool(row.get("citation_ids")) for row in rows)
    provider_errors=[row for row in rows if str(row.get("status","")).startswith("HCX_HTTP_") or any(str(k).startswith("HCX_HTTP_") for k in row.get("answer_diagnostics",{}).get("rejection_counts",{}))]
    checks=dict(no_http_errors=all(not row.get("error") for row in rows) and not provider_errors,
                all_answered=answer_count==len(rows),
                context_ok=all(row.get("context_ok") is True for row in rows),
                candidate_recall=retrieval["recall"]>=.95,
                citation_precision=citations["precision"]>=.95,
                citation_recall=citations["recall"]>=.90,
                citation_f1=citations["f1"]>=.90,
                complete_documents=citations["complete_rate"]>=.85,
                fact_probe_rate=bool(facts) and sum(facts)/len(facts)>=.90)
    return dict(retrieval=retrieval,citations=citations,answered=answer_count,provider_error_queries=len(provider_errors),
                natural_answered=sum(row.get("status") in {"GUARDED_SYNTHETIC_ANSWER","GUARDED_SYNTHETIC_PARTIAL_ANSWER"} and bool(row.get("citation_ids")) for row in rows),
                hybrid_answered=sum(row.get("status")=="GROUNDED_HYBRID_ANSWER" and bool(row.get("citation_ids")) for row in rows),
                natural_citations=metrics(natural_rows,"summary_ids"),
                natural_fact_probes=dict(passed=sum(natural_facts),total=len(natural_facts),rate=sum(natural_facts)/len(natural_facts) if natural_facts else None),
                extractive_answered=sum(row.get("status")=="GROUNDED_EXTRACTIVE_ANSWER" and bool(row.get("citation_ids")) for row in rows),
                local_lookup_answered=sum(row.get("status")=="LOCAL_RECORD_LOOKUP" and bool(row.get("citation_ids")) for row in rows),
                fact_probes=dict(passed=sum(facts),total=len(facts),rate=sum(facts)/len(facts) if facts else None,
                                 covered_cases=sum(bool(row.get("fact_checks")) for row in rows)),
                latency=dict(median=statistics.median(times) if times else None,
                             p95=times[math.ceil(.95*len(times))-1] if times else None,
                             maximum=max(times) if times else None),
                http_attempts=sum(row.get("timing",{}).get("http_attempts",0) for row in rows),
                provisional_latency_pass=bool(times) and statistics.median(times)<=10 and times[math.ceil(.95*len(times))-1]<=20,
                numeric_gate=checks,provisional_numeric_pass=all(checks.values()),
                semantic_accuracy_verified=False,manual_review_required=True)

def shadow_comparison(rows):
    """Paired comparison: same generation, with/without the semantic verdict.
    Provider failures are explicitly separated from completed pairs.
    """
    observed=[r for r in rows if isinstance(r.get("first_pass_shadow"),dict) and not r["first_pass_shadow"].get("error")]
    def provider_failure(r):
        return str(r.get("status","")).startswith("HCX_HTTP_") or any(
            str(k).startswith("HCX_HTTP_") for k in r.get("answer_diagnostics",{}).get("rejection_counts",{}))
    paired=[r for r in observed if not r.get("error") and not provider_failure(r)]
    def score(rs,first):
        scored=[]
        for r in rs:
            if first:
                sh=r["first_pass_shadow"]
                text=sh.get("answer","");ids=sh.get("citation_ids",[])
            else:
                text=r.get("natural_summary_text","");ids=r.get("citation_ids",[])
            scored.append(dict(expected_ids=r["expected_ids"],citation_ids=ids,
                               facts=[bool(re.search(p,text,re.I)) for p in r.get("fact_patterns",[])],
                               answer=bool(text and ids)))
        facts=[v for r in scored for v in r["facts"]]
        return dict(citations=metrics(scored,"citation_ids"),answered=sum(r["answer"] for r in scored),
                    queries=len(scored),fact_probes=dict(passed=sum(facts),total=len(facts),rate=sum(facts)/len(facts) if facts else None))
    changes=[]
    for r in paired:
        a=set(r["first_pass_shadow"]["citation_ids"]);b=set(r.get("citation_ids",[]));g=set(r["expected_ids"])
        changes.append(dict(qid=r["qid"],removed_gold_ids=sorted((a-b)&g),
                            removed_non_gold_ids=sorted((a-b)-g),added_ids=sorted(b-a),
                            first_pass_text_changed=r["first_pass_shadow"]["answer"]!=r.get("natural_summary_text","")))
    return dict(observed_queries=len(observed),paired_queries=len(paired),
                unpaired_qids=[r["qid"] for r in rows if r not in paired],
                first_pass_all_observed=score(observed,True),first_pass_paired=score(paired,True),
                reviewed_paired=score(paired,False),changes=changes,manual_semantic_review_required=True,
                first_pass_semantic_verified=False)


def self_test():
    rows=[dict(expected_ids=["A"],citation_ids=["A"],candidate_ids=["A","B"],
               status="LOCAL_RECORD_LOOKUP",context_ok=True,fact_checks=[True],elapsed_seconds=2,timing={})]
    s=summarize(rows);assert s["provisional_numeric_pass"] and s["manual_review_required"]
    rows.append(dict(expected_ids=["B"],citation_ids=[],candidate_ids=["B"],fact_checks=[False],elapsed_seconds=4,error="X"))
    s=summarize(rows);assert not s["provisional_numeric_pass"] and s["citations"]["recall"]==.5
    assert s["latency"]["p95"]==4 and s["fact_probes"]["rate"]==.5
    sh=dict(qid="Q",expected_ids=["A"],citation_ids=["A"],natural_summary_text="접수",fact_patterns=["접수"],
            first_pass_shadow=dict(answer="접수",citation_ids=["A","B"]))
    sc=shadow_comparison([sh])
    assert sc["paired_queries"]==1 and sc["first_pass_paired"]["citations"]["precision"]==.5
    assert sc["reviewed_paired"]["citations"]["precision"]==1 and sc["changes"][0]["removed_non_gold_ids"]==["B"]
    sc=shadow_comparison([dict(sh,status="HCX_HTTP_429",citation_ids=[])])
    assert sc["paired_queries"]==0 and sc["observed_queries"]==1
    print("V7_QUALITY_REGRESSION_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--all",action="store_true",help="Evaluate all 88 historical queries")
    p.add_argument("--cases",nargs="+",help="Evaluate selected query IDs")
    p.add_argument("--stop-on-rate-limit",action="store_true",help="Save partial report and stop rather than repeatedly calling a throttled provider")
    p.add_argument("--interval",type=float,default=0,help="Minimum idle seconds between evaluation queries")
    a=p.parse_args();self_test()
    if not 0<=a.interval<=120:p.error("--interval must be between 0 and 120")
    if a.self_test:return
    import requests
    from . import v7_ui_preview as ui
    from .v7_e2e_acceptance import evaluate
    # Verify source corpus; evaluation reads never modify the server or database.
    source=ui.source_hashes()
    from .db import rag_conn
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        ready=set(ui.check_sources(cur,source))
    queries={}
    for row in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        ui.need(vals and len(set(vals))==1,"QUERY_FORMAT");queries[row["qid"]]=vals[0]
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    ui.need(not (a.all and a.cases),"CHOOSE_ONE_SCOPE")
    qids=tuple(dict.fromkeys(a.cases)) if a.cases else sorted(queries) if a.all else QIDS
    ui.need(set(qids)<=set(queries) and set(qids)<=set(gold),"EVAL_SCOPE")
    if a.all:ui.need(len(qids)==88 and set(qids)==set(gold),"FULL88_SCOPE")
    base="http://127.0.0.1:8000";rows=[]
    with requests.Session() as session:
        session.trust_env=False;session.headers.update({"Origin":base})
        password=getpass.getpass("기존 businessadmin 비밀번호: ")
        rr=session.post(base+"/api/login",json={"login_id":"businessadmin","password":password},timeout=20);del password
        ui.need(rr.ok and rr.json().get("ok") is True,"ADMIN_LOGIN_FAILED")
        me=session.get(base+"/api/me",timeout=10)
        ui.need(me.ok and me.json().get("synthetic_admin_preview") is True,"ADMIN_PREVIEW_REQUIRED")
        csrf=me.json()["csrf"]
        for qid in qids:
            start=time.perf_counter();patterns=PROBES.get(qid,[])
            try:
                rr=session.post(base+"/api/chat",json={"query":queries[qid],"k":3,"conversation_id":uuid.uuid4().hex},headers={"X-CSRF-Token":csrf},timeout=180)
                rr.raise_for_status();data=rr.json()
                result=evaluate(data,gold[qid],"NEW_TOPIC",patterns)
                result["answer_mode"]=data.get("answer_mode")
                result["answer_diagnostics"]=data.get("answer_diagnostics",{})
                result["retrieval_diagnostics"]=data.get("retrieval_diagnostics",{})
                result["natural_summary_text"]=data.get("natural_summary_text","")
                result["natural_fact_checks"]=[bool(re.search(pattern,result["natural_summary_text"],re.I)) for pattern in patterns]
                result["answer_citations"]=data.get("answer_citations",[])
                if "first_pass_shadow" in data:result["first_pass_shadow"]=data["first_pass_shadow"]
                result["masked_documents"]=[{"doc_id":d["doc_id"],"masked_text":d.get("masked_text","")} for d in data.get("docs",[])]
                if data.get("error"):result["error"]=data["error"][:180]
                elif not data.get("synthetic_preview"):result["error"]="NOT_SYNTHETIC_PREVIEW"
            except Exception as exc:
                result=dict(passed=False,error=type(exc).__name__,fact_checks=[False]*len(patterns))
            result.update(qid=qid,expected_ids=sorted(gold[qid]),ready_expected_ids=sorted(gold[qid]&ready),pending_expected_ids=sorted(gold[qid]-ready),query=queries[qid],
                          fact_patterns=patterns,elapsed_seconds=round(time.perf_counter()-start,3))
            rows.append(result)
            ui.emit("V7_QUALITY_CASE",qid=qid,status=result.get("status"),passed=result["passed"],
                    candidate_recall=result.get("candidate_recall"),citation_precision=result.get("citation_precision"),
                    citation_recall=result.get("citation_recall"),fact_checks=result.get("fact_checks"),
                    elapsed_seconds=result["elapsed_seconds"],error=result.get("error"))
            if a.stop_on_rate_limit and (result.get("status")=="HCX_HTTP_429" or "HCX_HTTP_429" in result.get("answer_diagnostics",{}).get("rejection_counts",{})):
                ui.emit("V7_QUALITY_STOP_RATE_LIMIT",completed=len(rows),requested=len(qids))
                break
            if a.interval and qid!=qids[-1]:time.sleep(a.interval)
    summary=summarize(rows)
    if any("first_pass_shadow" in r for r in rows):summary["shadow_comparison"]=shadow_comparison(rows)
    summary["requested_queries"]=len(qids)
    summary["evaluated_queries"]=len(rows)
    summary["evaluation_complete"]=len(rows)==len(qids)
    if len(rows)!=len(qids):summary["provisional_numeric_pass"]=False
    from collections import Counter
    ready_rows=[dict(r,expected_ids=r["ready_expected_ids"]) for r in rows if r["ready_expected_ids"]]
    summary["ready_only_positive_queries"]=dict(queries=len(ready_rows),retrieval=metrics(ready_rows,"candidate_ids"),citations=metrics(ready_rows,"citation_ids"))
    summary["status_counts"]=dict(Counter(r.get("status") or "ERROR" for r in rows))
    summary["answer_mode_counts"]=dict(Counter(r.get("answer_mode") or "NONE" for r in rows))
    summary["pending_gold_queries"]=sum(bool(r["pending_expected_ids"]) for r in rows)
    summary["fact_probe_scope"]="partial; regex probes measure selected fact coverage, not sufficiency for the actual query or semantic accuracy"
    report=dict(schema="v7_quality_regression_v2",scope="selected_development_queries" if a.cases else "historical_development_full88" if a.all else "historical_development_Q004_Q023",independent_test=False,
                db_writes=False,summary=summary,rows=rows)
    path=ui.AUDIT/"e2e_runtime"/("quality_regression_"+str(time.time_ns())+".json")
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(report,f,ensure_ascii=False,indent=2)
    ui.emit("V7_QUALITY_REGRESSION_COMPLETE",**summary,private_report=str(path))
    if not summary["provisional_numeric_pass"]:raise SystemExit(1)

if __name__=="__main__":main()
