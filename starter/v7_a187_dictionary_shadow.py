"""Shadow replay of stored and improved A187 dictionary through real rank_scope.
Read-only isolated synthetic admin scope; no HCX, restoration, or DB writes.
Candidate groups and ownership never become confirmed PIDs. No query Gold until
all predictions are fixed. Reuses query preparation, Dense and CE across modes.
"""
import argparse
from collections import Counter,defaultdict
from copy import copy
import json
import os
from pathlib import Path
import time

def need(ok,code):
    if not ok:raise RuntimeError(code)

def build_shadow(base,rows,key,ready,candidate):
    from .v7_ingestion_stage import scope as hscope
    from .s2_pseudonymizer import make_hmac_token
    from .v7_retrieval_evidence import Evidence
    from .v7_reer_eval import validate
    from .v7_acl_runtime import ScopedCorpus
    need(set(ready)==base.allowed,"SHADOW_SCOPE")
    mentions={};attrs={}
    for d,text,es in rows:
        for e in es:
            l,a,b=e["label"],e["start"],e["end"]
            tok,norm=make_hmac_token(key,l,text[a:b])
            if l=="person":
                m=(d,a,b);mt="<PERSON_"+hscope(key,"mention",[d,ready[d],a,b])+">"
                need(mt in base.evidence.mentions and base.evidence.mentions[mt][0]==d and
                     base.evidence.mentions[mt][2]==norm and base.mapping.get(tok)==(l,norm),"MENTION_DRIFT")
                mentions[m]=(mt,tok)
            else:attrs[d,l,a,b]=(l,tok)
    need({x[0] for x in mentions.values()}==set(base.evidence.mentions),"MENTION_COVERAGE")
    gs=[set(map(tuple,g)) for g in candidate["groups"]]
    links={tuple(x["occurrence"]):tuple(map(tuple,x["mentions"])) for x in candidate["links"]}
    need(len(links)==len(candidate["links"]),"LINK_DUPLICATE")
    for x in candidate["links"]:
        v=tuple(x["occurrence"])
        need(x["status"]=="PROVISIONAL" and attrs.get(v)==(v[1],x["value_token"])
             and base.mapping.get(x["value_token"],(None,))[0]==v[1],"LINK_DRIFT")
    validate(gs,links,set(mentions),attrs)
    membership={m:"shadow_"+str(i) for i,g in enumerate(gs) for m in g}
    evidence_rows=[];by=defaultdict(list)
    for v,ms in links.items():
        need(len({membership[m] for m in ms})==1,"CROSS_GROUP_OWNER")
        d,l,a,b=v
        e=dict(doc_id=d,label=l,start=a,end=b,value_token=attrs[v][1],
               owner_mention_candidates=[mentions[m][0] for m in ms],
               status="PROVISIONAL",restore_authorized=False)
        for m in ms:by[m].append(e)
    for m,(mt,nt) in mentions.items():
        d=m[0];p=base.evidence.profiles.get(mt,{})
        ev=dict(ownership=by[m],profile_observation=dict(
            {k:list(v) for k,v in p.items()},status="PROVISIONAL"))
        evidence_rows.append((d,mt,membership[m],nt,ev))
    # Evidence's orphan count contract: unresolved attrs and multi-mention
    # ownership rows are represented without a mention, as in stored staging.
    for v in attrs:
        if v not in links or len(links[v])>1:
            evidence_rows.append((v[0],None,None,None,{}))
    evidence=Evidence(evidence_rows,base.mapping,base.allowed)
    need(set(evidence.mentions)==set(base.evidence.mentions) and len(evidence.occurrences)==len(links),"SHADOW_EVIDENCE")
    corpus=copy(base.corpus);corpus.groups=defaultdict(set);corpus.namegroups=defaultdict(set)
    for d,g,n in evidence.mentions.values():
        corpus.groups[g].add(d);corpus.namegroups[d,n].add(g)
    return ScopedCorpus(base.allowed,corpus,evidence,base.mapping,base.vectors,base.views)

class CachedDense:
    def __init__(self,base):self.base=base;self.cache={}
    def encode(self,texts,kind):
        import numpy as np
        missing=list(dict.fromkeys(t for t in texts if (kind,t) not in self.cache))
        if missing:self.cache.update(((kind,t),v) for t,v in zip(missing,self.base.encode(missing,kind)))
        return np.stack([self.cache[kind,t] for t in texts])

