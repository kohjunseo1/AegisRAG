"""Guarded sequential append replay against the real A187 RE/ER candidate pipeline.

Fixture spans are supplied, not NER predictions. Fit uses frozen Synth2 only.
Score new F2 rows locally, reuse baseline F2 only with manifest parity, and
recompute the complete RE/ER graph for each scope. No DB writes or serving.
"""
import argparse
from collections import defaultdict
from itertools import combinations
import hashlib
import json
import os
from pathlib import Path
import tempfile
from .v7_er_final_policy import need, pair, atomic_json, row_manifest, resolve, snapshot, transition

def emit(tag,**kw):
    print(tag,json.dumps(kw,ensure_ascii=False,sort_keys=True),flush=True)

def fixtures(rows, token):
    source={d:(t,es) for d,t,es in rows}
    def occurrences(d,lab):
        t,es=source[d]
        return [(e,t[e["start"]:e["end"]]) for e in es if e["label"]==lab]
    def first(d,lab):
        xs=occurrences(d,lab);need(bool(xs),"FIXTURE_SOURCE_"+lab.upper())
        return xs[0]
    # Source selection is TEST construction only. No source IDs are passed
    # to the production decision rules, and no gold IDs are used to build fixtures.
    e,n=first("H0168","person")
    anchor_b=("H0168",e["start"],e["end"])
    norm=token(None,"person",n)[1]
    aa=[e for e,v in occurrences("H0004","person") if token(None,"person",v)[1]==norm]
    need(len(aa)>=1,"FIXTURE_SAME_NAME")
    anchor_a=("H0004",aa[0]["start"],aa[0]["end"])
    _,pa=first("H0004","phone_number");_,pb=first("H0168","phone_number")
    _,ad_a=first("H0045","address");_,ad_b=first("H0168","address")
    need(token(None,"phone_number",pa)[0]!=token(None,"phone_number",pb)[0],"FIXTURE_CONTACT_COLLISION")
    need(token(None,"address",ad_a)[0]!=token(None,"address",ad_b)[0],"FIXTURE_ADDRESS_COLLISION")
    used=defaultdict(set)
    for d,t,es in rows:
        for e in es:used[e["label"]].add(token(None,e["label"],t[e["start"]:e["end"]])[0])
    def unique(lab,options):
        for v in options:
            k=token(None,lab,v)[0]
            if k not in used[lab]:used[lab].add(k);return v
        raise RuntimeError("FIXTURE_NO_UNIQUE_VALUE")
    new_name=unique("person",["차다온","서가람","문해온","윤새봄","박다온"])
    pc=unique("phone_number",[f"010-9876-{i:04d}" for i in range(9000,9999)])
    pd=unique("phone_number",[f"010-9875-{i:04d}" for i in range(9000,9999)])
    ac=unique("address",[f"서울특별시 가상구 모의로 {i}" for i in range(901,999)])
    ad=unique("address",[f"부산광역시 가상구 검증로 {i}" for i in range(901,999)])
    # Identical document templates for distinct people deliberately stress
    # template similarity as an unsafe stand-alone identity criterion.
    specs=[
        ("H9001","existing_a",n,pa,ad_a,anchor_a),
        ("H9002","existing_b",n,pb,ad_b,anchor_b),
        ("H9003","new_unique",new_name,pd,ad,None),
        ("H9004","new_homonym",n,pc,ac,None),
        ("H9005","new_unique",new_name,pd,ad,None),
        ("H9006","new_homonym",n,pc,ac,None),
    ]
    out=[];expected={}
    for i,(did,kind,name,phone,address,anchor) in enumerate(specs):
        need(did not in source,"FIXTURE_ID_COLLISION")
        text="가맹점 정보 변경 요청서\n";es=[]
        for field,lab,val in (("대표자","person",name),("사업장 주소","address",address),
                              ("대표자 연락처","phone_number",phone)):
            text+=field+": ";s=len(text);text+=val
            es.append(dict(label=lab,start=s,end=len(text)));text+="\n"
        text+="변경 사항: 등록 정보 확인 및 갱신\n"
        out.append((did,text,es))
        expected[did]=dict(kind=kind,source_mention=anchor,
                           mention=(did,es[0]["start"],es[0]["end"]))
    # Partial evidence fixtures: same known phone, without an address;
    # second document adds a previously unobserved email.
    email=unique("email",[f"append-fixture-{i}@example.invalid" for i in range(1,100)])
    for did,fields in (
        ("H9007",[("대표자","person",n),("대표자 연락처","phone_number",pb)]),
        ("H9008",[("대표자","person",n),("대표자 연락처","phone_number",pb),("이메일","email",email)])):
        need(did not in source,"FIXTURE_ID_COLLISION")
        text="고객 등록 정보 확인 요청서\n";es=[]
        for field,lab,val in fields:
            text+=field+": ";start=len(text);text+=val
            es.append(dict(label=lab,start=start,end=len(text)));text+="\n"
        text+="등록 정보 확인 및 갱신\n"
        out.append((did,text,es))
        expected[did]=dict(kind="existing_b_partial",source_mention=anchor_b,
                           mention=(did,es[0]["start"],es[0]["end"]))
    return out,expected

def probabilities_by_occurrence(manifest, mapping, probs):
    need(len(probs)==len(mapping),"F2_COUNT")
    result={}
    for v,(i,sig) in manifest.items():
        pp=[float(x) for x in probs[i]]
        need(len(pp)==len(mapping[i][1]) and all(0<=x<=1 for x in pp),"F2_SHAPE")
        result[v]=(sig,pp)
    return result

def select_probs(manifest,mapping,store):
    out=[None]*len(mapping)
    for v,(i,sig) in manifest.items():
        need(v in store and store[v][0]==sig,"F2_SIGNATURE_DRIFT")
        out[i]=store[v][1]
    need(all(x is not None for x in out),"F2_COVERAGE")
    return out

def self_test():
    m=("X","phone_number",10,20);n=("Y","phone_number",10,20)
    a={m:(0,"a"),n:(1,"b")}
    mapping={0:(m,[("X",0,3)],[]),1:(n,[("Y",0,3)],[])}
    store=probabilities_by_occurrence(a,mapping,[[.1],[.9]])
    need(select_probs({n:(0,"b"),m:(1,"a")},mapping,store)==[[.9],[.1]],"REINDEX")
    try:select_probs({m:(0,"changed")},{0:mapping[0]},store)
    except RuntimeError:pass
    else:raise AssertionError("DRIFT_NOT_REJECTED")
    emit("V7_APPEND_SELF_TEST_PASS")


# Append-only registry admission. A recomputed graph is a proposal, never
# permission to overwrite old relations. No target labels in this function.
from .v7_er_final_policy import scoped
from .v7_homonym_weak_assignment import structural, direct_evidence, CONTACT
import re

APPEND_POLICY="v7_append_evidence_guard_v2"

