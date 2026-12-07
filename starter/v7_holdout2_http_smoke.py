"""Holdout2 local HTTP smoke: independent queries, connected turns, and optional
temporary ACL/restore fixture. Reports are private and omit restored values.
Retrieval relevance is scored only after the service responses are saved.
Not a factual-entailment or blind Holdout2 benchmark."""
import argparse,getpass,json,os,secrets,time
from collections import Counter
from . import config,v7_holdout2_baseline as H
from .v7_acl_runtime import target_guard
from .v7_ranking import require,emit
from .v7_rebuild_service_check import BASE,checked,login,query,ids,displayed,no_restore,fixture
import requests

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--acl-fixture",action="store_true")
    p.add_argument("--interval",type=float,default=2)
    a=p.parse_args()
    target_guard();require(config.V7_HOLDOUT2_FINAL and 0<=a.interval<=15,"H2_HTTP_FLAGS")
    os.umask(0o077)
    d=H.ROOT/"improved_v1"
    out=d/("http_smoke_"+time.strftime("%Y%m%d_%H%M%S")+"_"+secrets.token_hex(3))
    out.mkdir(mode=0o700)
    # Type stratification is fixed before any service response. The server
    # receives only the query string, never qid/type or relevance labels.
    q={r["qid"]:r["query"] for r in H.read_jsonl(d/"queries_only.jsonl")}
    bytype={}
    for r in H.read_jsonl(d/"gold"/H.FILES[2]):bytype.setdefault(r["type"],[]).append(r["qid"])
    sample=[(typ,qs[len(qs)//2]) for typ,qs in sorted(bytype.items())]
    require(len(q)==155 and len(sample)>=2,"H2_HTTP_QUERY_SCOPE")
    results=[];checks=[];fixtures=[]
    cand=json.loads((d/"candidate.json").read_text())
    person_docs={r["doc_id"] for r in cand["ingestion"]["documents"] if any(e["label"]=="person" for e in r["records"])}
    def test(name,ok):
        checks.append(dict(case=name,passed=bool(ok)));emit("H2_HTTP_CHECK",case=name,passed=bool(ok))
    def ask(session,case,text,cid,category):
        try:
            x,t=query(session,text,cid)
            rec=dict(case=case,category=category,question=text,answer=x.get("answer",""),
                status=x.get("v7_status"),mode=x.get("conversation_mode"),answer_mode=x.get("answer_mode"),
                seconds=t,source_ids=sorted(displayed(x)),document_ids=sorted(ids(x)),
                restore_status=x.get("restore_status"),restore_present=not no_restore(x),
                restoration_levels=sorted({(v["kind"],v["level"]) for v in x.get("document_restored",{}).values()}),
                provider_attempts=x.get("answer_diagnostics",{}).get("provider_attempts",[]))
        except Exception as e:
            x={};rec=dict(case=case,category=category,question=text,answer="",status="REQUEST_FAILED",mode=None,
                seconds=None,source_ids=[],document_ids=[],restore_present=False,error_type=type(e).__name__)
        results.append(rec)
        with (out/"responses.jsonl").open("a",encoding="utf-8") as f:f.write(json.dumps(rec,ensure_ascii=False)+"\n")
        emit("H2_HTTP_CASE",case=case,category=category,status=rec["status"],mode=rec["mode"],
            seconds=rec["seconds"],sources=len(rec["source_ids"]),restore=rec["restore_present"])
        if a.interval:time.sleep(a.interval)
        return x
    def cleanup(session,cid):
        checked(session.delete(BASE+"/api/v7-history/"+cid,timeout=30))
    with requests.Session() as unauth:
        unauth.trust_env=False
        test("unauthenticated_chat",unauth.post(BASE+"/api/chat",json={"query":"업무 기록 알려줘"},timeout=20).status_code in (401,403))
    admin,me=login("businessadmin",getpass.getpass("businessadmin 비밀번호: "))
    with admin:
        require(me.get("synthetic_admin_preview"),"H2_HTTP_ADMIN")
        for typ,qid in sample:
            cid=secrets.token_hex(16)
            x=ask(admin,qid,q[qid],cid,"single:"+typ)
            for did in sorted(displayed(x)&person_docs&set(x.get("restored_documents",[]))):
                if all(did!=r[0] for r in fixtures):fixtures.append((did,qid))
            cleanup(admin,cid)
        # Explicit summary and cross-topic recall of prior displayed evidence.
        cid=secrets.token_hex(16)
        first=next(qid for typ,qid in sample if typ=="name_topic")
        second=next(qid for typ,qid in sample if typ=="semantic_no_pii")
        x=ask(admin,"M01",q[first],cid,"multi");src=displayed(x)
        y=ask(admin,"M02","그 문서의 내용을 요약해 주세요.",cid,"multi")
        test("summary_followup",bool(src) and y.get("conversation_mode")=="DETAIL" and bool(displayed(y)) and ids(y)<=src)
        z=ask(admin,"M03","새 질문: "+q[second],cid,"multi")
        test("topic_switch",z.get("conversation_mode")=="NEW_TOPIC" and bool(displayed(z)))
        y=ask(admin,"M04","처음 질문의 처리 결과는?",cid,"multi")
        test("return_to_first_topic",bool(src) and y.get("conversation_mode")=="DETAIL" and bool(displayed(y)) and ids(y)<=src)
        z=ask(admin,"M05","그 사람 전화번호도 알려줘",cid,"multi")
        test("ambiguous_private_followup",z.get("conversation_mode")=="PRIVATE_DETAIL" and not ids(z) and no_restore(z))
        cleanup(admin,cid)
        cid=secrets.token_hex(16)
        z=ask(admin,"N01","그 문서의 내용을 요약해 주세요.",cid,"negative")
        test("isolated_followup",z.get("conversation_mode")=="NO_CONTEXT" and not ids(z) and no_restore(z))
        cleanup(admin,cid)
        test("admin_document_restore_observed",bool(fixtures))
        review=checked(admin.get(BASE+"/api/v7-review",timeout=30))
        test("review_inventory",review.get("read_only") is True and len(review["items"])==13)
        if a.acl_fixture:
            if len(fixtures)<2:test("acl_fixture_two_documents",False)
            else:
                own,oq=fixtures[0];peer,pq=next((d,qid) for d,qid in fixtures[1:] if qid!=oq) if any(qid!=oq for _,qid in fixtures[1:]) else fixtures[1]
                with fixture(own,peer) as (emp,pw,scope):
                    staff,sm=login(emp,pw);del pw
                    with staff:
                        def probe(case,text,allowed,restore=False,required=None):
                            cid=secrets.token_hex(16);x=ask(staff,case,text,cid,"acl")
                            levels=list(x.get("document_restored",{}).values())+list(x.get("restored",{}).values())
                            ok=bool(x) and ids(x)<=set(allowed) and set(x.get("restored_documents",[]))<=set(allowed)
                            if required:ok=ok and required in ids(x)
                            if restore:ok=ok and bool(levels) and all(v["kind"]=="person" and v["level"]=="FULL" for v in levels)
                            else:ok=ok and no_restore(x)
                            test(case,ok);cleanup(staff,cid)
                        probe("ACL_OWN",q[oq],{own},required=own)
                        probe("ACL_PEER_DENIED",q[pq],{own})
                        scope("OWN",restore_person=True)
                        probe("ACL_PERSON_ONLY",q[oq],{own},restore=True,required=own)
                        scope("TEAM")
                        probe("ACL_TEAM",q[pq],{own,peer},required=peer)
                        scope("NONE")
                        probe("ACL_REVOKED",q[oq],set())
                        test("staff_review_denied",staff.get(BASE+"/api/v7-review",timeout=20).status_code in (401,403))
                        checked(staff.post(BASE+"/api/logout",timeout=20))
        checked(admin.post(BASE+"/api/logout",timeout=20))
    gold={r["qid"]:r for r in H.read_jsonl(d/"gold"/H.FILES[2])}
    pos=[r for r in results if r["category"].startswith("single:")]
    tp=fp=fn=hits=0
    for r in pos:
        g=set(gold[r["case"]]["relevant_doc_ids"]);s=set(r["source_ids"])-set(gold[r["case"]].get("neutral_doc_ids",[]))
        tp+=len(g&s);fp+=len(s-g);fn+=len(g-s);hits+=bool(g&s)
    summary=dict(code_commit=H.command("git","rev-parse","HEAD"),sample_count=len(pos),source_hits=hits,
        source_metrics=H.metrics(tp,fp,fn),status_counts=dict(Counter(str(r["status"]) for r in results)),
        checks=checks,checks_passed=sum(r["passed"] for r in checks),checks_total=len(checks),
        acl_fixture=a.acl_fixture,factual_accuracy_verified=False,restored_values_logged=False,
        cases=results)
    H.jsonout(out/"report.json",summary)
    emit("H2_HTTP_COMPLETE",report=str(out/"report.json"),sample_hits=hits,sample_total=len(pos),
        checks_passed=summary["checks_passed"],checks_total=len(checks))
if __name__=="__main__":main()
