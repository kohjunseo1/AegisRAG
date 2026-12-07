"""Paired role candidate/ranking comparison on historical A187, read only.
One query preparation, one dense pass and shared CE pairs across policies.
No production gate changes, external requests, or identity/restore authorization.
"""
import argparse
from collections import Counter
import json
import os
import time
from types import SimpleNamespace

MODES=("exact_name","hard_role","compatible_role")

class CachedCE:
    def __init__(self,base):
        self.base=base;self.cache={}
    def score(self,pairs):
        missing=list(dict.fromkeys(p for p in pairs if p not in self.cache))
        if missing:
            scores=self.base.score(missing)
            if len(scores)!=len(missing):raise RuntimeError("CE_SCORE_COUNT")
            self.cache.update(zip(missing,scores))
        return [self.cache[p] for p in pairs]

def self_test():
    class CE:
        pairs=0
        def score(self,ps):
            self.pairs+=len(ps);return [float(len(d)) for q,d in ps]
    c=CE();cache=CachedCE(c)
    assert cache.score([("q","a"),("q","bb")])==[1.,2.]
    assert cache.score([("q","bb"),("q","ccc"),("q","bb")])==[2.,3.,2.]
    assert c.pairs==3
    from .v7_identity_policy_eval import role_sets
    assert role_sets([("A",{"staff"},{"과장"}),("B",set(),set())],"과장")["compatible_role"]=={"A","B"}
    print("V7_ROLE_RANK_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--threads",type=int,default=2)
    p.add_argument("--fp32",action="store_true",help="Use unquantized CE instead of current local INT8 runtime")
    a=p.parse_args();self_test()
    if a.self_test:return
    if not 1<=a.threads<=8:p.error("threads must be 1..8")
    import numpy as np
    from . import v7_ui_preview as ui
    from .business_admin import connection
    from .v7_acl_runtime import load_scope,prepare_query,synthetic_admin_enabled
    from .v7_conversation import known_subjects,person_request_scope
    from .v7_evidence_gate import mention_roles
    from .v7_identity_policy_eval import role_sets
    from .v7_local_runtime import rank_prepared
    from .v7_db_retrieval import Dense,LocalCE,Lexical,kiwi_terms,metrics
    from .v7_relevance_runtime import load
    from .v7_adaptive_relevance import variable_metrics
    from kiwipiepy import Kiwi
    ui.target_guard()
    os.environ.update(AEGIS_V7_SYNTHETIC_UI="1",AEGIS_V7_ADMIN_PREVIEW="1",
                      HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",TOKENIZERS_PARALLELISM="false")
    ui.preflight();source=ui.source_hashes()
    with connection() as c:
        admin=c.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
            FROM auth.user_info u JOIN auth.role_info r USING(role_code)
            WHERE u.login_id='businessadmin'""").fetchone()
    ui.need(admin and synthetic_admin_enabled(admin),"ADMIN_PREVIEW_ACCOUNT_NOT_READY")
    scope=load_scope(admin,set(source),synthetic_admin=True)
    ui.need(scope is not None,"ADMIN_SCOPE_EMPTY")
    dids=sorted(scope.allowed)
    known={n for d,g,n in scope.evidence.mentions.values() if d in scope.allowed}
    queries={}
    for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        ui.need(vals and len(set(vals))==1,"QUERY_FORMAT")
        text=vals[0].strip();names=known_subjects(text,known)
        if len(names)!=1:continue
        role,broad=person_request_scope([text],list(names))
        if role:queries[r["qid"]]=(text,next(iter(names)),role)
    ui.need(bool(queries),"ROLE_QUERY_SCOPE")
    detector=ui.load_detector(SimpleNamespace(threads=a.threads,model_dir=None))
    prepared={};skipped=Counter();cohort=[]
    for q,(text,name,role) in queries.items():
        status,prep=prepare_query(text,detector,scope,record_mode=True)
        if prep is not None and (any(e["label"]!="person" for e in prep[2]) or prep[4]):
            skipped["explicit_attribute_or_region"]+=1;continue
        cohort.append(q)
        if prep is None or set(prep[3])!={name}:
            skipped["query_preparation_failed"]+=1;continue
        infos=mention_roles(scope.evidence,scope.views,scope.allowed,name)
        sets=role_sets([(scope.evidence.mentions[m][0],r,rs) for m,(r,rs) in infos.items()],role)
        ui.need(all(s<=scope.allowed for s in sets.values()),"ROLE_SCOPE")
        prepared[q]=(prep,sets)
    del detector
    ui.need(bool(cohort),"ROLE_ONLY_COHORT_EMPTY")
    ranks={m+"_"+k:{q:[] for q in cohort} for m in MODES for k in ("RR4","LR")}
    counts={m:Counter() for m in MODES}
    if prepared:
        kiwi=Kiwi(num_workers=1)
        lex=Lexical({d:kiwi_terms(kiwi,scope.corpus.plain[d]) for d in dids})
        lr=load(ui.AUDIT/"e2e_runtime/relevance_lr_v1.json")
        qids=list(prepared);dense=Dense(4,a.threads)
        qv=dense.encode([prepared[q][0][0] for q in qids],"query")
        matrix=qv@np.asarray([scope.vectors[d] for d in dids],dtype=np.float32).T
        del dense,qv
        ce=LocalCE(4,a.threads);ce.length_bucket=True
        if not a.fp32:
            from .v7_cpu_compare import quantize_linear
            ce.model,engine,count=quantize_linear(ce.model)
            ui.emit("V7_ROLE_RANK_INT8_READY",engine=engine,linear_layers=count)
        for i,q in enumerate(qids):
            prep,sets=prepared[q]
            ds=dict(zip(dids,map(float,matrix[i])))
            cached=CachedCE(ce)
            for mode in MODES:
                base,rr4,selected=rank_prepared(prep,scope.corpus,dids,scope.mapping,ds,lex,kiwi,cached,lr,eligible_docs=sets[mode])
                ranks[mode+"_RR4"][q]=rr4;ranks[mode+"_LR"][q]=selected
                counts[mode]["eligible"]+=len(sets[mode]);counts[mode]["ranked"]+=len(base)
                counts[mode]["selected"]+=len(selected)
            ui.emit("V7_ROLE_RANK_PROGRESS",done=i+1,total=len(qids),qid=q,unique_ce_pairs=len(cached.cache))
        ce_pairs=ce.pairs
    else:ce_pairs=0
    # All predictions are complete before accessing Gold. Failed preparation
    # remains in the role-only denominator; no-answer cases are not dropped.
    rows={r["qid"]:r for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    ui.need(set(cohort)<=set(rows),"GOLD_SCOPE")
    gold={q:set(rows[q]["relevant_doc_ids"]) for q in cohort}
    conf={q:set(rows[q].get("confusable_doc_ids",[])) for q in cohort}
    report=dict(schema="v7_role_rank_eval_v1",role_queries=len(queries),evaluated=len(cohort),
                prepared=len(prepared),skipped=dict(skipped),ce_pairs=ce_pairs,
                ce_precision="fp32" if a.fp32 else "int8",
                fixed=metrics(ranks,gold,conf),
                adaptive={k:variable_metrics(v,gold,conf) for k,v in ranks.items() if k.endswith("_LR")},
                candidate_counts={m:dict(c) for m,c in counts.items()},
                scope="role_only_development_candidate_ranking_not_full_gate",
                db_writes=False,external_calls=0,independent_test=False)
    out=ui.AUDIT/"e2e_runtime"/("role_rank_"+str(time.time_ns())+".json")
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(dict(report,ranks=ranks),f,ensure_ascii=False,indent=2)
    ui.emit("V7_ROLE_RANK_RESULT",**report)
    ui.emit("V7_ROLE_RANK_COMPLETE",private_report=str(out),db_writes=False,external_calls=0)

if __name__=="__main__":main()
