"""Local synthetic demo candidate screening, not a blind performance benchmark.
Select from the frozen V8 search results; send only natural user questions to
the HTTP service. Save actual responses and masked displayed evidence locally
for manual factual review. Never persist restoration maps or credentials."""
import argparse,getpass,json,os,secrets,time
from collections import Counter,defaultdict
from . import config,v7_holdout2_baseline as H
from .v7_ranking import require,emit
from .v7_acl_runtime import target_guard
from .v7_rebuild_service_check import BASE,checked,login,query,ids,displayed,no_restore

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--per-type",type=int,default=2)
    p.add_argument("--multi-count",type=int,default=7)
    p.add_argument("--interval",type=float,default=1)
    p.add_argument("--login",default="businessadmin")
    a=p.parse_args()
    require(config.V7_HOLDOUT2_FINAL and 1<=a.per_type<=3 and 0<=a.multi_count<=8 and 0<=a.interval<=15,"DEMO_FLAGS")
    target_guard();os.umask(0o077)
    d=H.ROOT/"query_recovery_v8"
    seal=json.loads((d/"inference_frozen.json").read_text())
    manifest=json.loads((d/"manifest.json").read_text())
    require(manifest["query_recovery_v8"] and seal["retrieval_sha256"]==H.digest(d/"retrieval_run.jsonl") and seal["queries_sha256"]==H.digest(d/"queries_only.jsonl"),"DEMO_SEAL")
    q={r["qid"]:r["query"] for r in H.read_jsonl(d/"queries_only.jsonl")}
    gold={r["qid"]:r for r in H.read_jsonl(d/"gold"/H.FILES[2])}
    rr={r["qid"]:r for r in H.read_jsonl(d/"retrieval_run.jsonl")}
    require(len(q)==155 and set(q)==set(gold)==set(rr),"DEMO_SCOPE")
    ready={x["doc_id"] for x in json.loads((d/"candidate.json").read_text())["ingestion"]["documents"]}
    def score(qid):
        g=gold[qid];rel=set(g["relevant_doc_ids"])&ready
        ev=[x for x in rr[qid]["evidence_doc_ids"] if x not in set(g.get("neutral_doc_ids",[]))]
        n=len(rel&set(ev))
        return (bool(ev and ev[0] in rel),n/len(ev) if ev else 0,n/len(rel) if rel else 0,-len(ev))
    groups=defaultdict(list)
    for qid in q:
        if not rr[qid].get("error") and set(rr[qid]["evidence_doc_ids"])&set(gold[qid]["relevant_doc_ids"]):
            groups[gold[qid]["type"]].append(qid)
    sample=[qid for typ in sorted(groups) for qid in sorted(groups[typ],key=score,reverse=True)[:a.per_type]]
    out=d/("demo_quality_"+time.strftime("%Y%m%d_%H%M%S")+"_"+secrets.token_hex(3))
    out.mkdir(mode=0o700)
    records=[];checks=[];singles=[];multi=[];request_failures=0
    def save():
        tmp=out/"report.tmp"
        tmp.write_text(json.dumps(dict(search_commit=manifest["code_commit"],client_commit=H.command("git","rev-parse","HEAD"),
            selected_on_existing_gold=True,blind_benchmark=False,factual_accuracy_verified=False,
            restore_values_logged=False,checks=checks,single_cases=singles,multi_scenarios=multi,
            status_counts=dict(Counter(str(x["status"]) for x in records)),requests=len(records),
            request_failures=request_failures),ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        os.replace(tmp,out/"report.json")
    def check(case,ok):
        checks.append(dict(case=case,passed=bool(ok)))
    def ask(s,case,text,cid,expected=None):
        nonlocal request_failures
        try:
            x,t=query(s,text,cid)
            diag=x.get("answer_diagnostics") or {}
            ds=displayed(x)
            rec=dict(case=case,question=text,answer=x.get("answer",""),status=x.get("v7_status"),
                answer_mode=x.get("answer_mode"),conversation_mode=x.get("conversation_mode"),
                seconds=t,source_ids=sorted(ds),restore_status=x.get("restore_status"),
                restored_documents=sorted(x.get("restored_documents",[])),
                output_scan_reports=diag.get("output_scan_reports",[]),
                reason=diag.get("reason"),identity_state=diag.get("identity_state"),
                evidence=[dict(doc_id=v["doc_id"],masked_text=v.get("masked_text","")) for v in x.get("docs",[]) if v["doc_id"] in ds])
            require(ds<=ready and ids(x)<=ready,"DEMO_SOURCE_SCOPE")
            if expected is not None:
                rec.update(expected_ids=sorted(expected),source_hit=bool(ds&expected))
            request_failures=0
        except Exception as e:
            x={};rec=dict(case=case,question=text,answer="",status="REQUEST_FAILED",source_ids=[],
                seconds=None,error_type=type(e).__name__)
            request_failures+=1
        records.append(rec)
        with (out/"responses.jsonl").open("a",encoding="utf-8") as f:f.write(json.dumps(rec,ensure_ascii=False)+"\n")
        emit("H2_DEMO_CASE",case=case,status=rec["status"],seconds=rec["seconds"],sources=len(rec["source_ids"]))
        if a.interval:time.sleep(a.interval)
        return rec,x
    def cleanup(s,cid):
        try:checked(s.delete(BASE+"/api/v7-history/"+cid,timeout=30))
        except Exception as e:emit("H2_DEMO_HISTORY_CLEANUP_FAILED",error=type(e).__name__)
    admin,me=login(a.login,getpass.getpass(a.login+" 비밀번호: "))
    with admin:
        try:
            require(me.get("synthetic_admin_preview"),"DEMO_ADMIN_PREVIEW_REQUIRED")
            emit("H2_DEMO_START",single_candidates=len(sample),multi_candidates=a.multi_count,report=str(out/"report.json"))
            for qid in sample:
                cid=secrets.token_hex(16)
                try:
                    rec,_=ask(admin,qid,q[qid],cid,set(gold[qid]["relevant_doc_ids"])&ready)
                    rec["type"]=gold[qid]["type"];singles.append(rec);save()
                finally:cleanup(admin,cid)
                if request_failures>=2:break
            # Only successful source-grounded single turns seed multi-turn
            # candidates; final content judgment remains manual.
            good=[r for r in singles if r.get("source_hit") and r.get("answer") and r["status"] in ("CITED_TEXT_UNVERIFIED","EXTRACTIVE_GROUNDED")]
            good.sort(key=lambda r:(score(r["case"]),-len(r["source_ids"])),reverse=True)
            preferred=("name_topic","hybrid_paraphrase","staff_owner","name_variant","value_exact","value_format_variant","address_exact","address_partial")
            seeds=[]
            for typ in preferred:
                r=next((x for x in good if x["type"]==typ),None)
                if r:seeds.append(r)
            for r in good:
                if r not in seeds:seeds.append(r)
            for i,seed in enumerate(seeds[:a.multi_count],1):
                if request_failures>=2:break
                cid=secrets.token_hex(16);case=f"M{i:02d}";turns=[]
                scenario=dict(case=case,seed=seed["case"],turns=turns)
                multi.append(scenario)
                try:
                    r,x=ask(admin,case+"-1",seed["question"],cid,set(gold[seed["case"]]["relevant_doc_ids"])&ready);turns.append(r)
                    src=displayed(x)
                    if not r.get("source_hit"):continue
                    r,y=ask(admin,case+"-2","그 문서의 내용을 요약해 주세요.",cid,src);turns.append(r)
                    check(case+"_summary",bool(displayed(y)) and displayed(y)<=src and y.get("conversation_mode")=="DETAIL")
                    if i%3==1:
                        r,y=ask(admin,case+"-3","그 사람 전화번호도 알려줘.",cid);turns.append(r)
                        check(case+"_privacy",y.get("conversation_mode")=="PRIVATE_DETAIL" and not ids(y) and no_restore(y))
                    elif i%3==2:
                        other=next((x for x in good if x["case"]!=seed["case"] and not set(x["source_ids"])&src),None)
                        if other:
                            r,y=ask(admin,case+"-3","새 질문: "+other["question"],cid,set(gold[other["case"]]["relevant_doc_ids"])&ready);turns.append(r)
                            check(case+"_switch",bool(r.get("source_hit")) and y.get("conversation_mode")=="NEW_TOPIC")
                            r,y=ask(admin,case+"-4","처음 질문의 처리 결과는?",cid,src);turns.append(r)
                            check(case+"_return",bool(displayed(y)) and displayed(y)<=src and y.get("conversation_mode")=="DETAIL")
                    else:
                        r,y=ask(admin,case+"-3","처리 결과는?",cid,src);turns.append(r)
                        check(case+"_detail",bool(displayed(y)) and displayed(y)<=src and y.get("conversation_mode")=="DETAIL")
                finally:cleanup(admin,cid);save()
        finally:
            save()
            try:checked(admin.post(BASE+"/api/logout",timeout=20))
            except Exception as e:emit("H2_DEMO_LOGOUT_FAILED",error=type(e).__name__)
    emit("H2_DEMO_COMPLETE",report=str(out/"report.json"),single=len(singles),multi=len(multi),
        source_hits=sum(bool(r.get("source_hit")) for r in singles),checks_passed=sum(c["passed"] for c in checks),checks_total=len(checks))
if __name__=="__main__":main()
