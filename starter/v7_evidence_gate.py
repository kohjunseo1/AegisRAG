"""Local V7 evidence preparation. Ranking is unchanged; no egress or PID authorization."""
import json
import os
import re
import tempfile
from pathlib import Path

from .v7_reer_registry import ANCHORS
from .v7_ranking import suffix

MARKER = re.compile(r"<(?:[A-Z_]+_[0-9a-f]{24}|PERSON_[0-9a-f]{32})>")
MENTION = re.compile(r"<PERSON_[0-9a-f]{32}>")
RESERVED = re.compile(r"<[A-Z][A-Z0-9_]*_[A-Za-z0-9]+>")
ALIAS = re.compile(r"\[D\d+_(?:P|V)\d+\]")
LABELS = {"phone_number":"전화번호","email":"이메일","address":"주소",
          "resident_registration_number":"주민등록번호","account_number":"계좌번호",
          "card_number":"카드번호"}


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def render_doc(doc, view, evidence, mapping, number):
    """All mention IDs and value tokens are projected to document-local aliases.
    Values are deliberately not recoverable from the outgoing-shaped preview.
    """
    aliases = {}
    owners = {}
    counters = {"P":0,"V":0}
    def replace(m):
        tok = m.group()
        if tok not in aliases:
            if MENTION.fullmatch(tok):
                need(tok in evidence.mentions and evidence.mentions[tok][0]==doc,
                     "MENTION_VIEW_SCOPE")
                kind="P"; label="인물"
                owners[tok]=evidence.mentions[tok]
            else:
                need(tok in mapping and mapping[tok][0] in LABELS,"VALUE_VIEW_SCOPE")
                kind="V";label=LABELS[mapping[tok][0]]
            counters[kind]+=1
            aliases[tok]=(f"[D{number}_{kind}{counters[kind]}]",label)
        alias,label=aliases[tok]
        return alias+"("+label+")"
    need(not ALIAS.search(view),"RESERVED_ALIAS")
    # Check even a marker which does not fit either supported V7 token length.
    need(all(MARKER.fullmatch(m.group()) for m in RESERVED.finditer(view)),"UNKNOWN_MARKER")
    text=MARKER.sub(replace,view)
    need(not RESERVED.search(text),"MARKER_REMAINS")
    return text,aliases,owners


def mention_roles(evidence,views,allowed,name):
    """Read only scoped, provisional role observations. Adjacent role/title
    fallback uses the exact mention marker, never arbitrary nearby persons.
    Neither role nor title is proof of identity.
    """
    from .v7_person_profile import profile,TITLES
    out={}
    for m,(doc,g,n) in evidence.mentions.items():
        if doc not in allowed or n!=name:continue
        roles=set();ranks=set()
        p=getattr(evidence,"profiles",{}).get(m,{})
        roles.update(v for v in p.get("role",()) if v in ("staff","customer"))
        ranks.update(v for v in p.get("rank",()) if v in TITLES)
        view=views.get(doc,"")
        for hit in re.finditer(re.escape(m),view):
            x=profile(view,hit.start(),hit.end())
            roles.update(x["role"]);ranks.update(x["rank"])
        if ranks:roles.add("staff")
        out[m]=(roles if len(roles)==1 else set(),ranks if len(ranks)==1 else set())
    return out


def role_matches(info,role):
    roles,ranks=info
    return role in roles or (role in ranks and roles=={"staff"})


def role_options(infos):
    options=[]
    if any("customer" in roles for roles,ranks in infos.values()):options.append("고객")
    if any("staff" in roles for roles,ranks in infos.values()):
        ranks=sorted({r for roles,rs in infos.values() if "staff" in roles for r in rs})
        options.append("직원"+(" ("+", ".join(ranks)+")" if ranks else ""))
    if any(not roles for roles,ranks in infos.values()):options.append("역할 미확인 기록")
    return options


def direct_owner_witnesses(evidence, doc, attrs, target=None):
    """Joint explicit-value conditions must have a single local mention witness.
    A provisional graph group or a shared name is not an ownership witness.
    Keep ambiguous multi-owner links as hypotheses, not positive conjunctions.
    """
    choices=[]
    for lab,t in attrs:
        found={ms[0] for (d,l,_,_),(v,ms) in evidence.occurrences.items()
               if d==doc and (l,v)==(lab,t) and len(ms)==1
               and (target is None or ms[0] in target)}
        choices.append(found)
    return set.intersection(*choices) if choices else set()


