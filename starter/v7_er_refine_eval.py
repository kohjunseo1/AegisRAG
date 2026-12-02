"""Compare evidence-constrained refinements of the current ER partition.
Read-only, no RE/ER model rerun. Existing ownership links are unchanged.
No labels or dataset identifiers in the decision rule; no confirmed identity.
"""
import argparse
from collections import defaultdict, Counter
from itertools import combinations
import json
import time

STRONG="resident_registration_number"
CONTACT={"phone_number","email"}
TYPES={STRONG,*CONTACT,"account_number","card_number"}

def refine(groups, links, attrs, names, mode):
    """Preserve within-document clusters as atoms. Cross-document constraints
    use only directly attributed, single-mention identifiers.
    A missing value is unknown, not conflict. Different contact values alone
    are not exclusive identifiers; multi-channel conflict is experimental.
    """
    if mode=="existing":return [set(g) for g in groups],{}
    evidence=defaultdict(lambda:defaultdict(set))
    for v,ms in links.items():
        label,token=attrs[v]
        if label in TYPES and len(ms)==1:evidence[ms[0]][label].add(token)
    stats=Counter();out=[]
    for group in groups:
        by_doc=defaultdict(set)
        for m in group:by_doc[m[0]].add(m)
        atoms=[by_doc[k] for k in sorted(by_doc)]
        profiles=[]
        for atom in atoms:
            z=defaultdict(set)
            for m in atom:
                for l,vs in evidence[m].items():z[l].update(vs)
            profiles.append(z)
        def compare(i,j):
            a,b=profiles[i],profiles[j]
            shared={l for l in TYPES if a[l]&b[l]}
            different={l for l in TYPES if a[l] and b[l] and not a[l]&b[l]}
            # RRN only when both sides have exactly one directly attributed value.
            rrn_conflict=STRONG in different and len(a[STRONG])==len(b[STRONG])==1
            multi_conflict=len(different&CONTACT)>=2 and not shared
            conflict=rrn_conflict or (mode!="rrn_conflict" and multi_conflict)
            exact=bool({names[m] for m in atoms[i]}&{names[m] for m in atoms[j]})
            score=3*int(STRONG in shared)+2*len(shared&CONTACT)+len(shared- CONTACT-{STRONG})
            # Require independent identifier support; same name or similar role alone is not an edge.
            support=STRONG in shared or len(shared)>=2 or (exact and bool(shared&CONTACT))
            return conflict,support,score
        pairs={(i,j):compare(i,j) for i,j in combinations(range(len(atoms)),2)}
        bad={ij for ij,(c,s,v) in pairs.items() if c}
        stats["conflict_pairs"]+=len(bad)
        if mode!="support_only" and not bad:
            out.append(set(group));continue
        if len(atoms)<2:out.append(set(group));continue
        clusters={i:{i} for i in range(len(atoms))}
        owner={i:i for i in clusters}
        for (i,j),(conflict,support,score) in sorted(pairs.items(),key=lambda x:(-x[1][2],x[0])):
            if conflict or not support:continue
            a,b=owner[i],owner[j]
            if a==b:continue
            if any(tuple(sorted((x,y))) in bad for x in clusters[a] for y in clusters[b]):continue
            clusters[a].update(clusters.pop(b))
            for k in clusters[a]:owner[k]=a
        parts=[set().union(*(atoms[i] for i in c)) for c in clusters.values()]
        stats["split_groups"]+=len(parts)>1
        stats["extra_groups"]+=len(parts)-1
        out.extend(parts)
    return out,dict(stats)

