"""Compare existing and mention-bound evidence on historical A187 queries.
No RE/ER training or inference, CE, HCX, DB mutations, or new holdout.
Query detector is shared. Gold labels used only after candidate decisions.
"""
import argparse
from collections import Counter
import json
import os
import time
from types import SimpleNamespace

def self_test():
    from .v7_evidence_gate import prepare_packet
    p="<PERSON_"+"a"*32+">";q="<PERSON_"+"b"*32+">"
    phone="<PHONE_NUMBER_"+"c"*24+">";email="<EMAIL_"+"d"*24+">"
    name="가상민";doc="A"
    ev=SimpleNamespace(mentions={p:(doc,"same_group",name),q:(doc,"same_group",name)},
                       profiles={p:{"role":["customer"]},q:{"role":["staff"]}},
                       occurrences={(doc,"phone_number",4,8):(phone,(q,)),
                                    (doc,"email",12,16):(email,(p,))})
    views={doc:p+" 고객 | "+email+"\n"+q+" 직원 | "+phone}
    mp={phone:("phone_number","synthetic-phone"),email:("email","synthetic-email")}
    corpus=SimpleNamespace(index={phone:{doc},email:{doc}},regions={})
    manifest=[{"label":"phone_number","token":phone},{"label":"email","token":email}]
    def query(m,n,role=None,bound=False,allow=True):
        return prepare_packet(("","업무 기록",m,n,()),[doc],{doc},corpus,ev,views,mp,
            allow_unresolved_mentions=allow,role_filter=role,mention_bound=bound)
    assert query(manifest[:1],[name],"customer")["status"]=="LOCAL_CONTEXT_READY"
    assert query(manifest[:1],[name],"customer",True)["status"]!="LOCAL_CONTEXT_READY"
    x=query(manifest[:1],[name],"staff",True)
    assert x["status"]=="LOCAL_CONTEXT_READY" and x["documents"][0]["target_aliases"]==["[D1_P2]"]
    assert query(manifest,[name])["status"]=="LOCAL_CONTEXT_READY"
    assert query(manifest,[name],bound=True)["status"]!="LOCAL_CONTEXT_READY"
    assert query(manifest,[])["status"]=="LOCAL_CONTEXT_READY"
    assert query(manifest,[],bound=True)["status"]!="LOCAL_CONTEXT_READY"
    ev.occurrences[(doc,"email",12,16)]=(email,(q,))
    x=query(manifest,[name],"staff",True)
    assert x["status"]=="LOCAL_CONTEXT_READY" and x["documents"][0]["target_aliases"]==["[D1_P2]"]
    assert not x["identity_confirmed"] and not x["restore_authorized"]
    ev.occurrences[(doc,"email",12,16)]=(email,(p,q))
    assert query(manifest,[name],bound=True)["status"]!="LOCAL_CONTEXT_READY"
    print("V7_MENTION_BINDING_SELF_TEST_PASS",flush=True)

def score(pred,gold,allowed):
    c=Counter()
    for q,docs in pred.items():
        target=gold[q]&allowed;found=set(docs)
        c["queries"]+=1;c["target_docs"]+=len(target);c["returned_docs"]+=len(found)
        c["tp"]+=len(target&found);c["fp"]+=len(found-target);c["fn"]+=len(target-found)
        c["answerable"]+=bool(target);c["blocked_answerable"]+=bool(target and not found)
        c["complete"]+=bool(target and target<=found)
    return dict(c,precision=c["tp"]/c["returned_docs"] if c["returned_docs"] else None,
                recall=c["tp"]/c["target_docs"] if c["target_docs"] else None)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--threads",type=int,default=2)
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_ui_preview as ui
    from .business_admin import connection
    from .v7_acl_runtime import prepare_query,load_scope,synthetic_admin_enabled
    from .v7_conversation import person_request_scope,identity_sensitive
    from .v7_evidence_gate import prepare_packet
    ui.need(1<=a.threads<=8,"THREADS")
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
    detector=ui.load_detector(SimpleNamespace(threads=a.threads,model_dir=None))
    dids=sorted(scope.allowed);pred={"existing":{},"mention_bound":{}};states={k:Counter() for k in pred}
    skipped=Counter();changed=[];started=time.perf_counter()
    qs=ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl")
    for i,r in enumerate(qs,1):
        vals=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        ui.need(vals and len(set(vals))==1,"QUERY_FORMAT")
        q=r["qid"];text=vals[0].strip();allow=not identity_sensitive(text)
        status,prep=prepare_query(text,detector,scope,record_mode=allow)
        if prep is None:skipped["query_preparation_failed"]+=1;continue
        role,broad=person_request_scope([text],prep[3])
        nattrs=sum(e["label"]!="person" for e in prep[2])
        # The candidate changes only these two cases; do not evaluate unrelated ranking.
        if not ((role and prep[3]) or nattrs>1):
            skipped["unchanged_policy_scope"]+=1;continue
        packets={}
        for mode in pred:
            x=prepare_packet(prep,dids,scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping,
                  allow_unresolved_mentions=allow,role_filter=role,require_person_choice=broad,
                  mention_bound=mode=="mention_bound")
            ui.need(not any(x[k] for k in ("answer_authorized","restore_authorized",
                         "external_transfer_approved","identity_confirmed")),"PACKET_AUTHORITY")
            pred[mode][q]=[d["doc_id"] for d in x["documents"]];states[mode][x["status"]]+=1
            packets[mode]=x["status"]
        if pred["existing"][q]!=pred["mention_bound"][q] or len(set(packets.values()))>1:
            changed.append(dict(qid=q,status=packets,role=bool(role),attributes=nattrs,
                                existing=len(pred["existing"][q]),candidate=len(pred["mention_bound"][q])))
        if i%20==0:ui.emit("V7_MENTION_BINDING_PROGRESS",done=i,total=len(qs),compared=len(pred["existing"]))
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    ui.need(set(pred["existing"])<=set(gold),"GOLD_SCOPE")
    for x in changed:
        q=x["qid"];target=gold[q]&scope.allowed
        x.update(lost_gold=len(target&(set(pred["existing"][q])-set(pred["mention_bound"][q]))),
                 gained_gold=len(target&(set(pred["mention_bound"][q])-set(pred["existing"][q]))))
    report=dict(scope="historical_role_or_multiple_explicit_values_gate_only",
                total_queries=len(qs),compared=len(pred["existing"]),skipped=dict(skipped),
                metrics={k:score(v,gold,scope.allowed) for k,v in pred.items()},
                states={k:dict(v) for k,v in states.items()},changed=changed,
                seconds=round(time.perf_counter()-started,3),db_writes=False,
                external_calls=0,independent_test=False,serving_changed=False)
    ui.emit("V7_MENTION_BINDING_RESULT",**report)

if __name__=="__main__":main()
