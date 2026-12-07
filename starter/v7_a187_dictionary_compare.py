"""A187 READY comparison using one frozen F2 pass and existing GB fit.
No target Gold in inference, no target training, no DB writes or HCX.
The direct GB partition is explicitly named; do not claim parity with the
historical fixed rank-guard variant without verifying that source.
"""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from collections import defaultdict
from .v7_reer_bridge import (HOME,AUDIT,DATA_SHA,REV,require,sha,emit,
    install_imports,locate_payload,read_detected,build,train_gb)
from . import v7_reer_eval as V
from .v7_homonym_audit import audit
from .v7_person_profile import profile

def run(a):
    import benchmark_a187_finish as Z
    import benchmark_a187_scope as S
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from .s2_pseudonymizer import make_hmac_token
    from threadpoolctl import threadpool_limits
    B,H,G,I,F,P,D,C,R,E=S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
    require(C.SHA==DATA_SHA and sha(a.checkpoint/"best.safetensors")==C.CK,"CHECKPOINT_HASH")
    policies=json.loads((a.checkpoint/"policies.json").read_text())
    locked=dict(policies["unique_alias"])
    require(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"LOCKED_POLICIES")
    model={"locked_policies":policies}
    p=json.loads(locate_payload(a.data).read_text())
    require(p["base_revision"]==REV and p["source_revision"]==E.REV,"PINNED_TRAIN_PAYLOAD")
    rows,key,ready=read_detected(a.documents)
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(AUDIT/"source_cache/team4"/E.REV,False)
    with threadpool_limits(limits=a.threads):
        fit=train_gb(a,p,model,own,token,refine,nodes_for,t4,suffix,S)
        d,b,docs,mapping=build(rows,own,t4,token,refine,nodes_for,suffix,model,B)
        emit("V7_REER_F2_START", documents=len(docs), relation_rows=len(mapping))
        probs=B.score(a,p,docs)
        ranked=B.fill(d,mapping,probs)
        n,ps,fs=C.design(d,b,suffix,"confidence")
        sc=C.scores_for(fit,(n,ps,fs)) if ps else {}
        _,_,flags=D.repair(d,ranked,suffix)
        flags["union"].update(set(d["attrs"])-set(ranked))
        ev=F.Fusion(d,suffix,flags["union"],n,sc=sc,t=.3)
        screen=P.local_links(d,b,ev)["screened"]
        best=R.proposals(d,"best_f1")
        strong,blocked,holder,_=S.occurrence_rules(d,own,token,refine)
        choices=S.choose(screen,best,strong,blocked,holder)
        require("screened_scope_rescue" in choices,"SCREENED_POLICY_NOT_FOUND")
        links=choices["best_holder_rescue"]
        screened=choices["screened_scope_rescue"]
        h=E.cluster(n,sc,.5,True)
        f=H.features(d)
        obs=Z.filtered_evidence(d,links,ev)
        groups,diag=Z.graph(n,sc,h,f,obs,.35,"rank",suffix)


    # Freeze every prediction before reading Gold. Keep the existing DB as an
    # independent baseline because manual review changed READY coverage.
    def as_groups(gs):
        return [set(g) for g in (gs.values() if isinstance(gs,dict) else gs)]
    old,old_links,old_tokens=V.read_baseline(ready)
    attrs=d["attrs"];detected=set(d["nodes"])
    require(all(attrs.get(v)==(v[1],t) for v,t in old_tokens.items()),"BASELINE_TOKEN_DRIFT")
    variants={"stored_current":(old,old_links),
              "rank_guard_holder":(as_groups(groups),links),
              "rank_guard_screened_ownership":(as_groups(groups),screened),
              "gb_cluster_holder":(as_groups(h),links),
              "gb_cluster_screened":(as_groups(h),screened)}
    for gs,ls in variants.values():V.validate(gs,ls,detected,attrs)
    names={};profiles={};texts={}
    for doc,text,es in rows:
        texts[doc]=text
        for e in es:
            if e["label"]=="person":
                s,t=e["start"],e["end"];m=(doc,s,t)
                names[m]=make_hmac_token(key,"person",text[s:t])[1];profiles[m]=profile(text,s,t)
    require(set(names)==detected,"NAME_SCOPE")
    # Gold evaluation only; never modify group predictions from this point.
    persons=V.EVAL/"holdout_persons_gold.jsonl"
    require(sha(a.documents)==V.DOC_SHA and sha(persons)==V.PERSON_SHA,"GOLD_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(persons)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    ref=json.loads(V.locate_reference(a.reference).read_text())
    require(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REFERENCE_SOURCE")
    refs={str(x["doc_id"]):x["attributes"] for x in ref["rows"]}
    owner={};gold_attrs={}
    for doc in ready:
        local={(e["start"],e["end"]):e["person_id"] for e in pg[doc]}
        for e in refs[doc]:
            v=(doc,e["label"],e["start"],e["end"]);st=e["status"]
            require(st in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REFERENCE_STATUS")
            ps={local[tuple(m)] for m in e["owner_mentions"]} if st=="PERSON_ASSOCIATED" else set()
            require(st!="PERSON_ASSOCIATED" or len(ps)==1,"REFERENCE_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],make_hmac_token(key,v[1],texts[doc][v[2]:v[3]])[0])
    results={}
    for mode,(gs,ls) in variants.items():
        results[mode]=V.score(gs,ls,truth,owner,attrs,gold_attrs)
        hh=audit(names,gs,truth,profiles)
        results[mode]["homonym"]=hh["same_name_cross_doc_pairs"]
        results[mode]["mixed_group_details"]=hh["mixed_group_details"]
    # Private candidate bundle: all are provisional and never authorized.
    payload=dict(schema="v7_a187_comparison_v1",document_hashes=ready,
        external_transfer_approved=False,restore_authorized=False,db_writes=False,
        candidates={m:dict(groups=[sorted(g) for g in gs],
            links=[dict(occurrence=v,mentions=sorted(ms),value_token=attrs[v][1],status="PROVISIONAL")
                   for v,ms in sorted(ls.items())]) for m,(gs,ls) in variants.items()})
    a.out.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(a.out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(payload,f,ensure_ascii=False)
    emit("V7_A187_DICTIONARY_COMPARE_RESULT",documents=len(ready),excluded_documents=187-len(ready),
         mention_span=V.metric(len(detected&set(truth)),len(detected-set(truth)),len(set(truth)-detected)),
         attribute_span=V.metric(len(set(attrs)&set(owner)),len(set(attrs)-set(owner)),len(set(owner)-set(attrs))),
         results=results,scope="A187_READY_DEVELOPMENT",ownership_reference="provisional",
         role_gold_available=False,independent_test=False,db_writes=False,external_calls=0,
         candidate_bundle=str(a.out))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",type=Path,default=HOME/"Downloads/a187_finish")
    p.add_argument("--data",type=Path)
    p.add_argument("--documents",type=Path,default=V.EVAL/"holdout_labeled.jsonl")
    p.add_argument("--reference",type=Path)
    p.add_argument("--checkpoint",type=Path,default=AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--out",type=Path,default=AUDIT/"e2e_runtime"/("a187_dictionary_compare_"+str(time.time_ns())+".json"))
    p.add_argument("--threads",type=int,default=4)
    p.add_argument("--batch",type=int,default=8)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    V.self_test()
    from .v7_homonym_audit import self_test
    self_test()
    if a.self_test:return
    a.allow_download=False
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    require(1<=a.threads<=8 and a.batch>0 and a.out.resolve().is_relative_to(AUDIT.resolve()) and not a.out.exists(),"ARGUMENT_GUARD")
    require(sha(a.documents)==V.DOC_SHA,"DOCUMENT_HASH")
    with tempfile.TemporaryDirectory(prefix="a187-dictionary-") as td:
        install_imports(a.source,Path(td))
        import benchmark_a187_finish as Z
        Z.self_test()
        run(a)

if __name__=="__main__":main()