def score(pred,gold,conf,scope):
    from .v7_adaptive_relevance import variable_metrics
    from .v7_db_retrieval import metrics
    relevant={q:gold[q]&scope for q in pred}
    # Full-scope and READY-only results reported separately. Standard rank
    # metrics are evaluated only on nonempty gold cohorts.
    ranks={q:v for q,v in pred.items() if relevant[q]}
    rel={q:relevant[q] for q in ranks}
    cf={q:conf.get(q,set())&scope for q in ranks}
    if not ranks:return dict(queries=0)
    return dict(adaptive=variable_metrics(ranks,rel,cf),fixed=metrics({"rank":ranks},rel,cf),
                nonanswerable_queries=len(pred)-len(ranks))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",type=Path,required=True)
    p.add_argument("--threads",type=int,default=2)
    p.add_argument("--batch",type=int,default=4)
    p.add_argument("--gate-only",action="store_true")
    a=p.parse_args()
    from . import v7_ui_preview as ui
    from .business_admin import connection
    from .v7_acl_runtime import load_scope,prepare_query,rank_scope,synthetic_admin_enabled
    from .v7_evidence_gate import prepare_packet
    from .v7_conversation import person_request_scope,identity_sensitive,known_subjects
    from .v7_reer_bridge import read_detected
    from . import v7_reer_eval as E
    from .v7_db_retrieval import Dense,LocalCE
    from .v7_role_rank_eval import CachedCE
    from .v7_relevance_runtime import load
    from kiwipiepy import Kiwi
    need(1<=a.threads<=8 and a.batch>0 and a.bundle.resolve().is_relative_to(ui.AUDIT.resolve()),"ARGUMENTS")
    os.environ.update(AEGIS_V7_SYNTHETIC_UI="1",AEGIS_V7_ADMIN_PREVIEW="1",AEGIS_V7_E2E_RECALL="0",
        HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    ui.preflight();source=ui.source_hashes()
    with connection() as c:
        admin=c.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
            FROM auth.user_info u JOIN auth.role_info r USING(role_code)
            WHERE u.login_id='businessadmin'""").fetchone()
    need(admin and synthetic_admin_enabled(admin),"ADMIN_SCOPE")
    base=load_scope(admin,set(source),synthetic_admin=True)
    need(base is not None,"EMPTY_SCOPE")
    docs=E.EVAL/"holdout_labeled.jsonl";need(E.sha(docs)==E.DOC_SHA,"SOURCE_HASH")
    rows,key,ready=read_detected(docs)
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready
         and all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE")
    shadow=build_shadow(base,rows,key,ready,bundle["candidates"]["rank_guard_holder"])
    # Ensure the stored baseline did not change since the candidate comparison.
    stored=build_shadow(base,rows,key,ready,bundle["candidates"]["stored_current"])
    from .v7_reer_eval import pairs
    def group_sets(ev):
        g=defaultdict(set)
        for m,(d,i,n) in ev.mentions.items():g[i].add(m)
        return {frozenset(v) for v in g.values()}
    need(group_sets(stored.evidence)==group_sets(base.evidence) and stored.evidence.occurrences==base.evidence.occurrences,"BASELINE_DRIFT")
    modes={"stored_current":base,"rank_guard_holder":shadow}
    from types import SimpleNamespace
    detector=ui.load_detector(SimpleNamespace(threads=a.threads,model_dir=None))
    if not a.gate_only:
        dense=CachedDense(Dense(a.batch,a.threads));raw_ce=LocalCE(a.batch,a.threads)
        raw_ce.length_bucket=True
        from .v7_cpu_compare import quantize_linear
        raw_ce.model,engine,count=quantize_linear(raw_ce.model)
        ui.emit("V7_DICTIONARY_SHADOW_INT8",engine=engine,linear_layers=count)
        kiwi=Kiwi(num_workers=1);lr=load(ui.AUDIT/"e2e_runtime/relevance_lr_v1.json")
    predictions={m:{} for m in modes};eligible={m:{} for m in modes};states={m:Counter() for m in modes}
    ranks={m:{} for m in modes};changes=[];started=time.perf_counter()
    known={n for d,g,n in base.evidence.mentions.values()}
    qs=E.jsonl(E.EVAL/"holdout_retrieval_queries.jsonl")
    need(len(qs)==88 and len({r["qid"] for r in qs})==88,"QUERY_SCOPE")
    for i,r in enumerate(qs,1):
        q=r["qid"];vals=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        need(vals and len(set(vals))==1,"QUERY_FORMAT");text=vals[0].strip()
        allow=not identity_sensitive(text)
        status,prep=prepare_query(text,detector,base,record_mode=allow)
        if prep is not None and not known_subjects(text,known)<=set(prep[3]):prep=None
        ce=CachedCE(raw_ce) if not a.gate_only else None
        for mode,s in modes.items():
            if prep is None:
                eligible[mode][q]=[];predictions[mode][q]=[];ranks[mode][q]=[]
                states[mode]["QUERY_NOT_READY"]+=1;continue
            role,broad=person_request_scope([text],prep[3])
            opts=dict(allow_unresolved_mentions=allow,role_filter=role,require_person_choice=broad)
            early=prepare_packet(prep,sorted(s.allowed),s.allowed,s.corpus,s.evidence,s.views,s.mapping,**opts)
            eligible[mode][q]=[d["doc_id"] for d in early["documents"]]
            if a.gate_only:packet=early
            else:
                _,packet=rank_scope(text,s,detector=detector,dense=dense,ce=ce,kiwi=kiwi,lr=lr,
                    gate_prune=True,prepared_override=(status,prep),**opts)
            need(packet is not None and not any(packet[k] for k in ("identity_confirmed","restore_authorized",
                "answer_authorized","external_transfer_approved")),"PACKET_AUTHORITY")
            ids=[d["doc_id"] for d in packet["documents"]]
            need(len(ids)==len(set(ids)) and set(ids)<=s.allowed,"RESULT_SCOPE")
            predictions[mode][q]=ids;states[mode][packet["status"]]+=1
            ranks[mode][q]=packet.get("retrieval_diagnostics",{}).get("rr4_ids",ids)
        if predictions["stored_current"][q]!=predictions["rank_guard_holder"][q] or eligible["stored_current"][q]!=eligible["rank_guard_holder"][q]:
            changes.append(q)
        if i%10==0 or i==len(qs):ui.emit("V7_DICTIONARY_SHADOW_PROGRESS",done=i,total=len(qs))
    # Gold only after every mode's predictions have been frozen.
    gg=E.jsonl(E.EVAL/"holdout_retrieval_queries_gold.jsonl")
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in gg}
    conf={r["qid"]:set(r.get("confusable_doc_ids",[])) for r in gg}
    need(set(gold)=={r["qid"] for r in qs},"GOLD_SCOPE")
    report=dict(scope="A187_synthetic_admin_single_turn_shadow_not_answer_eval",gate_only=a.gate_only,
        documents=len(ready),queries=len(qs),metrics={m:dict(
            eligibility_ready=score(eligible[m],gold,conf,set(ready)),
            final_ready=score(predictions[m],gold,conf,set(ready)),
            final_full=score(predictions[m],gold,conf,set(source)),
            rr4_ready=score(ranks[m],gold,conf,set(ready))) for m in modes},
        states={m:dict(v) for m,v in states.items()},
        changes=[dict(qid=q,old_count=len(predictions["stored_current"][q]),new_count=len(predictions["rank_guard_holder"][q]),
          gained_gold=len((set(predictions["rank_guard_holder"][q])-set(predictions["stored_current"][q]))&gold[q]),
          lost_gold=len((set(predictions["stored_current"][q])-set(predictions["rank_guard_holder"][q]))&gold[q])) for q in changes],
        seconds=round(time.perf_counter()-started,3),ce_pairs=0 if a.gate_only else raw_ce.pairs,
        db_writes=False,external_calls=0,serving_changed=False,independent_test=False)
    out=ui.AUDIT/"e2e_runtime"/("dictionary_shadow_"+str(time.time_ns())+".json")
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(dict(report,predictions=predictions,eligible=eligible,ranks=ranks),f,ensure_ascii=False)
    ui.emit("V7_A187_DICTIONARY_SHADOW_RESULT",**report,private_report=str(out))

if __name__=="__main__":main()
