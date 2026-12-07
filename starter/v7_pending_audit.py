"""Read-only development review inventory, including before/after query cases."""
import argparse
import hashlib
import json
import os
import time
from collections import Counter
from types import SimpleNamespace


def build_cases(gold_rows,queries,pending,ready):
    cases=[]
    seen=set()
    for row in gold_rows:
        qid=row['qid']
        relevant=set(row['relevant_doc_ids'])
        held=relevant & pending
        if not held:continue
        if qid in seen or qid not in queries:raise RuntimeError('REVIEW_QUERY_SCOPE')
        seen.add(qid)
        cases.append(dict(qid=qid,query=queries[qid],pending_ids=sorted(held),ready_ids=sorted(relevant & ready),
                          expected_before='PARTIAL_READY' if relevant & ready else 'PENDING_ONLY',
                          expected_after_ids=sorted(relevant)))
    return cases


def self_test():
    rows=[dict(qid='A',relevant_doc_ids=['P']),dict(qid='B',relevant_doc_ids=['P','R']),dict(qid='C',relevant_doc_ids=['R'])]
    x=build_cases(rows,{'A':'a','B':'b','C':'c'},{'P'},{'R'})
    assert [r['expected_before'] for r in x]==['PENDING_ONLY','PARTIAL_READY']
    assert x[1]['expected_after_ids']==['P','R']
    print('V7_PENDING_AUDIT_SELF_TEST_PASS',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true');p.add_argument('--threads',type=int,default=2)
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_ui_preview as ui
    from .db import rag_conn
    ui.target_guard();source=ui.source_hashes()
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        cur.execute('SELECT document_id,privacy_status,source_hash,privacy_reason,metadata_status FROM rag.document_info ORDER BY document_id')
        rows=cur.fetchall()
        ui.need(len(rows)==187 and {r[0] for r in rows}==set(source) and all(source[d]==h for d,s,h,why,meta in rows),'REVIEW_SOURCE_SCOPE')
        ready={d for d,s,*_ in rows if s=='READY'}
        pending={d for d,s,*_ in rows if s=='REVIEW_REQUIRED'}
        cur.execute('SELECT doc_id,count(*) FROM rag.chunks GROUP BY doc_id')
        chunks=dict(cur.fetchall())
        ui.need(len(ready)==184 and len(pending)==3 and not pending & set(chunks),'REVIEW_BASELINE_SCOPE')
    docs={str(r['id']):r for r in ui.read_jsonl(ui.EVAL/'holdout_labeled.jsonl') if str(r['id']) in pending}
    ui.need(set(docs)==pending,'REVIEW_SOURCE_MISSING')
    detector=ui.load_detector(SimpleNamespace(threads=a.threads,model_dir=None))
    review=[]
    for d,s,h,why,meta in rows:
        if d not in pending:continue
        text=docs[d]['text'];ui.need(hashlib.sha256(text.encode()).hexdigest()==h,'REVIEW_SOURCE_HASH')
        typed,diag=detector.detect(text)
        item=dict(doc_id=d,db_status=s,db_reason=why,metadata_status=meta,source_hash=h,
                  text=text,detector_status=diag.get('status'),typed_spans=typed,
                  review_events=diag.get('review_events',[]),mask_intervals=diag.get('mask_intervals',[]),
                  unmapped=diag.get('unmapped_non_o_uncovered_tokens'))
        review.append(item)
        ui.emit('V7_PENDING_CASE',doc_id=d,db_status=s,detector_status=item['detector_status'],typed=len(typed),review_events=len(item['review_events']),mask_intervals=len(item['mask_intervals']))
    queries={}
    for row in ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries.jsonl'):
        vals=[row[k] for k in ('query','question','text') if isinstance(row.get(k),str)]
        ui.need(vals and len(set(vals))==1,'QUERY_FORMAT');queries[row['qid']]=vals[0]
    cases=build_cases(ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries_gold.jsonl'),queries,pending,ready)
    # Gold is used only for this private evaluation plan, never runtime ranking.
    report=dict(documents=review,query_cases=cases,uncovered_pending_ids=sorted(pending-{d for c in cases for d in c['pending_ids']}),
                ready_count=len(ready),review_count=len(pending),db_writes=False,external_calls=0)
    path=ui.AUDIT/'e2e_runtime'/('pending_review_'+str(time.time_ns())+'.json')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(report,f,ensure_ascii=False,indent=2)
    ui.emit('V7_PENDING_AUDIT_COMPLETE',ready=len(ready),pending=len(pending),query_cases=len(cases),
            expected_before=dict(Counter(c['expected_before'] for c in cases)),uncovered_pending_ids=report['uncovered_pending_ids'],private_report=str(path))


if __name__=='__main__':main()
