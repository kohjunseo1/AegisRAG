"""Read-only A187 evidence ablation and synthetic long-document tests.
No Gold in candidate construction; never deploys, writes DB, or calls external APIs.
Different contact values are hypotheses, not confirmed different identities.
"""
import argparse
from collections import Counter, defaultdict
from itertools import combinations, zip_longest
import json
from pathlib import Path
import re

LABELS = {"phone_number", "email", "resident_registration_number"}
TOKEN = re.compile(r"<([A-Z_]+)_(?:[0-9a-f]{24}|[0-9a-f]{32})>")

def need(ok, code):
    if not ok:
        raise RuntimeError(code)

def emit(tag, **data):
    print(tag, json.dumps(data, sort_keys=True, ensure_ascii=False), flush=True)

def anchors_for(names, attrs, links):
    # A value seen with multiple normalized names is not an independent anchor.
    owners = defaultdict(set)
    for v, ms in links.items():
        if v in attrs and attrs[v][0] in LABELS:
            owners[attrs[v]].update(ms)
    allowed = {val for val, ms in owners.items()
               if len({names[m] for m in ms}) == 1}
    result = {m:set() for m in names}
    for v, ms in links.items():
        if len(ms) == 1 and attrs.get(v) in allowed:
            result[ms[0]].add(attrs[v])
    return result

def relation(a, b, anchors, profiles):
    x,y = anchors[a], anchors[b]
    shared = bool(x & y)
    disjoint = any({v for k,v in x if k==lab} and
                   {v for k,v in y if k==lab} and
                   not ({v for k,v in x if k==lab} & {v for k,v in y if k==lab})
                   for lab in LABELS)
    conflict = any(profiles[a][k] and profiles[b][k] and
                   not set(profiles[a][k]) & set(profiles[b][k])
                   for k in ("role","rank","org"))
    return shared, disjoint, conflict

def candidates(groups, anchors, links, names, profiles, mode):
    out=[]; diag=Counter()
    for group in groups:
        # Keep original groups without a competing anchor hypothesis unchanged.
        parts=[{m} for m in sorted(group) if anchors[m]]
        while True:
            pair=next(((i,j) for i,j in combinations(range(len(parts)),2)
                       if any(anchors[a]&anchors[b] for a in parts[i] for b in parts[j])),None)
            if pair is None:break
            i,j=pair;parts[i].update(parts.pop(j))
        if len(parts)<2 or not any(
            relation(a,b,anchors,profiles)[1]
            for i,j in combinations(range(len(parts)),2)
            for a in parts[i] for b in parts[j] if names[a]==names[b]):
            out.append(set(group));continue
        diag["competing_anchor_groups"]+=1
        rest=set(group)-set().union(*parts)
        # Each unanchored mention can attach only to a unique same-name,
        # same-document seed in this experimental variant.
        seeds=[set(p) for p in parts]
        for m in sorted(rest):
            hits=[i for i,p in enumerate(seeds)
                  if any(x[0]==m[0] and names[x]==names[m] for x in p)]
            if mode=="local_unique" and len(hits)==1:
                parts[hits[0]].add(m)
            else:
                parts.append({m})
        loc={m:i for i,p in enumerate(parts) for m in p}
        if any(len({loc[m] for m in ms if m in loc})>1 for ms in links.values()):
            diag["reverted_multi_owner_groups"]+=1
            out.append(set(group));continue
        diag["split_groups"]+=1;out.extend(parts)
    need(sum(map(len,out))==sum(map(len,groups)) and
         {m for g in out for m in g}=={m for g in groups for m in g},"PARTITION")
    return out,dict(diag)

def units(text):
    pos=0
    for m in TOKEN.finditer(text):
        yield from ((c,None) for c in text[pos:m.start()])
        yield m.group(),m.group(1)
        pos=m.end()
    yield from ((c,None) for c in text[pos:])