def explicit_field_links(rows, attrs, links, new_docs):
    """Fill a missing local owner only for an explicit single-subject form.
    Never override a model owner or infer ownership from cross-document identity.
    """
    out=dict(links);rescued=0
    labels={"대표자 연락처":"phone_number","연락처":"phone_number",
            "휴대전화":"phone_number","전화번호":"phone_number",
            "사업장 주소":"address","주소":"address","이메일":"email"}
    for did,text,es in rows:
        if did not in new_docs:continue
        people=[e for e in es if e["label"]=="person"]
        if len(people)!=1:continue
        e=people[0];m=(did,e["start"],e["end"])
        lines=text.splitlines(keepends=True);pos=0;subject=False
        for line in lines:
            raw=line.rstrip("\r\n")
            if pos<=m[1]<m[2]<=pos+len(raw):
                pre=text[pos:m[1]]
                post=text[m[2]:pos+len(raw)]
                subject=bool(re.fullmatch(r"\s*(?:대표자|신청자(?:\s*성명)?|신청인|성명|담당자)\s*:\s*",pre) and not post.strip())
            elif subject:
                match=re.fullmatch(r"\s*([^:]+):\s*(.*?)\s*",raw)
                if match:
                    field=re.sub(r"\s+"," ",match[1].strip())
                    lab=labels.get(field)
                    if lab:
                        start=pos+match.start(2);end=pos+match.end(2)
                        v=(did,lab,start,end)
                        if v in attrs and v not in out:
                            out[v]=(m,);rescued+=1
                    else:
                        # Do not carry a subject through an unrelated field.
                        subject=False
                elif raw.strip():subject=False
            pos+=len(line)
    return out,rescued


def partial_admission(block, groups, anchors, facts, scores, names, rev, pending, candidates):
    """Conservative extension: exact contact + independent corroboration.
    No name-only / template-only admission; no Gold or document IDs in rules.
    Repeated observations are not new identifier types and GB is not
    independent proof. Result remains a revocable identity hypothesis.
    """
    bv=set().union(*(anchors[m] for m in block))
    bo=set().union(*(facts[m]["org"] for m in block))
    eligible=[]
    for i,strong,separate,_,_ in candidates:
        if strong or separate:continue
        g=groups[i]
        gv=set().union(*(anchors[m] for m in g))
        go=set().union(*(facts[m]["org"] for m in g))
        # New values may enrich a group; conflicting observed values require
        # stronger evidence or the separate revalidation path.
        def disjoint_type(k):
            x={v for t,v in bv if t==k};y={v for t,v in gv if t==k}
            return bool(x and y and not x&y)
        if any(disjoint_type(k) for k in CONTACT|{"address"}):continue
        if bo and go and not bo&go:continue
        common={v for v in bv&gv if v[0] in {"phone_number","email"}}
        unique={v for v in common if not any(v in anchors[x] for j,q in enumerate(groups)
                                            if j!=i for x in q)
                and not any(v in anchors[x] for x in pending)}
        if not unique:continue
        # Do not count identical copies as separate source observations.
        repeat=max((len({rev[x[0]] for x in g if v in anchors[x]}) for v in unique),default=0)
        org_match=bool(bo&go)
        support=max((scores.get(pair(x,y),0.) for x in block for y in g
                     if x[0]!=y[0] and names[x]==names[y]),default=0.)
        if support<.90 or not (org_match or repeat>=2):continue
        # A second plausible contact-backed identity must not be bypassed.
        if any(j!=i and has_contact for j,_,_,has_contact,_ in candidates):continue
        eligible.append(dict(index=i,types=sorted({v[0] for v in unique}),
                             distinct_source_hashes=repeat,org_match=org_match,
                             max_gb=round(float(support),6)))
    return eligible[0] if len(eligible)==1 else None

