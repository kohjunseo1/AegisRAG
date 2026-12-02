"""Synthetic V7 policy-scoped display restoration, never an identity decision.
Restore displayed document aliases under fresh document ACL and field policy;
answer aliases additionally require same-document cited support. Never restore
query markers, unclassified redactions or raw document text.
"""
import os
import re
from .v7_evidence_gate import ALIAS, render_doc, need
from .restore import partial, PARTIAL_ONLY

KINDS={"person":"person","phone_number":"phone","email":"email",
       "address":"address","resident_registration_number":"rrn",
       "account_number":"account","card_number":"card"}


def plan(packet,scope,claims,units,answer,levels,*,document_ids=()):
    document_ids=set(document_ids)
    if not claims and not document_ids:return {},{},set()
    idx={u["id"]:u for u in units}
    bindings={}
    for number,d in enumerate(packet["documents"],1):
        doc=d["doc_id"]
        need(doc in scope.allowed,"RESTORE_DOC_SCOPE")
        _,aliases,_=render_doc(doc,scope.views[doc],scope.evidence,scope.mapping,number)
        need({a for a,_ in aliases.values()}==set(d["aliases"]),"RESTORE_ALIAS_DRIFT")
        for token,(alias,_) in aliases.items():
            need(alias not in bindings,"RESTORE_ALIAS_COLLISION")
            if token in scope.evidence.mentions:
                actual,_,value=scope.evidence.mentions[token]
                need(actual==doc,"RESTORE_MENTION_SCOPE")
                kind="person"
            else:
                label,value=scope.mapping[token]
                kind=KINDS.get(label)
            bindings[alias]=(doc,token,kind,value)
    wanted=set()
    for c in claims:
        if c.get("preserve_aliases") is not True:continue
        picked=[idx[i] for i in c["evidence_ids"]]
        need(picked and all(u["doc_id"]==c["doc_id"] for u in picked),"RESTORE_CITATION_SCOPE")
        support=set(ALIAS.findall("\n".join(u["quote"] for u in picked)))
        for a in ALIAS.findall(c["answer"]):
            need(a in support and a in bindings and bindings[a][0]==c["doc_id"],"RESTORE_REFERENCE_SCOPE")
            wanted.add(a)
    # Document display is a separate ACL/policy decision. A search candidate
    # is not a cited fact, but may be displayed if the document is authorized.
    wanted &= set(ALIAS.findall(answer))
    packet_docs={d["doc_id"]:d for d in packet["documents"]}
    need(document_ids<=set(packet_docs),"RESTORE_DOCUMENT_SCOPE")
    for d in document_ids:
        displayed=set(ALIAS.findall(packet_docs[d]["text"]))
        need(all(a in bindings and bindings[a][0]==d for a in displayed),"RESTORE_DOCUMENT_ALIAS_SCOPE")
        wanted.update(displayed)
    out={};tokens={};docs=set()
    for a in wanted:
        doc,token,kind,value=bindings[a]
        level=levels.get(kind,"NONE")
        if kind in PARTIAL_ONLY and level=="FULL":level="PARTIAL"
        if level not in ("PARTIAL","FULL") or not isinstance(value,str) or not value.strip():continue
        # Normalized vault value only, not an arbitrary original from a
        # different occurrence. Partial values are computed server-side.
        shown=value if level=="FULL" else partial(kind,value,value)
        if not shown:continue
        out[a]=dict(kind=kind,level=level,value=shown)
        tokens[a]=token;docs.add(doc)
    return out,tokens,docs


