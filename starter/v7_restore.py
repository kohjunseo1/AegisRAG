"""Synthetic V7 answer-only display restoration, never an identity decision.

Use the exact request-local alias binding reconstructed from the scoped
document view. Never restore query aliases, candidate-only documents,
redaction markers, or values absent from the cited answer. This adapter
is deliberately restricted to the isolated synthetic staff accounts.
"""
import os
from .v7_evidence_gate import ALIAS, render_doc, need
from .restore import partial, PARTIAL_ONLY

KINDS={"person":"person","phone_number":"phone","email":"email",
       "address":"address","resident_registration_number":"rrn",
       "account_number":"account","card_number":"card"}


def plan(packet,scope,claims,units,answer,levels):
    if not claims:return {},{},set()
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
    out={};tokens={};docs=set()
    for a in wanted & set(ALIAS.findall(answer)):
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
    if os.getenv("AEGIS_V7_SYNTHETIC_RESTORE","0")!="1" or admin or not claims:return
    from .business_admin import connection,current,restore_of,LOCK_ID
    from .v7_acl_runtime import target_guard,eligible_scope
    from psycopg.types.json import Jsonb
    from .v7_ui_preview import FIXTURES
    target_guard()
    if user.get("login_id") not in {x[0] for x in FIXTURES}:return
    # Recheck live policy under the existing policy-administration lock.
    # Audit and policy read are in the same transaction; failure never releases values.
    try:
        with connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK_ID,))
            now,_=current(request,conn)
            if now["user_id"]!=user["user_id"] or eligible_scope(now)!=eligible_scope(user):return
            levels=restore_of(now)
            if not any(v in ("PARTIAL","FULL") for v in levels.values()):return
            if not fresh_scope(request,now,scope.allowed,source,synthetic_admin=False):return
            out,tokens,docs=plan(packet,scope,claims,units,response["answer"],levels)
            if not out:return
            conn.execute("""INSERT INTO auth.restore_log
                (user_id,team_id,position_code,doc_ids,tokens,levels)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (now["user_id"],now["team_id"],now["position_code"],sorted(docs),
                 sorted(set(tokens.values())),Jsonb({v["kind"]:v["level"] for v in out.values()})))
        response["restored"]=out
        response["restore_authorized"]=True
    except Exception:
        # Never log raw values, exception details or the answer.
        response["restored"]={}
        response["restore_authorized"]=False
        response["restore_status"]="RESTORE_NOT_RELEASED"


def self_test():
    from types import SimpleNamespace
    from .v7_evidence_gate import render_doc
    p="<PERSON_"+"a"*32+">";v="<CARD_NUMBER_"+"b"*24+">"
    e=SimpleNamespace(mentions={p:("A","group","가상민")})
    s=SimpleNamespace(allowed={"A"},views={"A":p+" "+v},evidence=e,
                      mapping={v:("card_number","1234567890123456")})
    text,a,_=render_doc("A",s.views["A"],e,s.mapping,1)
    packet={"documents":[{"doc_id":"A","aliases":[x[0] for x in a.values()]}]}
    units=[dict(id="S1",doc_id="A",quote=text)]
    c=[dict(doc_id="A",answer=text,evidence_ids=["S1"],preserve_aliases=True)]
    out,_,docs=plan(packet,s,c,units,text,{"person":"FULL","card":"FULL"})
    assert out["[D1_P1]"]["value"]=="가상민" and out["[D1_V1]"]["level"]=="PARTIAL"
    assert out["[D1_V1]"]["value"]=="****-****-****-3456" and docs=={"A"}
    assert plan(packet,s,c,units,text,{})[0]=={}
    assert plan(packet,s,c,units,"[D1_P1]",{"person":"PARTIAL","card":"PARTIAL"})[0]=={"[D1_P1]":dict(kind="person",level="PARTIAL",value="가*민")}
    assert plan(packet,s,[],units,text,{"person":"FULL"})[0]=={}
    try:plan(packet,s,[dict(c[0],answer="[D2_P1]")],units,"[D2_P1]",{"person":"FULL"})
    except RuntimeError:pass
    else:raise AssertionError("FOREIGN_ALIAS")
    print("V7_RESTORE_SELF_TEST_PASS",flush=True)


if __name__=="__main__":self_test()
