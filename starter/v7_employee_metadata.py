"""Infer employee/owner metadata candidates from local V7 evidence.
No identity confirmation, ACL grant, Gold annotations, external calls or DB writes.
Existing team tables remain the authority for approved metadata.
"""
import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from .v7_acl_runtime import target_guard, need, emit

POLICY="explicit_owner_profile_v1"
OWNER=re.compile(r"(?:^|[\n;|])\s*(?:문서\s*담당자|담당(?:자|\s*직원)?|처리\s*담당(?:자)?|작성자|응대\s*직원)\s*[:：]\s*(?:[가-힣A-Za-z0-9]+(?:팀|부|실|센터|본부)[ \t]+)?$")
# Direct local role evidence is required, not proximity to an arbitrary name.
# The generic staff/cust profile itself is reused, not a new classifier.

def singleton(xs):
    return next(iter(xs)) if len(xs)==1 else None

def plan(raw,rows,key):
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    from .v7_ingestion_stage import scope
    groups=defaultdict(list);docs=defaultdict(list)
    for d,a,b,t,mt,g,rev,ev in rows:
        text=raw[d]
        need(rev==hashlib.sha256(text.encode()).hexdigest(),"SOURCE_DRIFT")
        need(0<=a<b<=len(text) and make_hmac_token(key,"person",text[a:b])[0]==t
             and mt=="<PERSON_"+scope(key,"mention",[d,rev,a,b])+">","MENTION_DRIFT")
        need(isinstance(g,str) and g and isinstance(ev,dict),"GROUP_EVIDENCE")
        p=profile(text,a,b)
        saved=ev.get("profile_observation")
        need(isinstance(saved,dict) and saved.get("policy")=="EPR18E6_adjacent_v1"
             and all(saved.get(k)==p[k] for k in ("role","org","rank")),"PROFILE_DRIFT")
        x=dict(doc_id=d,mention_token=mt,name_token=t,group=g,role=p["role"],
               org=p["org"],rank=p["rank"],explicit_owner=bool(OWNER.search(text[max(0,a-100):a])))
        groups[g].append(x);docs[d].append(x)
    employees={};stats=Counter()
    for g,ms in groups.items():
        roles={r for m in ms for r in m["role"]}
        names={m["name_token"] for m in ms}
        orgs={v for m in ms for v in m["org"]}
        ranks={v for m in ms for v in m["rank"]}
        if roles!={"staff"}:stats["group_role_unresolved_or_customer"]+=1;continue
        if len(names)!=1 or len(orgs)!=1 or len(ranks)!=1:
            stats["group_profile_missing_or_conflicting"]+=1;continue
        # Require team and rank observed together on an explicit staff mention.
        # Independent observations in a possibly mixed group are insufficient.
        witnesses=[m for m in ms if m["role"]==["staff"] and m["org"] and m["rank"]]
        if not witnesses:stats["group_no_joint_profile"]+=1;continue
        eid="E-V7-"+scope(key,"employee_candidate",[g])[:20]
        org=singleton(orgs);rank=singleton(ranks)
        tid="T-V7-"+scope(key,"team_candidate",[org])[:20]
        employees[g]=dict(employee_id=eid,team_id=tid,team_name=org,position_code=rank,
                          candidate_group_id=g,name_token=singleton(names),
                          verification_status="PENDING",witness_count=len(witnesses))
    metadata=[]
    for d in sorted(raw):
        ms=docs[d];gset={m["group"] for m in ms if m["explicit_owner"]}
        e=employees.get(singleton(gset))
        if len(gset)!=1:
            reason="NO_EXPLICIT_OWNER" if not gset else "MULTIPLE_EXPLICIT_OWNERS"
        elif not e:reason="OWNER_PROFILE_UNRESOLVED"
        else:
            # Require the actual designated mention to be staff, and a
            # direct local organization observation matching its candidate.
            owners=[m for m in ms if m["explicit_owner"]]
            if not all(m["role"]==["staff"] and m["org"]==[e["team_name"]]
                       and (not m["rank"] or m["rank"]==[e["position_code"]]) for m in owners):
                reason="OWNER_LOCAL_PROFILE_UNRESOLVED"
            else:reason="DIRECT_OWNER_PROFILE_CANDIDATE"
        stats[reason]+=1
        metadata.append(dict(document_id=d,owner_employee_id=e["employee_id"] if reason=="DIRECT_OWNER_PROFILE_CANDIDATE" else None,
                     team_id=e["team_id"] if reason=="DIRECT_OWNER_PROFILE_CANDIDATE" else None,
                     metadata_status="PENDING",reason=reason))
    stats["candidate_employees"]=len(employees)
    stats["candidate_teams"]=len({e["team_id"] for e in employees.values()})
    stats["documents"]=len(raw)
    stats["candidate_owner_documents"]=sum(m["owner_employee_id"] is not None for m in metadata)
    return dict(schema="v7_employee_metadata_candidates_v1",policy=POLICY,employees=list(employees.values()),
                documents=metadata,stats=dict(stats),acl_granted=False,db_writes=False,
                identity_confirmed=False,external_calls=False)

def self_test():
    assert OWNER.search("제목\n담당자: ")
    assert OWNER.search("작성자: 리스크관리팀 ")
    assert not OWNER.search("고객명: ")
    assert not OWNER.search("담당자가 확인한 고객 ")
    assert singleton({"a","b"}) is None
    print("V7_EMPLOYEE_METADATA_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--documents",type=Path,default=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--out",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/employee_metadata_v1.json")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    import psycopg
    from . import config
    from .v7_answer_replay import save
    os.umask(0o077)
    need(a.out.resolve().is_relative_to((Path.home()/"aegis_private_audit").resolve()) and not a.out.exists(),"PRIVATE_OUTPUT_PATH")
    env=target_guard();key=bytes.fromhex(config.HMAC_KEY)
    raw={}
    for line in a.documents.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        r=json.loads(line);d=str(r["id"]);need(d not in raw,"DUP_DOC");raw[d]=r["text"]
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
            user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        need(cur.fetchall()==[("BUILDING",)],"VERSION_GUARD")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        ready=dict(cur.fetchall())
        need(bool(ready) and all(d in raw and hashlib.sha256(raw[d].encode()).hexdigest()==h for d,h in ready.items()),"SOURCE_DRIFT")
        cur.execute("SELECT m.doc_id,m.start_offset,m.end_offset,m.name_token,m.mention_token,m.candidate_group_id,m.source_hash,m.evidence "
                    "FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id "
                    "WHERE d.privacy_status='READY' AND m.mention_token IS NOT NULL ORDER BY m.doc_id,m.start_offset")
        rows=cur.fetchall()
    result=plan({d:raw[d] for d in ready},rows,key)
    save(a.out,result)
    emit("V7_EMPLOYEE_METADATA_COMPLETE",**result["stats"],acl_granted=False,db_writes=False,external_calls=False)

if __name__=="__main__":
    try:main()
    except Exception as e:
        emit("V7_EMPLOYEE_METADATA_FAILED",error=type(e).__name__,
             reason=str(e) if type(e) is RuntimeError and re.fullmatch("[A-Z0-9_]+",str(e)) else getattr(e,"sqlstate",None))
        raise SystemExit(1) from None