def guarded_append(key,rev,prior,proposal,attrs,names,rows,local_pairs,scores,*,deferred_docs=(),held_occurrences=()):
    old_groups,old_links,_,old_names,_,old_snap=prior
    old_docs={x["document_id"] for x in old_snap["source_index"]}
    need(all(rev.get(x["document_id"])==x["source_hash"] for x in old_snap["source_index"]),"NOT_APPEND_ONLY")
    old=set(old_names);new=set(names)-old
    need(old<=set(names) and all(m[0] not in old_docs for m in new),"APPEND_SCOPE")
    new_docs=set(rev)-old_docs
    groups=[set(g) for g in old_groups];links=dict(old_links)
    old_ref={x["mention_ref"]:(x["document_id"],x["start"],x["end"]) for x in old_snap["mentions"]}
    pending={old_ref[p["mention_ref"]]:dict(p) for p in old_snap["pending"]}
    old_gid={g["group_revision"]:{old_ref[m] for m in g["mention_refs"]} for g in old_snap["groups"]}
    deferred_docs=set(deferred_docs);held_occurrences=set(held_occurrences)
    partial_docs={v[0] for v in held_occurrences}-deferred_docs
    need(deferred_docs<=set(rev) and held_occurrences<=set(attrs),"APPEND_DEFERRED_SCOPE")
    need(not (held_occurrences & set(old_links)),"APPEND_HELD_PRIOR_OWNERSHIP")
    need(all(len({m[0] for m in group})==1 for group in old_groups if any(m[0] in partial_docs for m in group)),
         "APPEND_PARTIAL_PRIOR_GROUP")
    need(all(m in pending for m in old if m[0] in deferred_docs)
         and not any(v[0] in deferred_docs for v in old_links),"APPEND_DEFERRED_PRIOR_DRIFT")
    # Old local ownership is immutable in ordinary append; only new local
    # links can enter this transaction.
    proposed_groups,proposed_links,_=proposal
    links.update({v:tuple(ms) for v,ms in proposed_links.items() if v[0] in new_docs-deferred_docs and v not in held_occurrences})
    active_rows=[(d,t,[e for e in es if (d,e["label"],e["start"],e["end"]) not in held_occurrences])
                 for d,t,es in rows if d not in deferred_docs]
    active_attrs={v:a for v,a in attrs.items() if v not in held_occurrences and v[0] not in deferred_docs}
    links,rescued=explicit_field_links(active_rows,active_attrs,links,new_docs-deferred_docs)
    facts,negative=structural(active_rows,names,active_attrs)
    anchors,_=direct_evidence(groups,names,attrs,links,local_pairs)
    # Use local provenance only. Never copy an identity group's attributes
    # to a mention and then count that as independent evidence.
    for v,ms in links.items():
        if attrs[v][0]=="address" and len({names[m] for m in ms})==1 and all(pair(x,y) in local_pairs for x,y in combinations(ms,2)):
            for m in ms:anchors[m].add(attrs[v])
    for m in anchors:anchors[m].update(facts[m]["direct"])
    # New same-document blocks must agree with local and proposed identity.
    # In a multi-actor document do not join across an explicit speaker conflict.
    blocks=[]
    deferred_new={m for m in new if m[0] in deferred_docs}
    for m in sorted(new-deferred_new):
        hits=[b for b in blocks if all(x[0]==m[0] and names[x]==names[m] and pair(x,m) in local_pairs and pair(x,m) not in negative for x in b)
              and any(m in q and b<=q for q in proposed_groups)]
        if len(hits)==1:hits[0].add(m)
        else:blocks.append({m})
    decisions=[];new_pending=set(deferred_new)
    groups.extend({m} for m in sorted(deferred_new))
    if deferred_new:
        decisions.append(dict(mentions=len(deferred_new),state="UNRESOLVED_LONG_DOCUMENT",
                              competing_candidates=0,matching_evidence_types=[],partial_evidence=None))
    def values(g):
        return set().union(*(anchors[m] for m in g))
    def by_type(v,lab):return {x for k,x in v if k==lab}
    def different(a,b,lab):
        x,y=by_type(a,lab),by_type(b,lab)
        return bool(x and y and not x&y)
    # Snapshot prior groups are stable during append; new evidence can
    # propose a separate revision but cannot merge two old groups.
    for block in blocks:
        if any(m[0] in partial_docs for m in block):
            # Retain complete document-local relationships, but do not use
            # incomplete evidence for cross-document identity admission.
            groups.append(set(block))
            decisions.append(dict(mentions=len(block),state="LOCAL_ONLY_PARTIAL_RELATIONS",
                                  competing_candidates=0,matching_evidence_types=[],partial_evidence=None))
            continue
        bv=values(block);bn={names[m] for m in block}
        candidates=[]
        for i,g in enumerate(groups):
            if not (bn&{names[m] for m in g}) or any(m in pending or m in new_pending or m[0] in partial_docs for m in g):continue
            gv=values(g);shared=bv&gv
            types={k for k,v in shared}
            rrn_conflict=different(bv,gv,"resident_registration_number")
            strong=(("resident_registration_number" in types) or
                    (len(types)>=2 and bool(types&CONTACT))) and not rrn_conflict
            separate=rrn_conflict or (different(bv,gv,"address") and
                                      any(different(bv,gv,k) for k in CONTACT))
            candidates.append((i,strong,separate,bool(types&CONTACT),sorted(types)))
        good=[c for c in candidates if c[1]]
        partial=partial_admission(block,groups,anchors,facts,scores,names,rev,
                                  set(pending)|new_pending,candidates) if not good else None
        if len(good)==1 and not any(c[3] and c[0]!=good[0][0] for c in candidates):
            groups[good[0][0]].update(block);state="MATCHED_EVIDENCE"
        elif partial is not None:
            groups[partial["index"]].update(block);state="MATCHED_CORROBORATED_CONTACT"
        elif not candidates or all(c[2] for c in candidates):
            groups.append(set(block));state="NEW_HYPOTHESIS"
        else:
            # Keep local mentions separately, with no cross-document ownership.
            groups.extend({m} for m in sorted(block));new_pending.update(block);state="UNRESOLVED"
        decisions.append(dict(mentions=len(block),state=state,competing_candidates=len(candidates),
                              matching_evidence_types=[c[4] for c in good],
                              partial_evidence={k:v for k,v in partial.items() if k!="index"} if partial else None))
    loc={m:i for i,g in enumerate(groups) for m in g}
    need(set(loc)==set(names) and len(loc)==sum(map(len,groups)),"APPEND_PARTITION")
    need(all({m for m in groups[loc[next(iter(g))]] if m in old}==g for g in old_groups),"OLD_GROUP_MUTATED")
    # Preserve old owner links; hold any new occurrence crossing partitions
    # or belonging to a newly unresolved mention.
    held_local=defaultdict(list)
    for v,ms in list(links.items()):
        if v[0] in new_docs and (len({loc[m] for m in ms})!=1 or any(m in new_pending for m in ms)):
            # Local observations are retained separately, not exposed as
            # person-group attributes. Never select an owner from ambiguity.
            if len(ms)==1 and ms[0] in new_pending:
                held_local[ms[0]].append(dict(occurrence_ref=scoped(key,"attribute_occurrence",
                    [v[0],rev[v[0]],v[1],v[2],v[3]]),label=v[1],
                    status="LOCAL_ONLY",cross_document_inheritance=False))
            del links[v]
    need(all(links.get(v)==ms for v,ms in old_links.items()),"OLD_OWNER_MUTATED")
    need(not any(v[0] in deferred_docs or v in held_occurrences for v in links),"APPEND_DEFERRED_OWNERSHIP")
    need(all(len({m[0] for m in group})==1 for group in groups if any(m[0] in partial_docs for m in group)),
         "APPEND_PARTIAL_CROSS_DOCUMENT")
    snap=snapshot(key,rev,groups,(groups,{},{}),(groups,links,{}))
    refs={(x["document_id"],x["start"],x["end"]):x["mention_ref"] for x in snap["mentions"]}
    records={r["group_revision"]:r for r in snap["groups"]}
    gids={m:next(r["group_revision"] for r in snap["groups"] if refs[m] in r["mention_refs"]) for m in names}
    all_pending=set(pending)|new_pending
    for m in sorted(all_pending):
        gid=gids[m];need(len(records[gid]["mention_refs"])==1,"PENDING_NOT_SINGLETON")
        records[gid]["status"]="UNRESOLVED"
        targets={}
        if m in pending:
            for c in pending[m]["candidates"]:
                before=old_gid[c["group_revision"]]
                dest={gids[x] for x in before}
                need(len(dest)==1,"PENDING_TARGET_SPLIT")
                target=next(iter(dest))
                targets[target]=dict(c,group_revision=target)
        # Update competing candidates when new same-name evidence arrives;
        # keep preference informational and do not resolve old ambiguity.
        for g in groups:
            if not g or g&all_pending or not any(names[x]==names[m] for x in g):continue
            target=gids[next(iter(g))]
            if target not in targets:
                targets[target]=dict(group_revision=target,template_similarity=None,
                    max_gb=max((scores.get(pair(m,x),0.) for x in g),default=0.),
                    preferred=False,status="PROVISIONAL_ONLY")
        snap["pending"].append(dict(mention_ref=refs[m],group_revision=gid,
             reason=pending[m]["reason"] if m in pending else
                 "F2_LONG_DOCUMENT_UNAVAILABLE" if m in deferred_new else "INSUFFICIENT_INDEPENDENT_APPEND_EVIDENCE",
             candidates=[targets[x] for x in sorted(targets)],restore_authorized=False,
             local_owner_evidence=pending[m].get("local_owner_evidence",[]) if m in pending else held_local[m]))
    snap["pending"].sort(key=lambda x:x["mention_ref"])
    need(not any(records[x["group_revision"]]["status"]=="UNRESOLVED" for x in snap["ownership"]),"PENDING_OWNERSHIP")
    snap["append_policy"]=APPEND_POLICY
    snap.pop("snapshot_revision")
    snap["snapshot_revision"]=scoped(key,"snapshot",snap)
    return groups,links,snap,dict(rescued_fields=rescued,new_pending=len(new_pending),decisions=decisions)


