"""Transactional, local-only review registry chain and append preparation.

No approval is granted by the inference worker. The authoritative revision is
stored with the existing administrator approval audit row in the same DB
transaction as READY, chunks and vault. No separate file/DB dual write.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .v7_er_final_policy import scoped
from .v7_ranking import require, emit
from .s2_pseudonymizer import make_hmac_token

FIELD="registry_append_v1"
APPROVAL="V7_DOCUMENT_REVIEW_APPROVE"
AUTO_ACTION="V7_DOCUMENT_AUTO_INGEST"
AUTO_PREFIX="auto_gate_validated:"
AUTO_LOGIN="__v7_auto_ingest_service__"


def source_index(snap):
    rows=snap["source_index"]
    result={r["document_id"]:r["source_hash"] for r in rows}
    require(len(result)==len(rows),"REVIEW_REGISTRY_DUP_SOURCE")
    return result


def span_keys(spans):
    return sorted((e["start"],e["end"],e["label"]) for e in spans)


def prior_tuple(snap,rows,key):
    """Recover the exact prior hypothesis, never rebuild or reassign it."""
    from .v7_retrieval_final_v3 import Registry
    ready=source_index(snap)
    Registry(snap,rows,key,ready,allow_append_preflight=True)
    names={};attrs={};refs={};arefs={}
    for d,text,es in rows:
        for e in es:
            a,b,l=e["start"],e["end"],e["label"]
            t,n=make_hmac_token(key,l,text[a:b])
            if l=="person":
                m=(d,a,b);names[m]=n
                refs[scoped(key,"mention",[d,ready[d],a,b])]=m
            else:
                v=(d,l,a,b);attrs[v]=(l,t)
                arefs[scoped(key,"attribute_occurrence",[d,ready[d],l,a,b])]=v
    groups=[{refs[m] for m in g["mention_refs"]} for g in snap["groups"]]
    links={arefs[e["occurrence_ref"]]:tuple(sorted(refs[m] for m in e["mention_refs"])) for e in snap["ownership"]}
    return groups,links,attrs,names,{},snap


def validate_transition(old,new,rows,key,new_doc):
    from .v7_retrieval_final_v3 import Registry
    old_ready=source_index(old);ready=source_index(new)
    require(set(ready)-set(old_ready)=={new_doc} and all(ready.get(d)==h for d,h in old_ready.items()),"REVIEW_APPEND_SCOPE")
    old_rows=[r for r in rows if r[0] in old_ready]
    before=prior_tuple(old,old_rows,key)
    after=prior_tuple(new,rows,key)
    from .v7_er_append_guard_v3 import APPEND_POLICY
    require(new.get("append_policy")==APPEND_POLICY,"REVIEW_APPEND_POLICY")
    old_mentions=set(before[3])
    old_partition={frozenset(g) for g in before[0]}
    require({frozenset(g & old_mentions) for g in after[0] if g & old_mentions}==old_partition,"REVIEW_OLD_GROUP_DRIFT")
    require({v:ms for v,ms in after[1].items() if v[0] in old_ready}==before[1],"REVIEW_OLD_OWNERSHIP_DRIFT")
    require({p["mention_ref"] for p in old["pending"]}<={p["mention_ref"] for p in new["pending"]},"REVIEW_OLD_PENDING_DRIFT")
    return after


def committed_snapshot(cur,base,detected,key,ready):
    """Read/validate append chain from committed approval rows, or from the
    caller's uncommitted transaction while building the replacement runtime."""
    from .v7_retrieval_final_v3 import Registry
    base_ready=source_index(base)
    require(all(ready.get(d)==h for d,h in base_ready.items()),"REVIEW_BASE_SCOPE")
    bydoc={d:(d,t,es) for d,t,es in detected}
    require(set(bydoc)==set(ready) and len(bydoc)==len(detected),"REVIEW_DETECTED_SCOPE")
    Registry(base,[bydoc[d] for d in sorted(base_ready)],key,base_ready)
    extra=set(ready)-set(base_ready)
    if not extra:return base
    cur.execute("SELECT document_id,privacy_reason FROM rag.document_info WHERE document_id=ANY(%s) AND privacy_status='READY'",(sorted(extra),))
    approvals=[]
    for d,reason in cur.fetchall():
        require(isinstance(reason,str) and re.fullmatch(r"(?:manual_review_validated|auto_gate_validated):[0-9]+",reason),"REVIEW_REGISTRY_PROVENANCE")
        automatic=reason.startswith(AUTO_PREFIX)
        approvals.append((int(reason.split(":")[-1]),d,automatic))
    require({d for _,d,_ in approvals}==extra and len({i for i,_,_ in approvals})==len(extra),"REVIEW_APPROVAL_COVERAGE")
    snap=base
    for log_id,d,automatic in sorted(approvals):
        cur.execute("SELECT after_value FROM auth.permission_change_log WHERE log_id=%s AND action=%s",(log_id,AUTO_ACTION if automatic else APPROVAL))
        records=cur.fetchall();require(len(records)==1,"REVIEW_REGISTRY_AUDIT")
        row=records[0][0]
        if automatic:
            require(row.get("confirmed") is False and row.get("automatic") is True
                and row.get("gate_decision")=="READY_FOR_LOCAL_PSEUDONYMIZATION"
                and row.get("choices")=={} and row.get("excluded")==[]
                and row.get("rollback_rehearsal_only") is False,"AUTO_REGISTRY_PROVENANCE")
        else:require(row.get("confirmed") is True and not row.get("automatic",False),"REVIEW_REGISTRY_APPROVAL_DRIFT")
        require(row.get("doc_id")==d and row.get("source_hash")==ready[d]
                and span_keys(row["typed"])==span_keys(bydoc[d][2]),"REVIEW_REGISTRY_APPROVAL_DRIFT")
        append=row.get(FIELD)
        require(isinstance(append,dict) and append.get("previous_revision")==snap["snapshot_revision"],"REVIEW_REGISTRY_CHAIN")
        next_snap=append["snapshot"]
        scope=set(source_index(snap))|{d}
        validate_transition(snap,next_snap,[bydoc[x] for x in sorted(scope)],key,d)
        snap=next_snap
    require(source_index(snap)==ready,"REVIEW_REGISTRY_FINAL_SCOPE")
    return snap