def self_test():
    a,b,c=("A",0,3),("B",0,3),("C",0,3)
    x,y,z=("A",STRONG,4,17),("B",STRONG,4,17),("C",STRONG,4,17)
    names={m:"same" for m in (a,b,c)}
    links={x:(a,),y:(b,),z:(c,)}
    attrs={x:(STRONG,"one"),y:(STRONG,"two"),z:(STRONG,"one")}
    gs,diag=refine([{a,b,c}],links,attrs,names,"rrn_conflict")
    assert {frozenset(g) for g in gs}=={frozenset({a,c}),frozenset({b})}
    assert diag["split_groups"]==1
    assert refine([{a,b}],{}, {},names,"rrn_conflict")[0]==[{a,b}]
    assert len(refine([{a,b}],{}, {},names,"support_only")[0])==2
    # Shared phone alone with different names cannot create a new link.
    print("V7_ER_REFINE_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--self-test",action="store_true");a=p.parse_args()
    self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    from .v7_person_profile import profile
    from .v7_homonym_audit import audit
    documents=E.EVAL/"holdout_labeled.jsonl";persons=E.EVAL/"holdout_persons_gold.jsonl"
    E.require(E.sha(documents)==E.DOC_SHA,"SOURCE_HASH")
    start=time.perf_counter()
    rows,key,ready=read_detected(documents)
    groups,links,tokens=E.read_baseline(ready)
    detected=set();attrs={};names={};profiles={}
    for doc,text,es in rows:
        for e in es:
            lab,s,t=e["label"],e["start"],e["end"]
            tok,norm=make_hmac_token(key,lab,text[s:t])
            if lab=="person":
                m=(doc,s,t);detected.add(m);names[m]=norm;profiles[m]=profile(text,s,t)
            else:attrs[(doc,lab,s,t)]=(lab,tok)
    E.require(all(attrs.get(v)==(v[1],t) for v,t in tokens.items()),"TOKEN_DRIFT")
    variants={};diagnostics={}
    for mode in ("existing","rrn_conflict","multi_conflict","support_only"):
        variants[mode],diagnostics[mode]=refine(groups,links,attrs,names,mode)
        E.validate(variants[mode],links,detected,attrs)
    # Gold access starts here. Reuse the existing historical scorer and references.
    E.require(E.sha(persons)==E.PERSON_SHA,"PERSON_GOLD_HASH")
    pg={str(x["id"]):x["persons"] for x in E.jsonl(persons)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    try:ref_path=E.locate_reference(None)
    except RuntimeError as exc:
        if str(exc)!="OWNERSHIP_REFERENCE_NOT_FOUND_USE_REFERENCE":raise
        ref_path=None
    owner={};gold_attrs={};identity={}
    if ref_path:
        ref=json.loads(ref_path.read_text())
        E.require(ref["document_sha256"]==E.DOC_SHA and ref["person_gold_sha256"]==E.PERSON_SHA,"REFERENCE_SOURCE")
        refs={str(x["doc_id"]):x["attributes"] for x in ref["rows"]}
        texts={d:t for d,t,_ in rows}
        for doc in ready:
            local={(e["start"],e["end"]):e["person_id"] for e in pg[doc]}
            for e in refs[doc]:
                v=(doc,e["label"],e["start"],e["end"]);st=e["status"]
                E.require(st in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REFERENCE_STATUS")
                ps={local[tuple(m)] for m in e["owner_mentions"]} if st=="PERSON_ASSOCIATED" else set()
                E.require(st!="PERSON_ASSOCIATED" or len(ps)==1,"REFERENCE_OWNER")
                owner[v]=next(iter(ps)) if ps else None
                gold_attrs[v]=(v[1],make_hmac_token(key,v[1],texts[doc][v[2]:v[3]])[0])
        identity={mode:E.score(gs,links,truth,owner,attrs,gold_attrs) for mode,gs in variants.items()}
    else:
        true_groups=defaultdict(set)
        for m,pid in truth.items():true_groups[pid].add(m)
        for mode,gs in variants.items():
            out={"groups":len(gs),"mixed_groups":sum(len({truth[m] for m in g if m in truth})>1 for g in gs)}
            for cross in (False,True):
                g=E.pairs(true_groups.values(),cross);pred=E.pairs(gs,cross)
                out["identity_cross_doc" if cross else "identity_all"]=E.metric(len(g&pred),len(pred-g),len(g-pred))
            identity[mode]=out

    homonym={mode:audit(names,gs,truth,profiles)["same_name_cross_doc_pairs"] for mode,gs in variants.items()}
    print("V7_ER_REFINE_RESULT",json.dumps(dict(documents=len(ready),identity=identity,homonym=homonym,
          diagnostics=diagnostics,ownership_reference_available=bool(ref_path),
          db_writes=False,external_calls=0,independent_test=False,seconds=round(time.perf_counter()-start,3)),
          ensure_ascii=False),flush=True)

if __name__=="__main__":main()