def paired_chunks(index, view, cap=600):
    # Candidate for pseudonymized RAG views, not an embedding-token limit.
    need(type(cap) is int and cap>0,"CAP")
    pairs=[]
    for a,b in zip_longest(units(index),units(view)):
        need(a is not None and b is not None and a[1]==b[1],"VIEW_PARITY")
        if a[1]=="PERSON":
            need(len(a[0])==33 and len(b[0])==41,"PERSON_FORMAT")
        else:
            need(a[0]==b[0],"VIEW_PARITY")
        need(max(len(a[0]),len(b[0]))<=cap,"ATOMIC_TOKEN_CAP")
        pairs.append((a[0],b[0]))
    out=[];i=0
    while i<len(pairs):
        j=i;nx=ny=0;boundary=None
        while j<len(pairs):
            x,y=pairs[j]
            if max(nx+len(x),ny+len(y))>cap:break
            nx+=len(x);ny+=len(y);j+=1
            if x==y and x.isspace() and max(nx,ny)>=cap*.7:boundary=j
        if j<len(pairs) and boundary is not None:j=boundary
        need(j>i,"NO_PROGRESS")
        out.append(("".join(x for x,_ in pairs[i:j]),"".join(y for _,y in pairs[i:j])))
        i=j
    for k,t in enumerate((index,view)):
        need("".join(c[k] for c in out)==t,"RECONSTRUCTION")
        need([m.group() for m in TOKEN.finditer(t)]==
             [m.group() for c in out for m in TOKEN.finditer(c[k])],"TOKEN_PARITY")
    need(all(max(map(len,c))<=cap for c in out),"CHUNK_CAP")
    return out

def self_test():
    a,b,c,d=[(x,0,3) for x in "ABCD"]
    names={m:"mock" for m in (a,b,c,d)}
    anchors={a:{("email","A")},b:{("email","A")},c:{("email","B")},d:set()}
    profiles={m:dict(role=[],rank=[],org=[]) for m in names}
    gs,diag=candidates([{a,b,c,d}],anchors,{},names,profiles,"strict")
    need({frozenset(g) for g in gs}=={frozenset((a,b)),frozenset((c,)),frozenset((d,))},"SPLIT_TEST")
    need(len(candidates([{a,b}],anchors,{},names,profiles,"strict")[0])==1,"PRESERVE_TEST")
    p="<PERSON_"+"a"*24+">";m="<PERSON_"+"b"*32+">";e="<EMAIL_"+"c"*24+">"
    cases=[]
    for n in (1001,5000,10000):
        for sep in ("","\n"," | "):
            ix="가"*590+p+sep+"나"*n+sep+e
            vw="가"*590+m+sep+"나"*n+sep+e
            cs=paired_chunks(ix,vw)
            cases.append(dict(chars=len(ix),chunks=len(cs),max_chars=max(max(map(len,c)) for c in cs)))
    need(paired_chunks("","")==[],"EMPTY")
    for x,y in (("abc","abd"),(p,e)):
        try:paired_chunks(x,y)
        except RuntimeError:pass
        else:raise AssertionError("DRIFT_ACCEPTED")
    emit("V7_HOMONYM_LAB_SELF_TEST_PASS")
    emit("V7_LONG_MOCK_RESULT",cases=cases,scope="pseudonymized_character_chunking_only",
         model_inference_tested=False,db_writes=False)