def prepare_packet(prepared, selected, allowed, corpus, evidence, views, mapping, *, allow_unresolved_mentions=False, role_filter=None, require_person_choice=False, mention_bound=False):
    """Local preview for document-scoped answers. Never an authorization decision."""
    _,question,manifest,names,regions=prepared
    need(len(selected)==len(set(selected)) and set(selected)<=allowed,"RANK_SCOPE")
    names=tuple(dict.fromkeys(names))
    attrs={(e["label"],e["token"]) for e in manifest if e["label"]!="person"}
    anchors={x for x in attrs if x[0] in ANCHORS}
    packet=dict(status="UNSET",question=None,documents=[],ranked_count=len(selected),
                answer_authorized=False,restore_authorized=False,
                external_transfer_approved=False,identity_confirmed=False)
    def stop(reason):
        packet["status"]=reason
        return packet
    if not selected:return stop("NO_RETRIEVAL")
    if len(names)>1:return stop("CLARIFY_MULTIPLE_TARGETS")
    group=None
    unresolved=False
    name=None
    role_targets=None
    if names:
        name=names[0]
        exact={g for d,g,n in evidence.mentions.values() if d in allowed and n==name}
        aliases={g for d,g,n in evidence.mentions.values() if d in allowed and n!=name and suffix(n,name)}
        if not exact:return stop("CLARIFY_NAME_NOT_EXACT")
        possible=exact|aliases
        infos=mention_roles(evidence,views,allowed,name) if (require_person_choice or role_filter) else {}
        if role_filter and (mention_bound or (not attrs and not regions and allow_unresolved_mentions)):
            role_targets={m for m,v in infos.items() if role_matches(v,role_filter)}
            if not role_targets:
                packet["role_options"]=role_options(infos)
                return stop("CLARIFY_ROLE_NOT_FOUND")
            # This selects documented roles, NOT an identity group. Unknown
            # roles and other same-name persons do not enter the target set.
            possible={evidence.mentions[m][1] for m in role_targets}
            if mention_bound and not allow_unresolved_mentions and not attrs and not regions and len(role_targets)>1:
                packet["role_options"]=role_options(infos)
                return stop("CLARIFY_AMBIGUOUS_PERSON")
        observed_roles={r for roles,_ in infos.values() for r in roles}
        exact_mentions={m for m,(d,g,n) in evidence.mentions.items() if d in allowed and n==name}
        exact_docs={evidence.mentions[m][0] for m in exact_mentions}
        # All candidate groups in this index are PROVISIONAL. A single group
        # spanning documents is not a verified identity. Broad profile requests
        # therefore require scope clarification even if ER merged the groups
        # or the profile extractor failed to observe a conflicting role.
        unverified_profile=len(exact_docs)>1 or len(exact_mentions)>1
        if require_person_choice and (len(possible)!=1 or len(observed_roles)>1 or unverified_profile) and role_targets is None and not anchors:
            packet["role_options"]=role_options(infos)
            return stop("CLARIFY_AMBIGUOUS_PERSON")
        if anchors:
            for label,value in sorted(anchors):
                hits=set();owned_docs=set()
                for (doc,l,_,_),(v,ms) in evidence.occurrences.items():
                    if doc not in allowed or (l,v)!=(label,value):continue
                    gs={evidence.mentions[m][1] for m in ms}
                    if len(gs)!=1:return stop("CLARIFY_ANCHOR_OWNERSHIP")
                    hits.update(gs)
                    if all(evidence.mentions[m][2]==name for m in ms):
                        owned_docs.add(doc)
                # A token found in a document without matching owner evidence is
                # not safe disambiguation. Shared anchors are not identity proof.
                if len(hits)!=1 or not owned_docs or not hits<=exact or not (hits&possible):
                    return stop("CLARIFY_ANCHOR_OWNERSHIP")
                if (corpus.index.get(value,set())&allowed)-owned_docs:
                    return stop("CLARIFY_ANCHOR_SHARED_OR_UNASSIGNED")
                possible &= hits
        if len(possible)!=1:
            # A name mention search is not identity resolution. Only the opt-in
            # service record route may proceed, without any value/region anchor.
            if not allow_unresolved_mentions or attrs or regions:
                packet["role_options"]=role_options(infos)
                return stop("CLARIFY_AMBIGUOUS_PERSON")
            unresolved=True
            packet["unresolved_mentions"]=True
        else:group=next(iter(possible))
    # Preserve the retrieval result. Build a separate evidence list limited to
    # documents satisfying explicit conditions. Never use inferred group
    # membership to manufacture an attribute or a cross-document fact.
    for d in selected:
        if d not in views:raise RuntimeError("MENTION_VIEW_MISSING")
        if any(d not in corpus.index.get(t,set()) for _,t in attrs):continue
        if any(d not in corpus.regions.get(t,set()) for t in regions):continue
        target={m for m,(doc,g,n) in evidence.mentions.items()
                if doc==d and (unresolved or g==group) and n==name and (role_targets is None or m in role_targets)} if name else set()
        if name and not target:continue
        if name and attrs:
            # Every explicit value must have direct, local, compatible ownership.
            if any(not any(doc==d and (l,v)==(lab,t) and set(ms)<=target
                           for (doc,l,_,_),(v,ms) in evidence.occurrences.items())
                   for lab,t in attrs):continue
        if mention_bound and len(attrs)>1:
            witnesses=direct_owner_witnesses(evidence,d,attrs,target if name else None)
            if len(witnesses)!=1:continue
            if name:target=witnesses
        if not mention_bound and not name and len(attrs)>1:
            # Multiple values may belong to different people in the same doc.
            sets=[]
            for lab,t in attrs:
                gs={evidence.mentions[m][1]
                    for (doc,l,_,_),(v,ms) in evidence.occurrences.items()
                    if doc==d and (l,v)==(lab,t) for m in ms}
                if len(gs)!=1:break
                sets.append(gs)
            if len(sets)!=len(attrs) or len(set.intersection(*sets))!=1:continue
        text,aliases,owners=render_doc(d,views[d],evidence,mapping,len(packet["documents"])+1)
        need(target<=set(owners),"TARGET_VIEW_MISSING")
        packet["documents"].append(dict(doc_id=d,text=text,
             target_aliases=sorted(aliases[m][0] for m in target),
             # Pass the verified local exact-match relationship, never the
             # token, underlying value, or an inferred owner identity.
             matched_value_aliases=sorted({aliases[t][0] for _,t in attrs if t in aliases}),
             matched_region_aliases=sorted({aliases[t][0] for t in aliases if regions and set(regions)<=getattr(corpus,"address_regions",{}).get(t,set())}),
             aliases=sorted(a for a,_ in aliases.values())))
    if not packet["documents"]:return stop("NO_LOCAL_CONDITION_EVIDENCE")
    # The strict mask-complement view is only a local preview; it is not an
    # independent PII re-scan or a permission to send the text to a provider.
    need(not RESERVED.search(question) and not ALIAS.search(question),"QUERY_MARKER")
    if role_targets is not None:packet["role_scoped"]=True
    packet["question"]=question
    packet["status"]="LOCAL_CONTEXT_READY"
    return packet


