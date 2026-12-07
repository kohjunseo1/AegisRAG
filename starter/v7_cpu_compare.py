"""Short CPU regression on the actual V7 corpus. No HCX or DB writes."""
import argparse
import gc
import json
import os
import time
from pathlib import Path

DEFAULT_QIDS=("Q002","Q004","Q010","Q016","Q023")


def quantize_linear(model):
    import torch
    engines=torch.backends.quantized.supported_engines
    engine=next((x for x in ("x86","fbgemm","qnnpack") if x in engines),None)
    if not engine:raise RuntimeError("NO_INT8_CPU_ENGINE")
    torch.backends.quantized.engine=engine
    model=torch.ao.quantization.quantize_dynamic(model,{torch.nn.Linear},dtype=torch.qint8,inplace=True)
    count=sum(isinstance(m,torch.ao.nn.quantized.dynamic.Linear) for m in model.modules())
    if not count:raise RuntimeError("NO_QUANTIZED_LINEAR_LAYERS")
    return model.eval(),engine,count


class CachedDense:
    def __init__(self,base):self.base=base;self.cache={};self.seconds=0.0
    def encode(self,texts,kind):
        k=(tuple(texts),kind)
        if k not in self.cache:
            start=time.perf_counter();self.cache[k]=self.base.encode(texts,kind)
            self.seconds+=time.perf_counter()-start
        return self.cache[k]


class MeasuredCE:
    def __init__(self,base):self.base=base;self.calls=[];self.seconds=0.0;self.warmed=False
    def score(self,pairs):
        pairs=list(pairs)
        if not pairs:return []
        if not self.warmed:
            self.base.score(pairs[:1]);self.warmed=True
        start=time.perf_counter();out=self.base.score(pairs)
        self.seconds+=time.perf_counter()-start
        self.calls.append((tuple(pairs),list(out)))
        return out


def compare_case(a,b):
    if len(a["calls"])!=len(b["calls"]):raise RuntimeError("CE_CALL_DRIFT")
    diffs=[]
    for (pa,sa),(pb,sb) in zip(a["calls"],b["calls"]):
        if pa!=pb or len(sa)!=len(sb):raise RuntimeError("CE_PAIR_DRIFT")
        diffs.extend(abs(x-y) for x,y in zip(sa,sb))
    return dict(pairs=len(diffs),max_abs_logit_delta=max(diffs,default=0.0),
                mean_abs_logit_delta=sum(diffs)/len(diffs) if diffs else 0.0,
                fp32_ce_seconds=round(a["seconds"],3),int8_ce_seconds=round(b["seconds"],3),
                same_gate_status=a["status"]==b["status"],same_documents=a["docs"]==b["docs"],
                fp32_documents=a["docs"],int8_documents=b["docs"])