def run(a):
    from . import v7_reer_eval as V
    from .v7_person_profile import profile
    from .v7_homonym_audit import audit
    from .s2_pseudonymizer import make_hmac_token
    need(V.sha(a.documents)==V.DOC_SHA,"DOC_HASH")
    rows,key,ready=V.read_detected(a.documents)
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready
         and all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE_GUARD")
    r=bundle["candidates"]["rank_guard_holder"]
    groups=[set(map(tuple,g)) for g in r["groups"]]
    links={tuple(x["occurrence"]):tuple(sorted(map(tuple,x["mentions"]))) for x in r["links"]}
    names={};attrs={};profiles={};texts={}
    for did,text,es in rows:
        texts[did]=text
        for e in es:
            lab,s,b=e["label"],e["start"],e["end"]
            tok,norm=make_hmac_token(key,lab,text[s:b])
            if lab=="person":
                names[did,s,b]=norm;profiles[did,s,b]=profile(text,s,b)
            else:attrs[did,lab,s,b]=(lab,tok)
    V.validate(groups,links,set(names),attrs)
    anchors=anchors_for(names,attrs,links)
    variants={"baseline":(groups,{})}
    for mode in ("strict","local_unique"):
        variants[mode]=candidates(groups,anchors,links,names,profiles,mode)
        V.validate(variants[mode][0],links,set(names),attrs)
    # Freeze all candidate predictions before reading evaluation labels.
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(d,e["start"],e["end"]):e["person_id"] for d in ready for e in pg[d]}
    need(set(truth)==set(names),"SPAN_DRIFT")
    ref=json.loads(V.locate_reference(a.reference).read_text())
    need(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REF_SOURCE")
    owner={};gold_attrs={}
    for row in ref["rows"]:
        d=str(row["doc_id"])
        if d not in ready:continue
        for e in row["attributes"]:
            v=(d,e["label"],e["start"],e["end"])
            status=e["status"]
            need(status in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REF_STATUS")
            ps={truth[(d,*m)] for m in e["owner_mentions"]} if status=="PERSON_ASSOCIATED" else set()
            need(status!="PERSON_ASSOCIATED" or len(ps)==1,"REF_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],make_hmac_token(key,v[1],texts[d][v[2]:v[3]])[0])
    by_name=defaultdict(list)
    for m,n in names.items():by_name[n].append(m)
    membership={m:i for i,g in enumerate(groups) for m in g}
    evidence=defaultdict(Counter);mixed=[]
    for ms in by_name.values():
        if len({truth[m] for m in ms})<2:continue
        for x,y in combinations(sorted(ms),2):
            if x[0]==y[0]:continue
            same=truth[x]==truth[y];linked=membership[x]==membership[y]
            bucket="tp" if same and linked else "fn" if same else "fp" if linked else "tn"
            shared,disjoint,conflict=relation(x,y,anchors,profiles)
            evidence[bucket].update({"pairs":1,"both_anchored":bool(anchors[x] and anchors[y]),
                                      "shared_anchor":shared,"disjoint_same_type":disjoint,
                                      "profile_conflict":conflict,"neither_anchored":not(anchors[x] or anchors[y])})
    for g in groups:
        if len({truth[m] for m in g})<2:continue
        c=Counter()
        for x,y in combinations(sorted(g),2):
            if truth[x]==truth[y]:continue
            shared,disjoint,conflict=relation(x,y,anchors,profiles)
            c.update({"false_pairs":1,"same_name":names[x]==names[y],"shared_anchor":shared,
                      "disjoint_same_type":disjoint,"both_anchored":bool(anchors[x] and anchors[y]),
                      "profile_conflict":conflict})
        mixed.append(dict(mentions=len(g),gold_people=len({truth[m] for m in g}),**dict(c)))
    results={}
    for name,(gs,diag) in variants.items():
        z=V.score(gs,links,truth,owner,attrs,gold_attrs)
        z["homonym"]=audit(names,gs,truth,profiles)["same_name_cross_doc_pairs"]
        z["diagnostics"]=diag;results[name]=z
    need(results["baseline"]["homonym"]["fp"]==38 and
         results["baseline"]["identity_cross_doc"]["fp"]==46,"BASELINE_DRIFT")
    emit("V7_HOMONYM_EVIDENCE_RESULT",evidence={k:dict(v) for k,v in evidence.items()},
         mixed_group_details=mixed,anchored_mentions=sum(bool(x) for x in anchors.values()),
         results=results,scope="A187_full_development_only",prefix_tested=False,
         db_writes=False,external_calls=0,restore_authorized=False,independent_test=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--bundle",type=Path)
    p.add_argument("--documents",type=Path,default=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--reference",type=Path)
    a=p.parse_args()
    self_test()
    if not a.self_test:
        need(a.bundle is not None and a.bundle.resolve().is_relative_to((Path.home()/"aegis_private_audit").resolve()),"BUNDLE_PATH")
        run(a)

if __name__=="__main__":main()
