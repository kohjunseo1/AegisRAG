"""Apply evaluated RE/ER candidate partition to isolated BUILDING DB.
No confirmed PID, ownership approval, egress or embedding change.
The current release intentionally requires exact ownership parity.
"""
import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from .v7_ingestion_stage import LABEL_COL, scope
from .v7_ranking import suffix

POLICY = "g_0.35_rank_holder"
META = "reer_candidate_v1"
ANCHORS = {"resident_registration_number", "phone_number", "email",
           "account_number", "card_number"}


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def emit(tag, **kw):
    print(tag, json.dumps(kw, ensure_ascii=False, sort_keys=True), flush=True)


def plan(candidate, ready, rows, key, digest):
    require(candidate.get("schema") == "v7_reer_candidate_v1"
            and candidate.get("policy") == POLICY
            and candidate.get("scope") == "READY_DETECTED_DEVELOPMENT"
            and candidate.get("document_hashes") == ready
            and all(candidate.get(k) is False for k in
                    ("db_writes", "restore_authorized", "external_transfer_approved")),
            "CANDIDATE_PROVENANCE")
    mentions = {}
    by_token = {}
    old_links = {}
    old_values = {}
    origins = {}
    for mid, doc, a, b, mt, name, old, ev, rev, pid, state, by in rows:
        require(doc in ready and rev == ready[doc] and isinstance(ev, dict)
                and pid is None and state == "held" and by == "auto", "UNSAFE_MENTION_STATE")
        m = (doc,a,b)
        require(type(a) is int and type(b) is int and 0 <= a < b
                and mt == "<PERSON_" + scope(key,"mention",[doc,rev,a,b]) + ">"
                and name and old and m not in mentions and mt not in by_token,
                "MENTION_INTEGRITY")
        mentions[m] = (mid,mt,old,ev)
        by_token[mt] = m
        saved = ev.get(META)
        if saved is not None:
            require(isinstance(saved,dict) and saved.get("artifact_sha256") == digest
                    and saved.get("policy") == POLICY and saved.get("status") == "PROVISIONAL"
                    and saved.get("restore_authorized") is False
                    and saved.get("external_transfer_approved") is False
                    and saved.get("previous_group"), "PREVIOUS_APPLY_CONFLICT")
        origins[m] = saved["previous_group"] if saved else old
    for m,(_,mt,_,ev) in mentions.items():
        for e in ev.get("ownership",[]):
            v = (e["doc_id"],e["label"],e["start"],e["end"])
            ts = e["owner_mention_candidates"]
            require(v[0] == m[0] and v[1] in LABEL_COL and v[1] != "person"
                    and mt in ts and len(ts) == len(set(ts))
                    and all(t in by_token and by_token[t][0] == m[0] for t in ts)
                    and e["status"] == "PROVISIONAL" and e["restore_authorized"] is False,
                    "OLD_OWNER_SCOPE")
            ms = frozenset(by_token[t] for t in ts)
            require(old_links.setdefault(v,ms) == ms
                    and old_values.setdefault(v,e["value_token"]) == e["value_token"],
                    "OLD_OWNER_CONFLICT")
    groups = candidate["groups"]
    flat = [tuple(m) for g in groups for m in g]
    require(all(groups) and len(flat) == len(set(flat))
            and set(flat) == set(mentions),"PARTITION_DRIFT")
    new_groups = {}
    for g in groups:
        ms = [tuple(m) for m in g]
        gid = scope(key,"candidate_group",sorted(mentions[m][1] for m in ms))
        for m in ms:
            new_groups[m] = gid
    new_links = {}
    for x in candidate["links"]:
        v = tuple(x["occurrence"])
        ms = [tuple(m) for m in x["mentions"]]
        require(v not in new_links and ms and len(ms) == len(set(ms))
                and all(m in mentions and m[0] == v[0] for m in ms)
                and x["status"] == "PROVISIONAL"
                and old_values.get(v) == x["value_token"],"NEW_OWNER_SCOPE")
        require(len({new_groups[m] for m in ms}) == 1,"CROSS_GROUP_OWNER")
        new_links[v] = frozenset(ms)
    require(new_links == old_links,"OWNERSHIP_CHANGED_REQUIRES_SEPARATE_MIGRATION")
    updates = []
    for m,(mid,_,old,ev) in mentions.items():
        meta = dict(policy=POLICY,artifact_sha256=digest,previous_group=origins[m],
                    status="PROVISIONAL",restore_authorized=False,
                    external_transfer_approved=False)
        newev = dict(ev,**{META:meta})
        if new_groups[m] != old or newev != ev:
            updates.append((mid,new_groups[m],newev))
    return updates, new_groups, dict(mentions=len(mentions), previous_groups=len(set(origins.values())),
        current_groups=len({r[6] for r in rows}), candidate_groups=len(set(new_groups.values())),
        ownership_occurrences=len(old_links), group_membership_changes=sum(mentions[m][2]!=g for m,g in new_groups.items()),
        rows_to_update=len(updates), confirmed_pids=0, restore_authorized=False)