def guard_self_test():
    key=b"x"*32
    def doc(d,phone=None,address=None):
        text="대표자: 테스트인\n";es=[dict(label="person",start=5,end=9)]
        attrs={}
        for field,lab,val in (("사업장 주소","address",address),("대표자 연락처","phone_number",phone)):
            if val is None:continue
            text+=field+": ";start=len(text);text+=val
            es.append(dict(label=lab,start=start,end=len(text)))
            attrs[d,lab,start,len(text)]=(lab,val);text+="\n"
        return (d,text,es),attrs,(d,5,9)
    ra,aa,a=doc("A","phone-a","addr-a")
    rb,ab,b=doc("B","phone-b","addr-b")
    rc,ac,c=doc("C")
    rd,ad,d=doc("D","phone-a","addr-a")
    re_,ae,e=doc("E","phone-e","addr-e")
    rf,af,f=doc("F")
    rows=[ra,rb,rc,rd,re_,rf]
    attrs=aa|ab|ac|ad|ae|af
    names={x:"same" for x in (a,b,c,d,e,f)}
    old_links={v:(a if v[0]=="A" else b,) for v in aa|ab}
    rev={r[0]:hashlib.sha256(r[1].encode()).hexdigest() for r in rows}
    baseline=[{a,b,c}];cores=([{a,c},{b}],{}, {})
    dec=dict(mention=list(c),original=0,preferred=1,candidates=[
        dict(part=0,template_similarity=.2,max_gb=.9),dict(part=1,template_similarity=.9,max_gb=.9)])
    prior_snap=snapshot(key,{k:rev[k] for k in "ABC"},baseline,cores,([{a},{b},{c}],old_links,dict(decisions=[dec])))
    prior=([{a},{b},{c}],old_links,aa|ab,{x:names[x] for x in (a,b,c)}, {},prior_snap)
    # Deliberately poisoned global proposal. New F lacks independent evidence.
    proposal=([set(names)],old_links,{})
    gg,ll,snap,diag=guarded_append(key,rev,prior,proposal,attrs,names,rows,set(),{})
    need({frozenset(g) for g in gg}=={frozenset((a,d)),frozenset((b,)),frozenset((c,)),frozenset((e,)),frozenset((f,))},"GUARD_PARTITION_TEST")
    need(len(snap["pending"])==2 and diag["rescued_fields"]==4 and all(ll[v]==ms for v,ms in old_links.items()),"GUARD_STATE_TEST")
    need(all(not g["restore_authorized"] for g in snap["groups"]),"GUARD_RESTORE_TEST")
    try:guarded_append(key,{**rev,"A":"changed"},prior,proposal,attrs,names,rows,set(),{})
    except RuntimeError as ex:need(str(ex)=="NOT_APPEND_ONLY","GUARD_WRONG_ERROR")
    else:raise AssertionError("MUTATION_ACCEPTED")
    gg,ll,snap,diag=guarded_append(key,rev,prior,proposal,attrs,names,rows,set(),{},deferred_docs={"D"})
    need(any(g=={d} for g in gg) and not any(v[0]=="D" for v in ll),"GUARD_LONG_DOC_ISOLATED")
    ref=scoped(key,"mention",["D",rev["D"],d[1],d[2]])
    need(any(x["mention_ref"]==ref and x["reason"]=="F2_LONG_DOCUMENT_UNAVAILABLE" for x in snap["pending"]),"GUARD_LONG_DOC_PENDING")
    need(all(ll[v]==ms for v,ms in old_links.items()),"GUARD_LONG_DOC_OLD_OWNER")
    held={v for v in ad if v[1]=="address"}
    local_phone=next(v for v in ad if v[1]=="phone_number")
    pp=([set(names)],{**old_links,local_phone:(d,),**{v:(d,) for v in held}}, {})
    gg,ll,snap,diag=guarded_append(key,rev,prior,pp,attrs,names,rows,set(),{},held_occurrences=held)
    need(any(group=={d} for group in gg) and ll.get(local_phone)==(d,)
         and not held&set(ll),"GUARD_PARTIAL_KEEP_VALID_RELATIONS")
    need(all(ll[v]==ms for v,ms in old_links.items()),"GUARD_PARTIAL_OLD_OWNER")
    emit("V7_APPEND_PARTIAL_RELATION_GUARD_SELF_TEST_PASS")
    emit("V7_APPEND_LONG_DOCUMENT_GUARD_SELF_TEST_PASS")
    emit("V7_APPEND_GUARD_SELF_TEST_PASS",scope="mock_algorithm",db_writes=False)


def partial_self_test():
    a,b,c,d=[(x,0,3) for x in "ABCD"]
    groups=[{a,b},{c}]
    names={m:"same" for m in (a,b,c,d)}
    anchors={a:{("phone_number","p")},b:{("phone_number","p")},
             c:{("phone_number","q")},d:{("phone_number","p"),("email","new")}}
    facts={m:dict(org=set(),role=set(),direct=set()) for m in names}
    scores={pair(a,d):.98,pair(b,d):.97}
    rev={"A":"hash-a","B":"hash-b","C":"hash-c","D":"hash-d"}
    candidates=[(0,False,False,True,["phone_number"]),(1,False,False,False,[])]
    def choose():return partial_admission({d},groups,anchors,facts,scores,names,rev,set(),candidates)
    need(choose()["index"]==0,"PARTIAL_REPEAT")
    rev["B"]="hash-a"
    need(choose() is None,"DUPLICATE_SOURCE")
    facts[d]["org"]={"team"};facts[a]["org"]={"team"}
    need(choose()["org_match"],"PARTIAL_ORG")
    anchors[c].add(("phone_number","p"))
    need(choose() is None,"SHARED_PHONE")
    anchors[c].remove(("phone_number","p"))
    anchors[d].add(("address","new-address"));anchors[a].add(("address","old-address"))
    need(choose() is None,"PARTIAL_CONFLICT")
    anchors[d].remove(("address","new-address"))
    scores.clear()
    need(choose() is None,"PARTIAL_NO_MODEL_SUPPORT")
    emit("V7_APPEND_PARTIAL_SELF_TEST_PASS",scope="mock_policy",db_writes=False)

