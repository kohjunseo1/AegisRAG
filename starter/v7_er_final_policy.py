"""Frozen A187 development policy: Core + abstention + provisional candidates.
Pure policy/snapshot functions are reusable; the CLI is a pinned read-only A187 adapter.
Snapshots are NOT serving authorization or persistent identity IDs.
"""
import argparse
from collections import defaultdict
from itertools import combinations
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
from .v7_homonym_weak_assignment import (
    need, pair, atomic_json, row_manifest, structural, actor_evidence,
    anchored_graph, weak_assignment, weak_test,
)

POLICY="v7_core_unresolved_v1"

def resolve(groups,names,attrs,links,scores,local_pairs,rows):
    facts,negative=structural(rows,names,attrs)
    facts=actor_evidence(rows,facts,names)
    core=anchored_graph(groups,names,attrs,links,scores,local_pairs,facts,negative,"core")
    final=weak_assignment(groups,core,names,attrs,links,local_pairs,facts,negative,rows,scores,"unresolved")
    return core,final

def scoped(key,kind,value):
    payload=json.dumps([kind,value],ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    return hmac.new(key,payload,hashlib.sha256).hexdigest()

def snapshot(key, revisions, baseline, core, final):
    """Map candidate part indices to versioned, explicit final membership references."""
    cg,_,_=core
    fg,links,diag=final
    members={m for g in fg for m in g}
    need(len(members)==sum(map(len,fg)),"PARTITION_DUPLICATE")
    need(members=={m for g in baseline for m in g} and all(m[0] in revisions for m in members),"SNAPSHOT_SCOPE")
    def mention(m):
        return scoped(key,"mention",[m[0],revisions[m[0]],m[1],m[2]])
    ids={m:mention(m) for m in members}
    records={};loc={}
    for group in fg:
        mid=sorted(ids[m] for m in group)
        gid=scoped(key,"group_revision",[POLICY,mid])
        need(gid not in records,"DUP_GROUP")
        records[gid]=dict(group_revision=gid,status="RESOLVED_HYPOTHESIS",
             mention_refs=mid,restore_authorized=False)
        for m in group:loc[m]=gid
    pending={}
    for dec in diag.get("decisions",[]):
        m=tuple(dec["mention"])
        need(m in members and len(records[loc[m]]["mention_refs"])==1,"UNRESOLVED_NOT_ISOLATED")
        need(ids[m] not in pending,"DUP_PENDING")
        component=next(g for g in baseline if m in g)
        parts=[set(q) for q in cg if q&component]
        need(all(q<=component for q in parts),"CORE_SCOPE")
        held={tuple(d["mention"]) for d in diag.get("decisions",[]) if tuple(d["mention"]) in component}
        targets=[]
        for item in dec["candidates"]:
            i=item["part"]
            need(0<=i<len(parts),"CANDIDATE_INDEX")
            nonheld=parts[i]-held
            target={loc[x] for x in nonheld}
            need(len(target)==1 and loc[m] not in target,"CANDIDATE_TARGET")
            gid=next(iter(target))
            targets.append(dict(group_revision=gid,template_similarity=item["template_similarity"],
                max_gb=item["max_gb"],preferred=i==dec["preferred"],status="PROVISIONAL_ONLY"))
        need(len({t["group_revision"] for t in targets})>=2,"COMPETING_TARGETS")
        records[loc[m]]["status"]="UNRESOLVED"
        pending[ids[m]]=dict(mention_ref=ids[m],group_revision=loc[m],
            reason="COMPETING_CORES_INSUFFICIENT_IDENTITY_EVIDENCE",
            candidates=targets,restore_authorized=False)
    ownership=[]
    for v,ms in sorted(links.items()):
        owners={loc[m] for m in ms}
        need(len(owners)==1,"CROSS_GROUP_OWNERSHIP")
        gid=next(iter(owners))
        need(records[gid]["status"]!="UNRESOLVED","UNRESOLVED_ATTRIBUTE_INHERITANCE")
        ownership.append(dict(occurrence_ref=scoped(key,"attribute_occurrence",[v[0],revisions[v[0]],v[1],v[2],v[3]]),
             mention_refs=sorted(ids[m] for m in ms),group_revision=gid))
    # This content-addressed revision changes when source or partition changes.
    # Pending candidate references are version-scoped; never persist as a PID.
    source_index=[dict(document_id=did,source_hash=rev) for did,rev in sorted(revisions.items())]
    mentions=[dict(mention_ref=ids[m],document_id=m[0],source_hash=revisions[m[0]],start=m[1],end=m[2]) for m in sorted(members)]
    payload=dict(schema="v7_er_candidate_snapshot_v1",policy=POLICY,
        source_index=source_index,mentions=mentions,groups=[records[g] for g in sorted(records)],
        pending=[pending[m] for m in sorted(pending)],ownership=ownership,
        restore_authorized=False,serving_changed=False,db_writes=False,
        identity_ids_persistent=False,external_transfer_approved=False)
    payload["snapshot_revision"]=scoped(key,"snapshot",payload)
    return payload

def transition(old,new):
    """Describe overlap lineage after recomputation, never update in place.
    A modified document's old mention refs are deliberately invalidated.
    """
    need(old["schema"]==new["schema"]=="v7_er_candidate_snapshot_v1","SCHEMA")
    before={x["group_revision"]:set(x["mention_refs"]) for x in old["groups"]}
    after={x["group_revision"]:set(x["mention_refs"]) for x in new["groups"]}
    bidx={m:g for g,ms in before.items() for m in ms}
    aidx={m:g for g,ms in after.items() for m in ms}
    shared=bidx.keys()&aidx.keys()
    edges=defaultdict(int)
    for m in shared:edges[bidx[m],aidx[m]]+=1
    old_pending={p["mention_ref"]:p for p in old["pending"]}
    new_pending={p["mention_ref"]:p for p in new["pending"]}
    # Removed pending refs are not automatically confirmed. A fresh candidate
    # snapshot and serving gate must assess the new evidence independently.
    return dict(from_revision=old["snapshot_revision"],to_revision=new["snapshot_revision"],
        unchanged_mentions=len(shared),removed_mentions=len(bidx.keys()-aidx.keys()),
        added_mentions=len(aidx.keys()-bidx.keys()),
        invalidated_group_revisions=sorted(before.keys()-after.keys()),
        new_group_revisions=sorted(after.keys()-before.keys()),
        overlap_lineage=[dict(old_group=a,new_group=b,shared_mentions=n) for (a,b),n in sorted(edges.items())],
        pending_removed_or_reclassified=sorted(old_pending.keys()-new_pending.keys()),
        pending_added=sorted(new_pending.keys()-old_pending.keys()),
        pending_retained=sorted(old_pending.keys()&new_pending.keys()),
        automatic_identity_confirmation=False,db_writes=False)

def self_test():
    weak_test()
    key=b"\x01"*32
    a,b,c,d=[(x,0,3) for x in "ABCD"]
    rev={x:"r1" for x in "ABC"}
    base=[{a,b,c}]
    cores=([{a,c},{b}],{}, {})
    dec=dict(mention=list(c),original=0,preferred=1,status="PROVISIONAL_ONLY",
             candidates=[dict(part=1,template_similarity=1.,max_gb=.9),
                         dict(part=0,template_similarity=.1,max_gb=.9)])
    final=([{a},{b},{c}],{},dict(decisions=[dec],unresolved_mentions=1))
    one=snapshot(key,rev,base,cores,final)
    need(len(one["pending"])==1 and len(one["groups"])==3,"PENDING_SNAPSHOT")
    need(sum(x["status"]=="UNRESOLVED" for x in one["groups"])==1,"PENDING_STATE")
    need(not one["restore_authorized"] and all(not x["restore_authorized"] for x in one["groups"]),"RESTORE_GUARD")
    # Mock a downstream recomputation after new independent evidence:
    # the revised hypothesis includes c with b, not a manual production merge.
    two=snapshot(key,{**rev,"D":"r1"},[{a,b,c,d}],([{a},{b,c,d}],{},{}),([{a},{b,c,d}],{},{}))
    ch=transition(one,two)
    need(ch["unchanged_mentions"]==3 and ch["added_mentions"]==1 and
         len(ch["pending_removed_or_reclassified"])==1 and not ch["automatic_identity_confirmation"],"ADD_LINEAGE")
    three=snapshot(key,{**rev,"B":"r2"},base,cores,final)
    ch=transition(one,three)
    need(ch["removed_mentions"]==1 and ch["added_mentions"]==1 and ch["unchanged_mentions"]==2,"UPDATE_INVALIDATION")
    four=snapshot(key,{"A":"r1","C":"r1"},[{a,c}],([{a,c}],{},{}),([{a,c}],{},{}))
    need(transition(one,four)["removed_mentions"]==1,"DELETE_LINEAGE")
    print("V7_FINAL_POLICY_SELF_TEST_PASS",json.dumps(dict(scope="policy_and_snapshot_mock_only",
         actual_incremental_recomputation_tested=False,db_writes=False)),flush=True)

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
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready and
         all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE_DRIFT")
    ref=bundle["candidates"]["rank_guard_holder"]
    rg=[set(map(tuple,g)) for g in ref["groups"]]
    rl={tuple(x["occurrence"]):tuple(sorted(map(tuple,x["mentions"]))) for x in ref["links"]}
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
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
        probs=cache["probabilities"]
        need(len(probs)==len(mapping) and all(len(probs[i])==len(ms) and
             all(isinstance(x,(float,int)) and 0<=x<=1 for x in probs[i])
             for i,(_,ms,_) in mapping.items()),"F2_CACHE_SHAPE")
        ranked=B.fill(d,mapping,probs)
        n,ps,fs=C.design(d,b,suffix,"confidence")
        sc=C.scores_for(fit,(n,ps,fs)) if ps else {}
        _,_,flags=D.repair(d,ranked,suffix)
        flags["union"].update(set(d["attrs"])-set(ranked))
        ev=F.Fusion(d,suffix,flags["union"],n,sc=sc,t=.3)
        screen=P.local_links(d,b,ev)["screened"];best=R.proposals(d,"best_f1")
        strong,blocked,holder,_=S.occurrence_rules(d,own,token,refine)
        links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
        h=E.cluster(n,sc,.5,True);f=H.features(d);obs=Z.filtered_evidence(d,links,ev)
        groups,diag=Z.graph(n,sc,h,f,obs,.35,"rank",suffix)
    gs=[set(g) for g in groups.values()]
    ls={v:tuple(sorted(ms)) for v,ms in links.items()}
    V.validate(gs,ls,set(d["nodes"]),d["attrs"])
    need(set(map(frozenset,gs))==set(map(frozenset,rg)) and ls==rl,"FROZEN_PARITY")
    local_pairs=V.pairs(d["local"].values())
    gb_pairs={pair(*p) for p in E.pairs_for(h)}
    need(len(ps)==len(fs),"FEATURE_LENGTH")
    scores={pair(*p):float(v) for p,v in sc.items()}
    feature_map={pair(*p):z for p,z in zip(ps,fs) if isinstance(z,dict)}
    need(set(scores)<=set(pair(*p) for p in ps),"SCORE_PAIR_KEYS")
    names={};profiles={}
    for did,text,es in rows:
        for e in es:
            if e["label"]=="person":
                x,y=e["start"],e["end"];m=(did,x,y)
                names[m]=token(None,"person",text[x:y])[1]
                profiles[m]=profile(text,x,y)

    from .v7_homonym_audit import audit
    core,final=resolve(gs,names,d["attrs"],ls,scores,local_pairs,rows)
    gg,ll,dd=final
    V.validate(gg,ll,set(names),d["attrs"])
    candidate=snapshot(key,ready,gs,core,final)
    # All predictions and snapshot frozen before Gold loading.
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    need(set(truth)==set(names),"SPAN_DRIFT")
    ref=json.loads(V.locate_reference(a.reference).read_text())
    need(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REF_SOURCE")
    texts={doc:text for doc,text,_ in rows};owner={};gold_attrs={}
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
    z=V.score(gg,ll,truth,owner,d["attrs"],gold_attrs)
    z["homonym"]=audit(names,gg,truth,profiles)["same_name_cross_doc_pairs"]
    # Regression check is evaluation only; no Gold-conditioned repairs.
    expected={"identity_cross_doc":(2193,0,16),"homonym":(81,0,7),
              "ownership":(278,0,8),"dictionary_hypothesis_only":(210,0,1)}
    for k,triplet in expected.items():
        need(tuple(z[k][x] for x in ("tp","fp","fn"))==triplet,"A187_FINAL_POLICY_REGRESSION_"+k)
    need(len(candidate["pending"])==2 and z["mixed_groups"]==0,"A187_PENDING_REGRESSION")
    atomic_json(a.out,candidate)
    print("V7_FINAL_POLICY_RESULT",json.dumps(dict(policy=POLICY,scope="A187_DEVELOPMENT_ONLY",
          snapshot=str(a.out),groups=len(candidate["groups"]),pending=len(candidate["pending"]),
          mixed_groups=z["mixed_groups"],metrics={k:z[k] for k in expected},db_writes=False,
          serving_changed=False,independent_test=False,prefix_tested=False),sort_keys=True),flush=True)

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
    p.add_argument("--out",type=Path,default=audit/"e2e_runtime/v7_er_candidate_snapshot_v1.json")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    p.add_argument("--reference",type=Path)
    a=p.parse_args();self_test()
    if a.self_test:return
    need(a.bundle is not None and all(x.resolve().is_relative_to(audit.resolve()) for x in (a.bundle,a.out,a.score_cache))
         and 1<=a.threads<=8 and a.batch>0,"ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    from . import v7_reer_bridge as J
    with tempfile.TemporaryDirectory(prefix="v7-merge-trace-") as td:
        J.install_imports(a.source,Path(td));run(a)

if __name__=="__main__":main()