def candidate_for_approval(root,doc,text,typed):
    """Run the pinned F2/GB inference worker on server-derived approved spans.
    Worker receives offsets, not a raw document or database credentials.
    """
    from .v7_document_review import safe_spans
    key=root["key"];rev=hashlib.sha256(text.encode()).hexdigest()
    typed=safe_spans(typed,len(text),typed=True)
    plan=dict(doc_id=doc,source_hash=rev,typed=typed,previous_revision=root["snapshot"]["snapshot_revision"])
    parent=Path.home()/"aegis_private_audit/e2e_runtime"
    parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with tempfile.TemporaryDirectory(prefix="review-append-",dir=parent) as td:
        folder=Path(td);inp=folder/"plan.json";out=folder/"candidate.json"
        inp.write_text(json.dumps(plan,ensure_ascii=False),encoding="utf-8")
        inp.chmod(0o600)
        command=[sys.executable,"-m","starter.v7_er_append_guard_v3","--approved-plan",str(inp),
                 "--out",str(out),"--threads",os.getenv("AEGIS_V7_THREADS","4"),"--batch","8"]
        emit("V7_REVIEW_RELATION_START",doc_id=doc,approved_spans=len(typed))
        try:
            proc=subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=600)
        except subprocess.TimeoutExpired:raise RuntimeError("REVIEW_RELATION_TIMEOUT") from None
        if proc.returncode!=0:
            code=next((m.group(1) for line in reversed(proc.stderr.splitlines()) if (m:=re.fullmatch(r"RuntimeError: ([A-Z0-9_]{1,100})",line.strip()))),"REVIEW_RELATION_WORKER_FAILED")
            emit("V7_REVIEW_RELATION_FAILED",code=code)
            raise RuntimeError(code)
        require(out.is_file(),"REVIEW_RELATION_OUTPUT")
        result=json.loads(out.read_text())
        require(result.get("plan")==plan and result.get("db_writes") is False and result.get("target_gold_read") is False,"REVIEW_RELATION_PLAN_DRIFT")
        snap=result["snapshot"]
    detected=sorted(root["detected"]+[(doc,text,[dict(label=e["label"],start=e["start"],end=e["end"]) for e in typed])],key=lambda x:x[0])
    validate_transition(root["snapshot"],snap,detected,key,doc)
    emit("V7_REVIEW_RELATION_READY",doc_id=doc,documents=len(detected),groups=len(snap["groups"]),pending=len(snap["pending"]))
    return snap,detected


def self_test():
    from .v7_er_final_policy import snapshot
    from .v7_er_append_guard_v3 import APPEND_POLICY
    key=b"R"*32
    rows=[("a","가상민",[dict(label="person",start=0,end=3)]),("b","나상민",[dict(label="person",start=0,end=3)])]
    rev={d:hashlib.sha256(t.encode()).hexdigest() for d,t,_ in rows}
    g=[{("a",0,3)}];h=g+[{("b",0,3)}]
    base=snapshot(key,{"a":rev["a"]},g,(g,{},{}),(g,{},{}))
    new=snapshot(key,rev,h,(h,{},{}),(h,{},{}))
    new.pop("snapshot_revision");new["append_policy"]=APPEND_POLICY
    new["snapshot_revision"]=scoped(key,"snapshot",new)
    validate_transition(base,new,rows,key,"b")
    class Cursor:
        def execute(self,q,args):self.q=q
        def fetchall(self):
            if "FROM rag.document_info" in self.q:return [("b","manual_review_validated:12")]
            return [(dict(doc_id="b",source_hash=rev["b"],confirmed=True,typed=rows[1][2],
                          registry_append_v1=dict(previous_revision=base["snapshot_revision"],snapshot=new)),)]
    require(committed_snapshot(Cursor(),base,rows,key,rev)==new,"REVIEW_CHAIN_TEST")
    try:validate_transition(base,new,rows,key,"a")
    except RuntimeError:pass
    else:raise AssertionError("REVIEW_TRANSITION_SCOPE_TEST")
    emit("V7_REVIEW_REGISTRY_SELF_TEST_PASS")


def check_db():
    """Read-only check of the actual stored append chain, including a restart's
    detected occurrence source. No model load or external calls."""
    import psycopg
    from .v7_acl_runtime import target_guard
    from .v7_reer_bridge import read_detected
    env=target_guard()
    home=Path.home()
    base=json.loads((home/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json").read_text())
    rows,key,ready=read_detected(home/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",user="migration_user",
                         password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==ready,"REVIEW_REGISTRY_READY_DRIFT")
        snap=committed_snapshot(cur,base,rows,key,ready)
    emit("V7_REVIEW_REGISTRY_DB_OK",ready=len(ready),base_docs=len(source_index(base)),
         appended=len(ready)-len(source_index(base)),groups=len(snap["groups"]),
         mentions=len(snap["mentions"]),pending_identities=len(snap["pending"]),
         owned_occurrences=len(snap["ownership"]),db_writes=False)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true")
    p.add_argument("--check-db",action="store_true");a=p.parse_args()
    self_test()
    if a.check_db:check_db()