def shadow_db(snapshots):
    """Exercise JSONB transaction and revision CAS in session-private temp
    table only. Never modify rag/vault/auth or persist synthetic documents.
    """
    import psycopg
    from dotenv import dotenv_values
    env=dotenv_values(Path.cwd()/".env")
    need(Path.cwd().name=="privacy-rag-e2e" and env.get("DB_HOST")=="127.0.0.1" and env.get("DB_PORT")=="5545" and env.get("POSTGRES_DB")=="aegisrag_v7_e2e","DB_TARGET_GUARD")
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
         user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(),current_setting('port')")
            # Docker port mapping can differ internally; fixed client endpoint above.
            need(cur.fetchone()[0]=="aegisrag_v7_e2e","DB_NAME_GUARD")
            cur.execute("SELECT version_num FROM public.alembic_version")
            need(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
            cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
            need(cur.fetchall()==[("BUILDING",)],"VERSION_GUARD")
            cur.execute("CREATE TEMP TABLE v7_append_shadow (id integer PRIMARY KEY, revision text NOT NULL, payload jsonb NOT NULL) ON COMMIT DROP")
            prev=snapshots[0]["snapshot_revision"]
            cur.execute("INSERT INTO pg_temp.v7_append_shadow VALUES (1,%s,%s::jsonb)",(prev,json.dumps(snapshots[0])))
            for snap in snapshots[1:]:
                rev=snap["snapshot_revision"]
                cur.execute("UPDATE pg_temp.v7_append_shadow SET revision=%s,payload=%s::jsonb WHERE id=1 AND revision=%s",(rev,json.dumps(snap),prev))
                need(cur.rowcount==1,"SHADOW_CAS")
                cur.execute("UPDATE pg_temp.v7_append_shadow SET revision='stale' WHERE id=1 AND revision=%s",(prev,))
                if rev!=prev:need(cur.rowcount==0,"SHADOW_STALE_ACCEPTED")
                cur.execute("SELECT revision,payload FROM pg_temp.v7_append_shadow WHERE id=1")
                got,payload=cur.fetchone()
                need(got==rev and payload==snap,"SHADOW_READBACK")
                prev=rev
        conn.rollback()
    emit("V7_APPEND_SHADOW_DB_PASS",transactions=len(snapshots)-1,persistent_db_writes=False,scope="PERSONAL_TEMP_TABLE_ONLY")


def locate_review_bundle(ready):
    """Locate the exact frozen comparison export, not a new fit or gold."""
    root=Path.home()/"aegis_private_audit"
    matches={}
    for path in root.rglob("*.json"):
        if not path.is_file() or path.stat().st_size>32_000_000:continue
        if not any(x in path.name.lower() for x in ("compar","dictionary","a187")):continue
        try:
            obj=json.loads(path.read_text())
            if (isinstance(obj,dict) and obj.get("schema")=="v7_a187_comparison_v1"
                    and obj.get("document_hashes")==ready and
                    "rank_guard_holder" in obj.get("candidates",{})
                    and all(obj.get(k) is False for k in ("db_writes","restore_authorized","external_transfer_approved"))):
                digest=hashlib.sha256(path.read_bytes()).hexdigest()
                matches.setdefault(digest,path)
        except (OSError,ValueError,TypeError):continue
    need(len(matches)==1,"REVIEW_BUNDLE_NOT_UNIQUE_USE_BUNDLE")
    return next(iter(matches.values()))


def pending_scope():
    from .v7_acl_runtime import target_guard
    import psycopg
    env=target_guard()
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
        user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT document_id,source_hash,privacy_status FROM rag.document_info ORDER BY document_id")
        states=cur.fetchall()
        cur.execute("""SELECT count(*) FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id
                       WHERE d.privacy_status<>'READY'""")
        need(cur.fetchone()[0]==0,"REVIEW_NONREADY_CHUNKS")
        cur.execute("""SELECT count(*) FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id
                       WHERE d.privacy_status<>'READY'""")
        need(cur.fetchone()[0]==0,"REVIEW_NONREADY_MENTIONS")
    return states


def real_review_rows(a,ready,states):
    """Actual detector output for pending documents. Never reviewer approval."""
    from .v7_document_review import detector_protection,review_items
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    from huggingface_hub import snapshot_download
    raw={}
    for line in a.documents.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            obj=json.loads(line);did=str(obj["id"])
            need(did not in raw,"REVIEW_DUP_SOURCE")
            raw[did]=obj["text"]
    need({d:r for d,r,s in states if s=="READY"}==ready,"REVIEW_BASE_SCOPE_DRIFT")
    pending=[(d,r) for d,r,s in states if s=="REVIEW_REQUIRED"]
    need(bool(pending),"NO_PENDING_REVIEW")
    manifest=read_manifest(Path.cwd()/"models/v7_model_release.json")
    need(manifest["revision"]=="8ff10e86137c4abb2f402a0fd91264b7c02f6404","REVIEW_MODEL_REV")
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(
        m["repo_id"],revision=m["revision"],allow_patterns=sorted(m["sha256"]),
        local_files_only=True,token=False))
    os.environ.update(PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",PII_SPANS_FILTER="0",
                      PII_NUM_THREADS=str(a.threads))
    detector=ContextValidatedOnepass(folder);extra=[]
    for did,rev in pending:
        need(did in raw and hashlib.sha256(raw[did].encode()).hexdigest()==rev,"REVIEW_SOURCE_DRIFT")
        text=raw[did]
        typed,masks,events=detector_protection(text,detector)
        items=review_items(text,typed,masks,events)
        extra.append((did,text,typed))
        emit("V7_REAL_REVIEW_INPUT",doc_id=did,typed_spans=len(typed),
             mentions=sum(e["label"]=="person" for e in typed),
             review_items=len(items),protected_intervals=len(masks),
             approved=False,persistent_db_writes=False)
    return extra


def validate_append_candidate(key,scope,prior,current):
    """Check actual serving-index data structures without enabling serving."""
    from .v7_retrieval_final_v3 import Registry
    from .v7_evidence_gate_lab import occurrence_index
    from .v7_reer_eval import pairs
    old_groups,old_links,_,old_names,_,old_snap=prior
    groups,links,attrs,names,_,snap=current
    rev={d:hashlib.sha256(t.encode()).hexdigest() for d,t,_ in scope}
    try:Registry(snap,scope,key,rev)
    except RuntimeError as exc:need(str(exc)=="REGISTRY_SCOPE","APPEND_DEFAULT_GUARD")
    else:raise RuntimeError("APPEND_SERVING_GUARD_MISSING")
    registry=Registry(snap,scope,key,rev,allow_append_preflight=True)
    mentions,occurrences=occurrence_index(snap,scope,key,rev)
    old=set(old_names)
    need({p for p in pairs(groups) if set(p)<=old}==pairs(old_groups),"APPEND_OLD_PAIR_DRIFT")
    need(all(links.get(v)==ms for v,ms in old_links.items()),"APPEND_OLD_OWNER_DRIFT")
    need(sum(map(len,mentions.values()))==len(names) and sum(map(len,occurrences.values()))==len(attrs),"APPEND_OCCURRENCE_DRIFT")
    return dict(documents=len(rev),groups=len(groups),mentions=len(names),
                attributes=len(attrs),pending=registry.counts["pending"],
                old_identity_pairs_preserved=True,old_owners_preserved=True,
                registry_validated=True,occurrence_index_validated=True,
                serving_guard_preserved=True)