def self_test():
    a=dict(calls=[((('q','d'),),[1.0])],seconds=2.,status='LOCAL_CONTEXT_READY',docs=['D'])
    b=dict(a,calls=[((('q','d'),),[1.25])],seconds=1.)
    x=compare_case(a,b)
    assert x['pairs']==1 and x['max_abs_logit_delta']==0.25 and x['same_documents']
    class Fake:
        def __init__(self):self.n=0
        def encode(self,t,k):self.n+=1;return self.n
        def score(self,p):return [float(len(d)) for q,d in p]
    d=Fake();c=CachedDense(d);assert c.encode(['a'],'query')==c.encode(['a'],'query')==1
    ce=MeasuredCE(d);assert ce.score([('q','abc')])==[3.] and len(ce.calls)==1
    print('V7_CPU_COMPARE_SELF_TEST_PASS',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true');p.add_argument('--qids',nargs='+',default=list(DEFAULT_QIDS))
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_ui_preview as ui
    from .v7_acl_runtime import load_scope,rank_scope
    from .business_admin import connection
    from .v7_adaptive_relevance import variable_metrics
    ui.need(len(a.qids)==len(set(a.qids)) and 0<len(a.qids)<=10,'QID_SCOPE')
    ui.need(os.getenv('AEGIS_V7_SYNTHETIC_UI')=='1' and os.getenv('AEGIS_V7_ADMIN_PREVIEW')=='1','PREVIEW_FLAGS_REQUIRED')
    ui.preload();m=ui.MODELS
    with connection() as conn:
        admin=conn.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
            FROM auth.user_info u JOIN auth.role_info r USING(role_code) WHERE u.login_id='businessadmin'""").fetchone()
    scope=load_scope(admin,set(m['source']),synthetic_admin=True)
    ui.need(scope is not None and len(scope.allowed)==184,'FULL_SCOPE_REQUIRED')
    queries={}
    for row in ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries.jsonl'):
        vals=[row[k] for k in ('query','question','text') if isinstance(row.get(k),str)]
        ui.need(vals and len(set(vals))==1,'QUERY_FORMAT');queries[row['qid']]=vals[0]
    ui.need(set(a.qids)<=set(queries),'QID_NOT_FOUND')
    dense=CachedDense(m['dense']);ce=MeasuredCE(m['ce']);results={}
    def run(label):
        out={}
        for qid in a.qids:
            ce.calls=[];ce.seconds=0.0
            start=time.perf_counter();d0=dense.seconds
            status,packet=rank_scope(queries[qid],scope,detector=m['detector'],dense=dense,ce=ce,kiwi=m['kiwi'],lr=m['lr'],gate_prune=True)
            elapsed=time.perf_counter()-start
            state=packet['status'] if packet else status
            docs=[d['doc_id'] for d in packet['documents']] if packet else []
            out[qid]=dict(calls=ce.calls,seconds=ce.seconds,status=state,docs=docs)
            ui.emit('V7_CPU_COMPARE_CASE',mode=label,qid=qid,status=state,documents=len(docs),ce_pairs=sum(len(p) for p,s in ce.calls),ce_seconds=round(ce.seconds,3),dense_seconds=round(dense.seconds-d0,3),total_seconds=round(elapsed,3))
        return out
    results['fp32']=run('FP32')
    start=time.perf_counter();m['ce'].model,engine,count=quantize_linear(m['ce'].model);gc.collect()
    ui.emit('V7_CPU_INT8_READY',engine=engine,linear_layers=count,seconds=round(time.perf_counter()-start,3),peak_rss_mib=ui.peak_rss_mib())
    ce=MeasuredCE(m['ce']);results['int8']=run('INT8')
    gold={};confusable={}
    for row in ui.read_jsonl(ui.EVAL/'holdout_retrieval_queries_gold.jsonl'):
        q=row['qid']
        if q in a.qids:gold[q]=set(row['relevant_doc_ids']);confusable[q]=set(row.get('confusable_doc_ids',[]))
    ui.need(set(gold)==set(a.qids),'GOLD_SCOPE')
    rows=[dict(qid=q,**compare_case(results['fp32'][q],results['int8'][q])) for q in a.qids]
    metrics={mode:variable_metrics({q:r['docs'] for q,r in cases.items()},gold,confusable) for mode,cases in results.items()}
    # This is a small development regression, not independent release evidence.
    fp=sum(x['fp32_ce_seconds'] for x in rows);iq=sum(x['int8_ce_seconds'] for x in rows)
    report=dict(rows=rows,metrics=metrics,fp32_ce_seconds=fp,int8_ce_seconds=iq,
        ce_speedup=fp/iq if iq else None,exact_parity=all(x['same_documents'] and x['same_gate_status'] for x in rows),
        peak_rss_mib=ui.peak_rss_mib(),threads=m['ce'].torch.get_num_threads(),engine=engine,
        independent_test=False,external_calls=0,db_writes=False)
    path=ui.AUDIT/'e2e_runtime'/('cpu_compare_'+str(time.time_ns())+'.json')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(report,f,ensure_ascii=False,indent=2)
    ui.emit('V7_CPU_COMPARE_COMPLETE',**{k:v for k,v in report.items() if k!='rows'},private_report=str(path))


if __name__=='__main__':main()
