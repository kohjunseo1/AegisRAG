"""One real HTTP pass on the existing synthetic UI; no DB changes or model fitting."""
import argparse
import getpass
import json
import os
import re
import time
import uuid


def evaluate(data,expected,mode,patterns):
    docs={d['doc_id'] for d in data.get('docs',[])}
    cited={d['doc_id'] for d in data.get('answer_citations',[])}
    answer=data.get('answer','')
    facts=[bool(re.search(p,answer)) for p in patterns]
    context_ok=data.get('conversation_mode')==mode
    exact=cited==expected and expected<=docs
    return dict(passed=bool(data.get('synthetic_preview')) and not data.get('error') and exact and context_ok and all(facts),
                candidate_ids=sorted(docs),citation_ids=sorted(cited),expected_ids=sorted(expected),
                candidate_recall=len(docs&expected)/len(expected) if expected else None,
                citation_recall=len(cited&expected)/len(expected) if expected else None,
                citation_precision=len(cited&expected)/len(cited) if cited else None,
                fact_checks=facts,context_ok=context_ok,status=data.get('v7_status'),
                conversation_mode=data.get('conversation_mode'),answer=answer,timing=data.get('timing',{}))


def self_test():
    d=dict(synthetic_preview=True,docs=[{'doc_id':'A'}],answer_citations=[{'doc_id':'A'}],answer='승인되었습니다.',conversation_mode='NEW_TOPIC')
    assert evaluate(d,{'A'},'NEW_TOPIC',[r'승인'])['passed']
    assert not evaluate(d,{'A'},'DETAIL',[])['passed']
    assert not evaluate(d,{'A'},'NEW_TOPIC',[r'거절'])['passed']
    assert not evaluate(d,{'B'},'NEW_TOPIC',[])['passed']
    print('V7_E2E_ACCEPTANCE_SELF_TEST_PASS',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true')
    p.add_argument('--cases',nargs='+',help='Run selected independent NEW_TOPIC cases only')
    a=p.parse_args();self_test()
    if a.self_test:return
    import requests
    from . import v7_ui_preview as ui
    queries={}
    for row in ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries.jsonl'):
        vals=[row[k] for k in ('query','question','text') if isinstance(row.get(k),str)]
        ui.need(vals and len(set(vals))==1,'QUERY_FORMAT');queries[row['qid']]=vals[0]
    gold={r['qid']:set(r['relevant_doc_ids']) for r in ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries_gold.jsonl')}
    date=r'2026\s*(?:[-./]\s*10\s*[-./]\s*21|년\s*10월\s*21일)'
    # Exact IDs and factual probes are evaluation-only, never sent to the server.
    plan=[('Q002',queries['Q002'],'Q002','NEW_TOPIC',[r'승인',r'500\s*만',r'1[,]?200\s*만',date]),
          ('FOLLOWUP_DATE','적용일은 언제야?','Q002','DETAIL',[date]),
          ('Q010',queries['Q010'],'Q010','NEW_TOPIC',[r'포인트\s*소멸',r'처리\s*중']),
          ('Q004',queries['Q004'],'Q004','NEW_TOPIC',[r'포인트\s*소멸',r'처리\s*중',r'앱\s*로그인\s*오류',r'처리\s*완료']),
          ('Q016',queries['Q016'],'Q016','NEW_TOPIC',[r'9\s*건']),
          ('FREE_QUERY','김성호 직원이 담당한 보이스피싱 피해 접수 기록 있나요?','Q016','NEW_TOPIC',[r'9\s*건']),
          ('RETRY','다시 조회해줘','Q016','RETRY',[r'9\s*건'])]
    ui.need(plan[5][1] not in set(queries.values()),'FREE_QUERY_NOT_NOVEL')
    if a.cases:
        selected=set(a.cases)
        ui.need(len(selected)==len(a.cases) and selected<={x[0] for x in plan if x[3]=='NEW_TOPIC'},'INDEPENDENT_CASES_ONLY')
        plan=[x for x in plan if x[0] in selected]
    base='http://127.0.0.1:8000';rows=[];conversation_id=uuid.uuid4().hex
    with requests.Session() as session:
        session.trust_env=False;session.headers.update({'Origin':base})
        password=getpass.getpass('기존 businessadmin 비밀번호: ')
        rr=session.post(base+'/api/login',json={'login_id':'businessadmin','password':password},timeout=20);del password
        ui.need(rr.ok and rr.json().get('ok') is True,'ADMIN_LOGIN_FAILED')
        me=session.get(base+'/api/me',timeout=10)
        ui.need(me.ok and me.json().get('synthetic_admin_preview') is True,'ADMIN_PREVIEW_REQUIRED')
        csrf=me.json()['csrf']
        for case,q,qid,mode,patterns in plan:
            start=time.perf_counter()
            try:
                rr=session.post(base+'/api/chat',json={'query':q,'k':3,'conversation_id':conversation_id},headers={'X-CSRF-Token':csrf},timeout=180)
                rr.raise_for_status();data=rr.json()
                result=evaluate(data,gold[qid],mode,patterns)
                if data.get('error'):result['error']=data['error'][:180]
            except Exception as exc:
                result=dict(passed=False,error=type(exc).__name__)
            result.update(case=case,elapsed_seconds=round(time.perf_counter()-start,3));rows.append(result)
            ui.emit('V7_E2E_CASE',**{k:v for k,v in result.items() if k not in ('answer','candidate_ids','citation_ids','expected_ids')})
    path=ui.AUDIT/'e2e_runtime'/('acceptance_'+str(time.time_ns())+'.json')
    failures=sum(not x['passed'] for x in rows)
    report=dict(rows=rows,failures=failures,semantic_accuracy_verified=False,review_transition_tested=False,db_writes=False)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(report,f,ensure_ascii=False,indent=2)
    ui.emit('V7_E2E_ACCEPTANCE_COMPLETE',cases=len(rows),failures=failures,private_report=str(path))
    if failures:raise SystemExit(1)


if __name__=='__main__':main()
