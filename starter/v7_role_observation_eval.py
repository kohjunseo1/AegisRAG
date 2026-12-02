"""Read-only role observation audit: exact mention-local explicit role grammar.
Compare current gate and additional explicit observations; no group propagation,
no NER rerun per candidate, no CE/HCX/DB writes, no independent holdout.
"""
import argparse
from collections import Counter
import json
import os
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

ROLE_WORDS={"고객":"customer","회원":"customer","직원":"staff","임직원":"staff"}
WORDS="|".join(sorted(ROLE_WORDS,key=len,reverse=True))
LEFT=re.compile(r"(?<![가-힣A-Za-z0-9_])("+WORDS+r")(?:[ \t]+|[ \t]*[:：][ \t]*)$")
# Korean case particles must end at a boundary, not prefix of a new noun.
RIGHT=re.compile(r"^[ \t]+("+WORDS+r")(?:(?:님|께서|에게서|에게|한테|으로|의|이|가|은|는|을|를|과|와|께|도|만)(?=$|[ \t\r\n,.;:?!/|)])|(?=$|[ \t\r\n,.;:?!/|)]))")

def explicit_roles(text,a,b):
    if not 0<=a<b<=len(text):raise ValueError("BAD_MENTION")
    found=set()
    for pat,segment in ((LEFT,text[max(0,a-64):a]),(RIGHT,text[b:b+64])):
        m=pat.search(segment)
        if m:found.add(ROLE_WORDS[m.group(1)])
    return found

def augment(base,evidence,views):
    out={}
    for m,(roles,ranks) in base.items():
        doc=evidence.mentions[m][0];view=views[doc]
        direct=set()
        for hit in re.finditer(re.escape(m),view):
            direct.update(explicit_roles(view,hit.start(),hit.end()))
        # Do not overwrite observed conflict or convert a title disagreement
        # into proof of another role. Existing rank is retained as a rank only.
        combined=set(roles)|direct
        if ranks:combined.add("staff")
        out[m]=(combined if len(combined)==1 else set(),set(ranks))
    return out

def missing_reason(doc,name,role,infos,evidence,match):
    ms=[m for m,(d,g,n) in evidence.mentions.items() if d==doc and n==name]
    if not ms:return "no_exact_mention"
    vals=[infos[m] for m in ms if m in infos]
    if any(match(v,role) for v in vals):return "matching_role_but_gate_excluded"
    if any(not roles or (role not in ("staff","customer") and roles=={"staff"} and not ranks)
           for roles,ranks in vals):return "role_or_rank_unobserved"
    return "observed_nonmatching_role_or_rank"

def self_test():
    m="<PERSON_"+"a"*32+">"
    for prefix,suffix,expected in [
        ("직원 "," 업무",{"staff"}),(""," 직원의 기록",{"staff"}),
        ("고객: "," 접수",{"customer"}),("회원 "," 신청",{"customer"}),
        (""," 고객이 문의",{"customer"}),(""," 고객과 통화",{"customer"}),
        ("다른 직원과 "," 업무",set()),(""," 고객센터 문의",set()),
        ("직원\n"," 문의",set()),(""," 직원관리팀",set()),
        ("고객 "," 직원",{"staff","customer"})]:
        t=prefix+m+suffix
        assert explicit_roles(t,len(prefix),len(prefix)+len(m))==expected,(prefix,suffix)
    ev=SimpleNamespace(mentions={m:("D","g","x")})
    assert augment({m:(set(),set())},ev,{"D":"직원 "+m})[m][0]=={"staff"}
    assert augment({m:({"customer"},set())},ev,{"D":"직원 "+m})[m][0]==set()
    print("V7_ROLE_OBSERVATION_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--threads",type=int,default=2)
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_ui_preview as ui
    from . import v7_evidence_gate as G
    from .business_admin import connection
    from .v7_acl_runtime import prepare_query,load_scope,synthetic_admin_enabled
    from .v7_conversation import person_request_scope,identity_sensitive
    from .v7_mention_binding_eval import score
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
    modes=("existing","explicit_role")
    pred={k:{} for k in modes};states={k:Counter() for k in modes}
    observations=Counter();skipped=Counter();audit={};started=time.perf_counter()
    dids=sorted(scope.allowed);original=G.mention_roles
    for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl"):
        vals=[r[k] for k in ("query","question","text") if isinstance(r.get(k),str)]
        ui.need(vals and len(set(vals))==1,"QUERY_FORMAT")
        q=r["qid"];text=vals[0].strip();allow=not identity_sensitive(text)
        _,prep=prepare_query(text,detector,scope,record_mode=allow)
        if prep is None:skipped["preparation_failed"]+=1;continue
        role,broad=person_request_scope([text],prep[3])
        if len(prep[3])!=1 or not role or prep[4] or any(e["label"]!="person" for e in prep[2]):
            skipped["outside_single_name_role_only"]+=1;continue
        name=prep[3][0]
        old=original(scope.evidence,scope.views,scope.allowed,name)
        new=augment(old,scope.evidence,scope.views)
        for m,(roles,ranks) in old.items():
            observations["mention_query_observations"]+=1
            observations["newly_observed_role"]+=bool(not roles and new[m][0])
            observations["conflict_to_unknown"]+=bool(roles and not new[m][0])
        for mode,info in zip(modes,(old,new)):
            with patch.object(G,"mention_roles",lambda *args:info):
                packet=G.prepare_packet(prep,dids,scope.allowed,scope.corpus,scope.evidence,scope.views,scope.mapping,
                       allow_unresolved_mentions=allow,role_filter=role,require_person_choice=broad)
            ui.need(not any(packet[k] for k in ("answer_authorized","restore_authorized","external_transfer_approved","identity_confirmed")),"AUTHORITY")
            pred[mode][q]=[d["doc_id"] for d in packet["documents"]]
            states[mode][packet["status"]]+=1
        audit[q]=(name,role,old,new)
    # Gold after all predictions.
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    missing={m:Counter() for m in modes};changed=[]
    for q,(name,role,old,new) in audit.items():
        target=gold[q]&scope.allowed
        for mode,info in zip(modes,(old,new)):
            for doc in target-set(pred[mode][q]):
                missing[mode][missing_reason(doc,name,role,info,scope.evidence,G.role_matches)]+=1
        if set(pred["existing"][q])!=set(pred["explicit_role"][q]):
            lost=set(pred["existing"][q])-set(pred["explicit_role"][q])
            gained=set(pred["explicit_role"][q])-set(pred["existing"][q])
            changed.append(dict(qid=q,lost_gold=len(lost&target),gained_gold=len(gained&target),
                                lost_other=len(lost-target),gained_other=len(gained-target)))
    ui.emit("V7_ROLE_OBSERVATION_RESULT",metrics={m:score(pred[m],gold,scope.allowed) for m in modes},
            states={m:dict(states[m]) for m in modes},missing_gold_reasons={m:dict(missing[m]) for m in modes},
            observations=dict(observations),changed=changed,skipped=dict(skipped),
            scope="historical_single_name_role_only; document_relevance_proxy_not_role_gold",
            seconds=round(time.perf_counter()-started,3),db_writes=False,external_calls=0,serving_changed=False)

if __name__=="__main__":main()
