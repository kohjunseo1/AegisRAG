"""Replay cached role ranking with separate local-only uncertain record candidates.
No detector, embedding, CE, HCX, model training, DB writes or serving changes.
Document relevance is not role accuracy or identity confirmation.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import time

def partition(selected, observed, strict_docs, role):
    """Separate role-supported strict evidence from unresolved local candidates.
    A candidate carries document ID only; never a quote, role claim, or PII.
    Do not treat a different title alone as a permanent identity conflict.
    """
    if not set(strict_docs)<=set(selected):raise ValueError("STRICT_SCOPE")
    supported=[];unknown=[];excluded=[]
    for d in selected:
        vals=observed.get(d,[])
        if d in strict_docs:
            supported.append(d);continue
        if not vals:
            excluded.append(d);continue
        opposite={"staff"} if role=="customer" else {"customer"}
        # Unknown role OR a missing requested rank is uncertainty, not a
        # positive role observation. Mixed-name evidence stays local-only.
        if any(not roles or (role not in ("staff","customer") and roles=={"staff"} and not ranks)
               for roles,ranks in vals):
            unknown.append(d);continue
        if any(roles==opposite for roles,ranks in vals) and all(roles==opposite for roles,ranks in vals):
            excluded.append(d);continue
        # A known but nonmatching rank or a strict-gate failure is not
        # silently downgraded to unknown. Preserve the existing rejection.
        excluded.append(d)
    return supported,unknown,excluded

def self_test():
    ob={"A":[({"customer"},set())],"B":[(set(),set())],
        "C":[({"staff"},{"과장"})],"D":[({"staff"},set())],
        "E":[({"customer"},set()),(set(),set())]}
    assert partition(["A","B","C","E","F"],ob,["A"],"customer")==(["A"],["B","E"],["C","F"])
    assert partition(["A","B","C","D"],ob,["C"],"과장")==(["C"],["B","D"],["A"])
    assert partition(["A"],ob,[],"customer")==([],[],["A"])
    try:partition(["A"],ob,["B"],"customer")
    except ValueError:pass
    else:raise AssertionError("SCOPE")
    print("V7_ROLE_EVIDENCE_REPLAY_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--report",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/role_rank_1796207875161615000.json")
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_ui_preview as ui
    from .business_admin import connection
    from .v7_acl_runtime import load_scope,synthetic_admin_enabled
    from .v7_conversation import known_subjects,person_request_scope,identity_sensitive
    from .v7_evidence_gate import mention_roles,prepare_packet
    from .v7_identity_policy_eval import role_sets
    from .v7_mention_binding_eval import score
    from collections import defaultdict
    root=ui.AUDIT.resolve()
    ui.need(a.report.resolve().is_relative_to(root) and a.report.is_file(),"PRIVATE_REPORT_REQUIRED")
    report=json.loads(a.report.read_text())
    ui.need(report["schema"]=="v7_role_rank_eval_v1" and report["prepared"]==report["evaluated"]
            and report["db_writes"] is False and report["external_calls"]==0,"CACHE_CONTRACT")
    ranks=report["ranks"];cohort=set(ranks["compatible_role_LR"])
    ui.need(len(cohort)==report["evaluated"] and all(set(v)==cohort for v in ranks.values()),"CACHE_COHORT")
    os.environ.update(AEGIS_V7_SYNTHETIC_UI="1",AEGIS_V7_ADMIN_PREVIEW="1")
    ui.preflight();source=ui.source_hashes()
    with connection() as c:
        admin=c.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
            FROM auth.user_info u JOIN auth.role_info r USING(role_code)
            WHERE u.login_id='businessadmin'""").fetchone()
    ui.need(admin and synthetic_admin_enabled(admin),"ADMIN_PREVIEW_ACCOUNT_NOT_READY")
    scope=load_scope(admin,set(source),synthetic_admin=True)
    ui.need(scope is not None,"ADMIN_SCOPE_EMPTY")
    known={n for d,g,n in scope.evidence.mentions.values() if d in scope.allowed}
    modes=("hard_role_LR","compatible_role_LR","compatible_role_RR4")
    preds={m:{"strict":{},"local_unknown":{},"combined_local_listing":{}} for m in modes}
    statuses={m:Counter() for m in modes};counts=Counter()
    started=time.perf_counter()
    for row in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl"):
        q=row["qid"]
        if q not in cohort:continue
        vals=[row[k] for k in ("query","question","text") if isinstance(row.get(k),str)]
        ui.need(vals and len(set(vals))==1,"QUERY_FORMAT")
        text=vals[0].strip();names=known_subjects(text,known)
        ui.need(len(names)==1,"CACHE_NAME_DRIFT")
        name=next(iter(names));role,broad=person_request_scope([text],[name])
        ui.need(bool(role),"CACHE_ROLE_DRIFT")
        infos=mention_roles(scope.evidence,scope.views,scope.allowed,name)
        by_doc=defaultdict(list)
        for m,v in infos.items():by_doc[scope.evidence.mentions[m][0]].append(v)
        eligible=role_sets([(d,r,rs) for d,vs in by_doc.items() for r,rs in vs],role)
        # Cohort was previously prepared and audited as role-only. No raw
        # question is sent to the packet; this is a local eligibility replay.
        prep=("","검색인물1 관련 업무 기록",[],[name],())
        allow=not identity_sensitive(text)
        for mode in modes:
            ids=list(ranks[mode][q])
            if mode.endswith("_RR4"):ids=ids[:5]
            key="hard_role" if mode.startswith("hard") else "compatible_role"
            ui.need(len(ids)==len(set(ids)) and set(ids)<=scope.allowed and set(ids)<=eligible[key],"CACHE_SCOPE_DRIFT")
            packet=prepare_packet(prep,ids,scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping,
                allow_unresolved_mentions=allow,role_filter=role,require_person_choice=broad)
            ui.need(not any(packet[k] for k in ("identity_confirmed","restore_authorized","answer_authorized","external_transfer_approved")),"AUTHORITY")
            strict=[d["doc_id"] for d in packet["documents"]]
            supported,unknown,excluded=partition(ids,by_doc,strict,role)
            # Only ordinary document searches can offer uncertain records.
            # Profile/private requests or other clarification reasons remain blocked.
            if not allow or broad or packet["status"] not in ("LOCAL_CONTEXT_READY","CLARIFY_ROLE_NOT_FOUND","NO_LOCAL_CONDITION_EVIDENCE"):
                unknown=[]
            preds[mode]["strict"][q]=supported
            preds[mode]["local_unknown"][q]=unknown
            preds[mode]["combined_local_listing"][q]=[d for d in ids if d in supported or d in unknown]
            statuses[mode][packet["status"]]+=1
            counts[mode+"_unknown_only_queries"]+=bool(unknown and not supported)
    ui.need(all(set(v)==cohort for m in preds.values() for v in m.values()),"QUERY_COVERAGE")
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    metrics={m:{k:score(v,gold,scope.allowed) for k,v in z.items()} for m,z in preds.items()}
    result=dict(scope="cached_role_rank_final_gate_and_local_unverified_listing_only",
        queries=len(cohort),metrics=metrics,states={k:dict(v) for k,v in statuses.items()},
        counts=dict(counts),seconds=round(time.perf_counter()-started,3),
        model_forward_calls=0,external_calls=0,db_writes=False,serving_changed=False,
        uncertain_records_authorize_answer=False,uncertain_records_authorize_restore=False,
        independent_test=False)
    ui.emit("V7_ROLE_EVIDENCE_REPLAY_RESULT",**result)

if __name__=="__main__":main()