def run(a):
    from . import v7_reer_bridge as J,v7_reer_eval as V
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    import benchmark_a187_finish as Z
    import benchmark_a187_scope as S
    from threadpoolctl import threadpool_limits
    B,H,G,I,F,P,D,C,R,E=S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
    need(V.sha(a.documents)==V.DOC_SHA and C.SHA==J.DATA_SHA and
         J.sha(a.checkpoint/"best.safetensors")==C.CK,"SOURCE_HASH")
    policies=json.loads((a.checkpoint/"policies.json").read_text())
    locked=dict(policies["unique_alias"])
    need(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"LOCKED_POLICIES")
    model={"locked_policies":policies}
    payload=json.loads(J.locate_payload(a.data).read_text())
    need(payload["base_revision"]==J.REV and payload["source_revision"]==E.REV,"PINNED_PAYLOAD")
    rows,key,ready=J.read_detected(a.documents)
    approved=None
    if a.approved_plan:
        from .v7_review_registry import committed_snapshot,source_index,prior_tuple
        from .v7_document_review import safe_spans
        from .v7_acl_runtime import target_guard
        import psycopg
        plan=json.loads(a.approved_plan.read_text())
        doc=plan["doc_id"];states_before=pending_scope()
        states={d:(r,st) for d,r,st in states_before}
        need(states.get(doc)==(plan["source_hash"],"REVIEW_REQUIRED"),"APPROVED_PLAN_SOURCE")
        base_snap=json.loads(a.prior.read_text());base_ready=source_index(base_snap)
        env=target_guard()
        with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",user="migration_user",
                             password=env["MIGRATION_PASSWORD"],connect_timeout=5) as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
            need(dict(cur.fetchall())==ready,"APPROVED_READY_DRIFT")
            prior_snap=committed_snapshot(cur,base_snap,rows,key,ready)
        need(prior_snap["snapshot_revision"]==plan["previous_revision"],"APPROVED_PRIOR_DRIFT")
        source=[json.loads(line) for line in a.documents.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        texts=[x["text"] for x in source if str(x["id"])==doc]
        need(len(texts)==1 and hashlib.sha256(texts[0].encode()).hexdigest()==plan["source_hash"],"APPROVED_TEXT_DRIFT")
        typed=safe_spans(plan["typed"],len(texts[0]),typed=True)
        need(typed==plan["typed"],"APPROVED_SPAN_DRIFT")
        new=(doc,texts[0],[dict(label=e["label"],start=e["start"],end=e["end"]) for e in typed])
        approved=(plan,base_snap,prior_snap,list(rows),new,states_before)
        rows=[r for r in rows if r[0] in base_ready]
        ready=base_ready
    if a.bundle is None:a.bundle=locate_review_bundle(ready)
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready and
         all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE_DRIFT")
    ref=bundle["candidates"]["rank_guard_holder"]
    rg=[set(map(tuple,g)) for g in ref["groups"]]
    rl={tuple(x["occurrence"]):tuple(sorted(map(tuple,x["mentions"]))) for x in ref["links"]}
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
    from .v7_homonym_audit import audit
    if approved is not None:
        _,_,_,current_rows,new,_=approved
        extra=[r for r in current_rows if r[0] not in ready]+[new]
        expected={}
    elif a.review_preflight:
        states_before=pending_scope()
        extra=real_review_rows(a,ready,states_before)
        expected={}
        emit("V7_REAL_REVIEW_PREFLIGHT_START",baseline_docs=len(rows),pending_docs=len(extra),
             synthetic_spans=False,approved=False)
    else:
        extra,expected=fixtures(rows,token)
        emit("V7_APPEND_FIXTURES",baseline_docs=len(rows),new_docs=len(extra),
             scenarios=[expected[d]["kind"] for d,_,_ in extra],synthetic_spans=True)
    fullrows=sorted(rows+extra,key=lambda x:x[0])
    with threadpool_limits(limits=a.threads):
        fit=J.train_gb(a,payload,model,own,token,refine,nodes_for,t4,suffix,S)
        d,b,docs,mapping=J.build(rows,own,t4,token,refine,nodes_for,suffix,model,B)
        full=row_manifest(docs,mapping)
        fingerprint=hashlib.sha256(json.dumps(dict(rows=sorted((v,sig) for v,(_,sig) in full.items()),
            checkpoint=C.CK,base=J.REV,train=C.SHA,policy=policies,pin=J.PIN,
            source={p.name:J.sha(p) for p in sorted(a.source.glob("*.py"))},bridge=J.sha(Path(J.__file__))),
            ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        cache=json.loads(a.score_cache.read_text())
        need(cache["fingerprint"]==fingerprint,"F2_CACHE_DRIFT")
        store=probabilities_by_occurrence(full,mapping,cache["probabilities"])
        _,_,edocs,emapping=J.build(extra,own,t4,token,refine,nodes_for,suffix,model,B)
        emit("V7_APPEND_F2_START",documents=len(edocs),relation_rows=len(emapping))
        eprobs=B.score(a,payload,edocs)
        newstore=probabilities_by_occurrence(row_manifest(edocs,emapping),emapping,eprobs)
        need(not set(store)&set(newstore),"NEW_OCCURRENCE_COLLISION")
        store.update(newstore)
        emit("V7_APPEND_F2_COMPLETE",new_rows=len(newstore),baseline_rows=len(full))
        append_diagnostics={}
        def infer(scope, label, previous=None):
            dd,bb,ds,mp=J.build(scope,own,t4,token,refine,nodes_for,suffix,model,B)
            probs=select_probs(row_manifest(ds,mp),mp,store)
            ranked=B.fill(dd,mp,probs)
            nn,ps,fs=C.design(dd,bb,suffix,"confidence")
            sc=C.scores_for(fit,(nn,ps,fs)) if ps else {}
            _,_,flags=D.repair(dd,ranked,suffix)
            flags["union"].update(set(dd["attrs"])-set(ranked))
            ev=F.Fusion(dd,suffix,flags["union"],nn,sc=sc,t=.3)
            screen=P.local_links(dd,bb,ev)["screened"];best=R.proposals(dd,"best_f1")
            strong,blocked,holder,_=S.occurrence_rules(dd,own,token,refine)
            links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
            h=E.cluster(nn,sc,.5,True);f=H.features(dd);obs=Z.filtered_evidence(dd,links,ev)
            groups,_=Z.graph(nn,sc,h,f,obs,.35,"rank",suffix)
            gs=[set(g) for g in groups.values()]
            ls={v:tuple(sorted(ms)) for v,ms in links.items()}
            V.validate(gs,ls,set(dd["nodes"]),dd["attrs"])
            if label=="baseline":
                need(set(map(frozenset,gs))==set(map(frozenset,rg)) and ls==rl,"FROZEN_PARITY")
            names={};profiles={}
            for did,text,es in scope:
                for e in es:
                    if e["label"]=="person":
                        x,y=e["start"],e["end"];m=(did,x,y)
                        names[m]=token(None,"person",text[x:y])[1]
                        profiles[m]=profile(text,x,y)
            scores={pair(*p):float(v) for p,v in sc.items()}
            core,final=resolve(gs,names,dd["attrs"],ls,scores,V.pairs(dd["local"].values()),scope)
            gg,ll,diag=final
            V.validate(gg,ll,set(names),dd["attrs"])
            rev={did:hashlib.sha256(text.encode()).hexdigest() for did,text,_ in scope}
            need(all(ready[d]==v for d,v in rev.items() if d in ready),"BASE_SOURCE_DRIFT")
            if previous is None:
                snap=snapshot(key,rev,gs,core,final)
            else:
                gg,ll,snap,details=guarded_append(key,rev,previous,final,dd["attrs"],names,scope,V.pairs(dd["local"].values()),scores)
                V.validate(gg,ll,set(names),dd["attrs"])
                append_diagnostics[label]=details
                emit("V7_APPEND_GUARD",scope=label,**details)
            emit("V7_APPEND_SCOPE_COMPLETE",scope=label,documents=len(scope),groups=len(gg),
                 pending=len(snap["pending"]),f2_recomputed=False,graph_recomputed=True)
            return gg,ll,dd["attrs"],names,profiles,snap
        if approved is not None:
            plan,base_snap,prior_snap,current_rows,new,states_before=approved
            base=infer(rows,"baseline")
            need(base_snap==base[-1],"PRIOR_SNAPSHOT_DRIFT")
            prev=prior_tuple(prior_snap,current_rows,key)
            nxt=infer(fullrows,"approved_append",prev)
            checks=validate_append_candidate(key,fullrows,prev,nxt)
            need(pending_scope()==states_before,"REVIEW_DB_STATE_CHANGED")
            atomic_json(a.out,dict(plan=plan,snapshot=nxt[-1],checks=checks,
                                   db_writes=False,target_gold_read=False))
            emit("V7_APPROVED_APPEND_RESULT",**checks)
            return
        if a.review_preflight:
            base=infer(rows,"baseline")
            prior=json.loads(a.prior.read_text())
            need(prior==base[-1],"PRIOR_SNAPSHOT_DRIFT")
            def sequence(additions,tag):
                prev=base;scope=list(rows);snaps=[prior];checks=[]
                for i,item in enumerate(additions,1):
                    scope=sorted(scope+[item],key=lambda x:x[0])
                    label=tag+"_"+str(i)
                    nxt=infer(scope,label,prev)
                    checks.append(dict(doc_id=item[0],**validate_append_candidate(key,scope,prev,nxt)))
                    emit("V7_REAL_REVIEW_APPEND_CHECK",sequence=tag,**checks[-1])
                    prev=nxt;snaps.append(nxt[-1])
                return prev,snaps,checks
            forward,snaps,checks=sequence(extra,"forward")
            reverse,_,reverse_checks=sequence(list(reversed(extra)),"reverse")
            parity=(set(map(frozenset,forward[0]))==set(map(frozenset,reverse[0]))
                    and forward[1]==reverse[1])
            if a.shadow_db:shadow_db(snaps)
            need(pending_scope()==states_before,"REVIEW_DB_STATE_CHANGED")
            result=dict(scope="ACTUAL_PENDING_DETECTOR_APPEND_PREFLIGHT",
                baseline_docs=len(rows),pending_docs=len(extra),checks=checks,
                reverse_checks=reverse_checks,order_parity=parity,
                shadow_db_tested=a.shadow_db,ner_inference_tested=True,new_f2_inference_tested=True,
                approved=False,actual_incremental_db_writer_tested=False,
                db_writes=False,serving_changed=False,external_calls=0,target_gold_read=False,
                append_diagnostics=append_diagnostics)
            atomic_json(a.out,result)
            emit("V7_REAL_REVIEW_PREFLIGHT_RESULT",**{k:v for k,v in result.items() if k not in ("append_diagnostics","checks","reverse_checks")})
            need(parity,"REVIEW_APPEND_ORDER_DRIFT")
            return
        scopes={
          "baseline":rows,
          "existing_append":sorted(rows+extra[:2],key=lambda x:x[0]),
          "new_people_append":sorted(rows+extra[:4],key=lambda x:x[0]),
          "all_append":sorted(rows+extra[:6],key=lambda x:x[0]),
          "new_people_first":sorted(rows+extra[2:6],key=lambda x:x[0]),
        }
        predictions={}
        predictions["baseline"]=infer(scopes["baseline"],"baseline")
        for label,parent in (("existing_append","baseline"),("new_people_append","existing_append"),
                             ("all_append","new_people_append"),("new_people_first","baseline")):
            predictions[label]=infer(scopes[label],label,predictions[parent])
        scopes["all_append_reverse"]=scopes["all_append"]
        predictions["all_append_reverse"]=infer(scopes["all_append"],"all_append_reverse",predictions["new_people_first"])
        scopes["partial_append"]=fullrows
        predictions["partial_append"]=infer(fullrows,"partial_append",predictions["all_append"])
        scopes["partial_first"]=sorted(rows+extra[6:],key=lambda x:x[0])
        predictions["partial_first"]=infer(scopes["partial_first"],"partial_first",predictions["baseline"])
        if a.shadow_db:
            shadow_db([predictions[k][-1] for k in ("baseline","existing_append","new_people_append","all_append","partial_append")])
    # Freeze all inference before accessing development reference labels.
    prior=json.loads(a.prior.read_text())
    need(prior["snapshot_revision"]==predictions["baseline"][-1]["snapshot_revision"],"PRIOR_SNAPSHOT_DRIFT")
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    need(set(truth)==set(predictions["baseline"][3]),"SPAN_DRIFT")
    ref=json.loads(V.locate_reference(a.reference).read_text())
    need(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REF_SOURCE")
    texts={doc:text for doc,text,_ in fullrows};owner={};gold_attrs={}
    for row in ref["rows"]:
        doc=str(row["doc_id"])
        if doc not in ready:continue
        for e in row["attributes"]:
            v=(doc,e["label"],e["start"],e["end"]);status=e["status"]
            need(status in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REF_STATUS")
            ps={truth[(doc,*m)] for m in e["owner_mentions"]} if status=="PERSON_ASSOCIATED" else set()
            need(status!="PERSON_ASSOCIATED" or len(ps)==1,"REF_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],token(None,v[1],texts[doc][v[2]:v[3]])[0])
    original_truth=dict(truth)
    for did,text,es in extra:
        ex=expected[did];m=ex["mention"]
        pid=truth[ex["source_mention"]] if ex["source_mention"] else "SYNTH_APPEND_"+ex["kind"]
        if ex["source_mention"] is None:need(pid not in original_truth.values(),"TEST_PID_COLLISION")
        truth[m]=pid
        for e in es:
            if e["label"]=="person":continue
            v=(did,e["label"],e["start"],e["end"]);owner[v]=pid
            gold_attrs[v]=(v[1],token(None,v[1],text[v[2]:v[3]])[0])
    need(truth[expected["H9001"]["mention"]]!=truth[expected["H9002"]["mention"]],"TEST_EXISTING_IDENTITIES")
    base=predictions["baseline"];base_pairs=V.pairs(base[0],True)
    base_pending_refs={p["mention_ref"] for p in base[-1]["pending"]}
    base_pending_mentions={(m["document_id"],m["start"],m["end"]) for m in base[-1]["mentions"]
                           if m["mention_ref"] in base_pending_refs}
    results={}
    for label,(gg,ll,attrs,names,profiles,snap) in predictions.items():
        t={m:truth[m] for m in names};ds={d for d,_,_ in scopes[label]}
        o={v:p for v,p in owner.items() if v[0] in ds};ga={v:gold_attrs[v] for v in o}
        z=V.score(gg,ll,t,o,attrs,ga)
        z["homonym"]=audit(names,gg,t,profiles)["same_name_cross_doc_pairs"]
        newpairs=V.pairs(gg,True)
        op={p for p in newpairs if all(m in original_truth for m in p)}
        removed=base_pairs-op;added=op-base_pairs
        old_delta=dict(added_false=sum(original_truth[x]!=original_truth[y] for x,y in added),
                       added_true=sum(original_truth[x]==original_truth[y] for x,y in added),
                       removed_true=sum(original_truth[x]==original_truth[y] for x,y in removed),
                       removed_false=sum(original_truth[x]!=original_truth[y] for x,y in removed))
        loc={m:g for g in gg for m in g};cases=[]
        for did,ex in expected.items():
            m=ex["mention"]
            if m not in t:continue
            g=loc[m];matches={x for x in t if x!=m and t[x]==t[m]}
            wrong={x for x in g if t[x]!=t[m]}
            # No new fixture contains a unique reference to the old ambiguous
            # VOC occurrences. Do not require those mentions to be linked.
            required=matches-base_pending_mentions
            cases.append(dict(doc_id=did,scenario=ex["kind"],correct_links=len((g-{m})&matches),
                              expected_links=len(matches),false_links=len(wrong),
                              required_links=len(required),correct_required_links=len((g-{m})&required),
                              exact_group=not wrong and (g-{m})==matches,
                              attribute_occurrences=sum(v[0]==did for v in attrs),
                              correct_owner_links=sum(v[0]==did and o.get(v)==t[m] and set(ms)=={m} for v,ms in ll.items())))
        # Pending is a snapshot-level status; it is not a confirmed identity.
        pend={x["mention_ref"] for x in snap["pending"]}
        pending_old=sum(x["mention_ref"] in pend and x["document_id"] in ready for x in snap["mentions"])
        delta=transition(base[-1],snap)
        lineage={k:len(v) if isinstance(v,list) else v for k,v in delta.items() if k not in ("from_revision","to_revision")}
        z.update(old_pair_delta=old_delta,new_cases=cases,pending=len(pend),pending_old=pending_old,
                 previously_pending_reclassified=len(base_pending_refs-pend),lineage=lineage)
        results[label]=z
        emit("V7_APPEND_SUMMARY",scope=label,er=z["identity_cross_doc"],homonym=z["homonym"],
             dictionary=z["dictionary_hypothesis_only"],ownership=z["ownership"],mixed_groups=z["mixed_groups"],
             old_pair_delta=old_delta,new_cases=cases,pending=len(pend),pending_old=pending_old,
             previously_pending_reclassified=z["previously_pending_reclassified"])
    strict_pass=all(z["mixed_groups"]==0 and z["old_pair_delta"]["added_false"]==0
                 and z["old_pair_delta"]["removed_true"]==0 and
                 z["previously_pending_reclassified"]==0 and
                 all(x["false_links"]==0 and x["correct_required_links"]==x["required_links"] and
                     x["correct_owner_links"]==x["attribute_occurrences"] for x in z["new_cases"])
                 for label,z in results.items() if label!="baseline")
    # Compare actual sequential append branches, not just one sorted recomputation.
    order_parity=(set(map(frozenset,predictions["all_append"][0]))==set(map(frozenset,predictions["all_append_reverse"][0]))
                  and predictions["all_append"][1]==predictions["all_append_reverse"][1])
    strict_pass=strict_pass and order_parity
    # The temporary table is a transaction smoke test, not the serving writer.
    atomic_json(a.out,dict(scope="A187_PLUS_SYNTHETIC_GUARDED_APPEND",results=results,strict_pass=strict_pass,order_parity=order_parity,append_diagnostics=append_diagnostics,shadow_db_tested=a.shadow_db,
             synthetic_spans=True,ner_inference_tested=False,new_f2_inference_tested=True,
             graph_recomputed=True,actual_incremental_db_writer_tested=False,db_writes=False,
             serving_changed=False,external_calls=0,independent_test=False))
    emit("V7_APPEND_GUARD_RESULT",strict_pass=strict_pass,order_parity=order_parity,shadow_db_tested=a.shadow_db,report=str(a.out),new_docs=len(extra),
         ner_inference_tested=False,actual_incremental_db_writer_tested=False,db_writes=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    home=Path.home();audit=home/"aegis_private_audit"
    p.add_argument("--self-test",action="store_true");p.add_argument("--bundle",type=Path)
    p.add_argument("--source",type=Path,default=home/"Downloads/a187_finish");p.add_argument("--data",type=Path)
    p.add_argument("--documents",type=Path,default=home/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--checkpoint",type=Path,default=audit/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=audit/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=audit/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--score-cache",type=Path,default=audit/"e2e_runtime/incremental_f2_scores_v1.json")
    p.add_argument("--out",type=Path)
    p.add_argument("--review-preflight",action="store_true")
    p.add_argument("--approved-plan",type=Path)
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    p.add_argument("--reference",type=Path)
    p.add_argument("--prior",type=Path,default=audit/"e2e_runtime/v7_er_candidate_snapshot_v1.json")
    p.add_argument("--shadow-db",action="store_true")
    a=p.parse_args();self_test();guard_self_test();partial_self_test()
    if a.self_test:return
    need(not(a.review_preflight and a.approved_plan),"REVIEW_MODE_CONFLICT")
    if a.approved_plan:need(a.out is not None and a.approved_plan.resolve().is_relative_to(audit.resolve()) and a.out.resolve()!=a.approved_plan.resolve(),"APPROVED_PLAN_PATH")
    if a.out is None:a.out=audit/"e2e_runtime"/("v7_real_review_append_preflight.json" if a.review_preflight else "v7_er_append_guard_v3.json")
    need((a.bundle is not None or a.review_preflight or a.approved_plan is not None) and all(x.resolve().is_relative_to(audit.resolve()) for x in (a.bundle,a.out,a.score_cache,a.prior) if x is not None)
         and a.out.resolve() not in {x.resolve() for x in (a.bundle,a.score_cache,a.prior) if x is not None}
         and 1<=a.threads<=8 and a.batch>0,"ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    from . import v7_reer_bridge as J
    with tempfile.TemporaryDirectory(prefix="v7-merge-trace-") as td:
        J.install_imports(a.source,Path(td));run(a)

if __name__=="__main__":main()