def decide_candidate(evidence, prepared, selected, allowed):
    """Shadow-only query candidate policy; never authorizes answers/restoration.
    Does not modify CE/LR scores or retrieve outside allowed scope.
    """
    _,_,manifest,names,_ = prepared
    require(set(selected) <= allowed,"RANK_SCOPE")
    names = tuple(dict.fromkeys(names))
    attrs = {(e["label"],e["token"]) for e in manifest if e["label"] in ANCHORS}
    if not names:
        return "NO_NAMED_TARGET", list(selected)
    if len(names) != 1:
        return "MULTIPLE_TARGETS_REVIEW", []
    n = names[0]
    matches = {g for d,g,name in evidence.mentions.values()
               if d in allowed and (name == n or suffix(name,n))}
    if not matches:
        return "NAME_NOT_FOUND", []
    # Explicit identifiers are useful only if direct ownership evidence agrees.
    # A shared anchor cannot silently settle an ambiguous name.
    if attrs:
        for label,value in attrs:
            hits = set()
            for (doc,l,_,_),(v,owners) in evidence.occurrences.items():
                if doc in allowed and (l,v)==(label,value):
                    gs = {evidence.mentions[m][1] for m in owners}
                    if len(gs)==1:
                        hits.update(gs)
            if len(hits)!=1 or not (hits & matches):
                return "ANCHOR_UNRESOLVED", []
            matches &= hits
        if not matches:
            return "ANCHOR_CONFLICT", []
    if len(matches)!=1:
        return "AMBIGUOUS_GROUP", []
    group = next(iter(matches))
    # Keep all in-scope documents from the candidate group, but do not
    # transfer any attribute across documents or assert identity correctness.
    docs = evidence.groups[group] & allowed
    result = [d for d in selected if d in docs]
    return ("PROVISIONAL_MATCH" if result else "NO_SELECTED_GROUP_EVIDENCE"),result