def restore_response(request,user,scope,packet,claims,units,response,*,admin,source,fresh_scope):
    if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE","0")!="1":return
    if not claims and not response.get("docs"):return
    from .business_admin import connection,current,restore_of,LOCK_ID
    from .v7_acl_runtime import target_guard,eligible_scope,synthetic_admin_enabled
    from psycopg.types.json import Jsonb
    target_guard()
    if admin:
        if not synthetic_admin_enabled(user):return
    elif not eligible_scope(user):return
    # Recheck live policy under the existing policy-administration lock.
    # Audit and policy read are in the same transaction; failure never releases values.
    stage='CONNECT'
    try:
        with connection() as conn:
            stage="LOCK"
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            stage="SESSION"
            now,_=current(request,conn)
            if now["user_id"]!=user["user_id"] or eligible_scope(now)!=eligible_scope(user):return
            if admin and not synthetic_admin_enabled(now):return
            levels={kind:("PARTIAL" if kind in PARTIAL_ONLY else "FULL") for kind in KINDS.values()} if admin else restore_of(now)
            if not any(v in ("PARTIAL","FULL") for v in levels.values()):return
            stage="ACL"
            if not fresh_scope(request,now,scope.allowed,source,synthetic_admin=admin):return
            stage="ALIAS_BINDING"
            displayed={d["doc_id"] for d in response.get("docs",[]) if d.get("masked_text")}
            document_ids=displayed & {d["doc_id"] for d in packet["documents"]}
            need(document_ids<=scope.allowed,"RESTORE_DISPLAY_SCOPE")
            out,tokens,docs=plan(packet,scope,claims,units,response["answer"],levels,document_ids=document_ids)
            if not out:return
            stage="AUDIT_INSERT"
            conn.execute("""INSERT INTO auth.restore_log
                (user_id,team_id,position_code,doc_ids,tokens,levels)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (now["user_id"],now["team_id"],now["position_code"],sorted(docs),
                 sorted(set(tokens.values())),Jsonb({v["kind"]:v["level"] for v in out.values()})))
            stage="AUDIT_COMMIT"
        response["restored"]=out
        response["restore_authorized"]=True
        response["restored_documents"]=sorted(docs & document_ids)
        response["restore_status"]="RESTORED"
        response["restore_policy"]=levels
        # Internal only; server history wrapper removes this before HTTP output.
        response["_history_restore_audit"]=dict(docs=sorted(docs),tokens=sorted(set(tokens.values())),levels={v["kind"]:v["level"] for v in out.values()})
    except Exception as exc:
        # Log bounded stage/code only, never raw values or exception messages.
        code=str(exc) if isinstance(exc,RuntimeError) and re.fullmatch(r"RESTORE_[A-Z_]{1,80}",str(exc)) else getattr(exc,"sqlstate",None)
        code=code if isinstance(code,str) and re.fullmatch(r"[A-Z0-9_]{1,100}",code) else type(exc).__name__
        print("V7_RESTORE_FAILED",stage,code,flush=True)
        response["restore_diagnostic"]=stage+":"+code
        # Fail closed if the required audit cannot be persisted.
        response["restored"]={}
        response["restore_authorized"]=False
        response["restore_status"]="RESTORE_NOT_RELEASED"
        response["restored_documents"]=[]



def prepare_audit_permissions():
    """Local launcher maintenance only; no web endpoint or schema changes.
    Migration 0006 grants only if auth_user already exists; later-created
    business users otherwise have no INSERT privilege on restore_log.
    """
    import psycopg
    from .v7_acl_runtime import target_guard
    from .business_admin import connection,LOCK_ID
    env=target_guard()
    def ready():
        with connection() as conn:
            row=conn.execute("""SELECT has_table_privilege(current_user,'auth.restore_log','SELECT') AS can_read,
                has_table_privilege(current_user,'auth.restore_log','INSERT') AS can_insert""").fetchone()
        return row["can_read"] and row["can_insert"]
    if not ready():
        with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
             user=env.get("POSTGRES_USER","admin"),password=env["POSTGRES_PASSWORD"],connect_timeout=5) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            need(conn.execute("SELECT version_num FROM public.alembic_version").fetchall()==[("0008",)],"RESTORE_SCHEMA_GUARD")
            conn.execute("GRANT SELECT,INSERT ON auth.restore_log TO auth_user")
    need(ready(),"RESTORE_AUDIT_PERMISSION")
    print("V7_RESTORE_AUDIT_PERMISSION_OK",flush=True)


def self_test():
    from types import SimpleNamespace
    from .v7_evidence_gate import render_doc
    p="<PERSON_"+"a"*32+">";v="<CARD_NUMBER_"+"b"*24+">"
    e=SimpleNamespace(mentions={p:("A","group","가상민")})
    s=SimpleNamespace(allowed={"A"},views={"A":p+" "+v},evidence=e,
                      mapping={v:("card_number","1234567890123456")})
    text,a,_=render_doc("A",s.views["A"],e,s.mapping,1)
    packet={"documents":[{"doc_id":"A","aliases":[x[0] for x in a.values()],"text":text}]}
    units=[dict(id="S1",doc_id="A",quote=text)]
    c=[dict(doc_id="A",answer=text,evidence_ids=["S1"],preserve_aliases=True)]
    out,_,docs=plan(packet,s,c,units,text,{"person":"FULL","card":"FULL"})
    assert out["[D1_P1]"]["value"]=="가상민" and out["[D1_V1]"]["level"]=="PARTIAL"
    assert out["[D1_V1]"]["value"]=="****-****-****-3456" and docs=={"A"}
    assert plan(packet,s,c,units,text,{})[0]=={}
    assert plan(packet,s,c,units,"[D1_P1]",{"person":"PARTIAL","card":"PARTIAL"})[0]=={"[D1_P1]":dict(kind="person",level="PARTIAL",value="가*민")}
    assert plan(packet,s,[],units,text,{"person":"FULL"})[0]=={}
    assert plan(packet,s,[],units,"문서 조회",{"person":"FULL"},document_ids={"A"})[0]["[D1_P1]"]["value"]=="가상민"
    try:plan(packet,s,[],units,"문서 조회",{"person":"FULL"},document_ids={"B"})
    except RuntimeError:pass
    else:raise AssertionError("UNCITED_DOCUMENT")
    try:plan(packet,s,[dict(c[0],answer="[D2_P1]")],units,"[D2_P1]",{"person":"FULL"})
    except RuntimeError:pass
    else:raise AssertionError("FOREIGN_ALIAS")
    # Same displayed documents, different field policies, no identity inference.
    q="<PERSON_"+"c"*32+">"
    s.allowed.add("B");s.views["B"]=q;s.evidence.mentions[q]=("B","other","가상연")
    b,ba,_=render_doc("B",s.views["B"],s.evidence,s.mapping,2)
    both={"documents":[*packet["documents"],dict(doc_id="B",aliases=[x[0] for x in ba.values()],text=b)]}
    full,_,docs=plan(both,s,c,units,text,{"person":"FULL","card":"NONE"},document_ids={"A","B"})
    assert full["[D1_P1]"]["value"]=="가상민" and full["[D2_P1]"]["value"]=="가상연"
    assert "[D1_V1]" not in full and docs=={"A","B"}
    partial_values,_,_=plan(both,s,[],units,"문서 조회",{"person":"PARTIAL"},document_ids={"A","B"})
    assert partial_values["[D1_P1]"]["value"]=="가*민" and partial_values["[D2_P1]"]["value"]=="가*연"
    assert plan(both,s,[],units,"문서 조회",{"person":"NONE"},document_ids={"A","B"})[0]=={}
    print("V7_RESTORE_SELF_TEST_PASS",flush=True)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");p.add_argument("--prepare-audit",action="store_true");a=p.parse_args()
    self_test()
    if a.prepare_audit:prepare_audit_permissions()