def save_replay(path, rows):
    root=Path.home()/"aegis_private_audit"
    need(path.resolve().is_relative_to(root.resolve()),"PRIVATE_REPLAY_PATH")
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    need(not path.exists(),"REPLAY_EXISTS")
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".gate-")
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(dict(schema="v7_local_evidence_replay_v1",
                           external_transfer_approved=False,answer_authorized=False,
                           restore_authorized=False,rows=rows),f,ensure_ascii=False)
        # Atomic creation; cannot overwrite an existing replay.
        os.link(tmp,path)
    finally:
        os.unlink(tmp)


def self_test():
    from types import SimpleNamespace
    from .v7_retrieval_evidence import Evidence
    p="<PERSON_"+"a"*32+">";q="<PERSON_"+"b"*32+">"
    v="<PHONE_NUMBER_"+"c"*24+">"
    mp={"n":("person","가상민"),v:("phone_number","test")}
    e=dict(doc_id="A",label="phone_number",start=4,end=8,value_token=v,
           owner_mention_candidates=[p],status="PROVISIONAL",restore_authorized=False)
    ev=Evidence([("A",p,"g1","n",{"ownership":[e]}),("B",q,"g2","n",{})],mp,{"A","B"})
    c=SimpleNamespace(index={v:{"A"}},regions={})
    views={"A":p+" 업무 "+v,"B":q+" 업무"}
    prep=("","검색인물1 업무",[],["가상민"],())
    assert prepare_packet(prep,["A","B"],{"A","B"},c,ev,views,mp)["status"]=="CLARIFY_AMBIGUOUS_PERSON"
    records=prepare_packet(prep,["A","B"],{"A","B"},c,ev,views,mp,allow_unresolved_mentions=True)
    assert records["status"]=="LOCAL_CONTEXT_READY" and records["unresolved_mentions"]
    assert [d["target_aliases"] for d in records["documents"]]==[["[D1_P1]"],["[D2_P1]"]]
    assert not records["identity_confirmed"] and not records["restore_authorized"]
    assert prepare_packet(prep,["A"],{"A","B"},c,ev,views,mp,allow_unresolved_mentions=True)["unresolved_mentions"]
    role_views={"A":p+" 고객 | 업무 "+v,"B":"인사팀 "+q+" 과장 업무"}
    broad=prepare_packet(prep,["A","B"],{"A","B"},c,ev,role_views,mp,allow_unresolved_mentions=True,require_person_choice=True)
    assert broad["status"]=="CLARIFY_AMBIGUOUS_PERSON" and broad["documents"]==[]
    assert "고객" in broad["role_options"] and any("과장" in x for x in broad["role_options"])
    for role,doc in (("customer","A"),("과장","B"),("staff","B")):
        chosen=prepare_packet(prep,["A","B"],{"A","B"},c,ev,role_views,mp,allow_unresolved_mentions=True,role_filter=role,require_person_choice=True)
        assert chosen["status"]=="LOCAL_CONTEXT_READY" and chosen["role_scoped"]
        assert [d["doc_id"] for d in chosen["documents"]]==[doc] and not chosen["identity_confirmed"]
    same=Evidence([("A",p,"g1","n",{}),("B",q,"g1","n",{})],mp,{"A","B"})
    assert prepare_packet(prep,["A","B"],{"A","B"},c,same,role_views,mp,allow_unresolved_mentions=True,require_person_choice=True)["status"]=="CLARIFY_AMBIGUOUS_PERSON"
    # Regression: one provisional group and no visible role conflict.
    # The previous implementation incorrectly answered a personal profile.
    unknown=prepare_packet(prep,["A"],{"A","B"},c,same,views,mp,allow_unresolved_mentions=True,require_person_choice=True)
    assert unknown["status"]=="CLARIFY_AMBIGUOUS_PERSON" and not unknown["documents"]
    # An explicit document search remains available (not identity confirmation).
    assert prepare_packet(prep,["A","B"],{"A","B"},c,same,views,mp,allow_unresolved_mentions=True)["status"]=="LOCAL_CONTEXT_READY"
    # A truly single authorized mention can be searched normally.
    assert prepare_packet(prep,["A"],{"A"},c,same,views,mp,allow_unresolved_mentions=True,require_person_choice=True)["status"]=="LOCAL_CONTEXT_READY"
    prep=("","검색인물1 전화번호 업무",[{"label":"phone_number","token":v}],["가상민"],())
    x=prepare_packet(prep,["B","A"],{"A","B"},c,ev,views,mp)
    assert x["status"]=="LOCAL_CONTEXT_READY" and [d["doc_id"] for d in x["documents"]]==["A"]
    assert x["documents"][0]["target_aliases"]==["[D1_P1]"] and p not in x["documents"][0]["text"]
    assert x["documents"][0]["matched_value_aliases"]==["[D1_V1]"]
    y=prepare_packet(("","전화번호", [{"label":"phone_number","token":v}],[],()),["A"],{"A","B"},c,ev,views,mp)
    assert y["documents"][0]["matched_value_aliases"]==["[D1_V1]"]
    assert y["documents"][0]["target_aliases"]==[]
    assert v not in str(y)
    # A region match is not an exact value match and never reveals its token.
    address="<ADDRESS_"+"d"*24+">"
    mp[address]=("address","synthetic-region address")
    c.regions={"region-key":{"A"}}
    c.address_regions={address:{"region-key"}}
    views["A"]+=" "+address
    z=prepare_packet(("","지역 고객",[],[],("region-key",)),["A","B"],{"A","B"},c,ev,views,mp)
    assert z["status"]=="LOCAL_CONTEXT_READY" and len(z["documents"])==1
    assert z["documents"][0]["matched_region_aliases"]==["[D1_V2]"]
    assert z["documents"][0]["matched_value_aliases"]==[] and address not in str(z)
    assert not z["identity_confirmed"] and not z["restore_authorized"]
    assert not x["answer_authorized"] and not x["external_transfer_approved"]
    c.index[v].add("B")
    assert prepare_packet(prep,["A","B"],{"A","B"},c,ev,views,mp)["status"]=="CLARIFY_ANCHOR_SHARED_OR_UNASSIGNED"
    try:render_doc("B",views["A"],ev,mp,1)
    except RuntimeError as exc:assert str(exc)=="MENTION_VIEW_SCOPE"
    else:raise AssertionError("WRONG_DOC_MENTION_ACCEPTED")
    print("V7_EVIDENCE_GATE_SELF_TEST_PASS",flush=True)


if __name__=="__main__":
    self_test()