def self_test():
    from .v7_retrieval_evidence import Evidence
    key=b"x"*32;rev="r";ready={"a":rev}
    a=("a",0,1);b=("a",2,3)
    t1="<PERSON_"+scope(key,"mention",["a",rev,0,1])+">"
    t2="<PERSON_"+scope(key,"mention",["a",rev,2,3])+">"
    e=dict(doc_id="a",label="phone_number",start=4,end=8,value_token="v",
           owner_mention_candidates=[t1],status="PROVISIONAL",restore_authorized=False)
    rows=[(1,"a",0,1,t1,"n","old1",{"ownership":[e]},rev,None,"held","auto"),
          (2,"a",2,3,t2,"n","old2",{},rev,None,"held","auto")]
    c=dict(schema="v7_reer_candidate_v1",policy=POLICY,scope="READY_DETECTED_DEVELOPMENT",
           document_hashes=ready,db_writes=False,restore_authorized=False,external_transfer_approved=False,
           groups=[[a,b]],links=[dict(occurrence=["a","phone_number",4,8],mentions=[a],value_token="v",status="PROVISIONAL")])
    up,g,s=plan(c,ready,rows,key,"digest")
    assert s["candidate_groups"]==1 and len(up)==2
    newer=[r[:6]+(gid,ev)+r[8:] for r,(_,gid,ev) in zip(rows,up)]
    assert not plan(c,ready,newer,key,"digest")[0]
    try:plan(dict(c,links=[]),ready,rows,key,"digest")
    except RuntimeError as exc:assert str(exc)=="OWNERSHIP_CHANGED_REQUIRES_SEPARATE_MIGRATION"
    else:raise AssertionError("OWNERSHIP_CHANGE_ACCEPTED")
    mp={"n":("person","가상민"),"v":("phone_number","test")}
    E=Evidence([("a",t1,"g1","n",{"ownership":[e]}),("b",t2,"g2","n",{})],mp,{"a","b"})
    prep=("","",[],["가상민"],())
    assert decide_candidate(E,prep,["a","b"],{"a","b"})==("AMBIGUOUS_GROUP",[])
    prep=("","",[{"label":"phone_number","token":"v"}],["가상민"],())
    assert decide_candidate(E,prep,["b","a"],{"a","b"})==("PROVISIONAL_MATCH",["a"])
    print("V7_REER_REGISTRY_SELF_TEST_PASS",flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/reer_candidates_v1.json")
    p.add_argument("--apply",action="store_true")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    os.umask(0o077)
    from dotenv import dotenv_values
    import psycopg
    from psycopg.types.json import Jsonb
    from . import config
    env=dotenv_values(Path.cwd()/".env")
    require(Path.cwd().name=="privacy-rag-e2e" and config.DB_HOST==env.get("DB_HOST")=="127.0.0.1"
            and config.DB_PORT==5545 and env.get("DB_PORT")=="5545"
            and config.DB_NAME==env.get("POSTGRES_DB")=="aegisrag_v7_e2e" and config.DATA_VERSION=="v1","DB_GUARD")
    key=bytes.fromhex(config.HMAC_KEY)
    require(len(key)==32 and config.HMAC_KEY==env.get("HMAC_KEY"),"KEY_GUARD")
    data=a.candidate.read_bytes()
    digest=hashlib.sha256(data).hexdigest()
    c=json.loads(data)
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
                         user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn,conn.cursor() as cur:
        if a.apply:
            cur.execute("SELECT pg_advisory_xact_lock(738219461083)")
            cur.execute("LOCK TABLE rag.document_info, vault.person_mention, vault.person IN SHARE ROW EXCLUSIVE MODE")
        else:cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        require(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        require(cur.fetchall()==[("BUILDING",)],"VERSION_GUARD")
        cur.execute("SELECT count(*) FROM vault.person")
        require(cur.fetchone()[0]==0,"EXISTING_CONFIRMED_PERSON")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        ready=dict(cur.fetchall())
        cur.execute("""SELECT m.mention_id,m.doc_id,m.start_offset,m.end_offset,m.mention_token,
                 m.name_token,m.candidate_group_id,m.evidence,m.source_hash,m.pid,m.status,m.decided_by
                 FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id
                 WHERE d.privacy_status='READY' AND m.mention_token IS NOT NULL ORDER BY m.mention_id""")
        updates,groups,stats=plan(c,ready,cur.fetchall(),key,digest)
        if a.apply:
            for mid,g,ev in updates:
                cur.execute("""UPDATE vault.person_mention SET candidate_group_id=%s,evidence=%s
                            WHERE mention_id=%s AND pid IS NULL AND status='held' AND decided_by='auto'""",
                            (g,Jsonb(ev),mid))
                require(cur.rowcount==1,"UPDATE_DRIFT")
            cur.execute("""SELECT m.doc_id,m.start_offset,m.end_offset,m.candidate_group_id
                           FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id
                           WHERE d.privacy_status='READY' AND m.mention_token IS NOT NULL""")
            require({(d,s,t):g for d,s,t,g in cur.fetchall()}==groups,"READBACK_DRIFT")
            cur.execute("SELECT count(*) FROM vault.person_mention WHERE pid IS NOT NULL")
            require(cur.fetchone()[0]==0,"PID_DRIFT")
    emit("V7_REER_REGISTRY_COMPLETE",**stats,db_writes=bool(a.apply and updates),
         applied=a.apply,external_calls=False)


if __name__=="__main__":
    try:main()
    except Exception as e:
        print("V7_REER_REGISTRY_FAILED",type(e).__name__,
              str(e) if type(e) is RuntimeError and re.fullmatch("[A-Z0-9_]+",str(e)) else getattr(e,"sqlstate",None),flush=True)
        raise SystemExit(1) from None
