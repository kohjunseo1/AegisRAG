"""Compare raw rebuild registry against the frozen old serving base.
Read-only; no NER, F2/GB, embeddings, gold or external calls.
Compare exact common document revisions and mentions, not group count alone.
"""
import argparse
from itertools import combinations
import json
from pathlib import Path

from .v7_rebuild_store import load_candidate
from .v7_review_registry import source_index, prior_tuple
from .v7_reer_bridge import read_detected
from .v7_acl_runtime import target_guard
from .v7_ranking import require, emit


def projected(groups,scope):
    return {frozenset(g & scope) for g in groups if g & scope}


def pairs(groups):
    return {tuple(sorted((a,b))) for g in groups for a,b in combinations(sorted(g),2)}


def compare(old,new,common_docs):
    og,ol,oa,on,_,osnap=old
    ng,nl,na,nn,_,nsnap=new
    om={m for m in on if m[0] in common_docs}
    nm={m for m in nn if m[0] in common_docs}
    common=om&nm
    old_groups=projected(og,common)
    new_groups=projected(ng,common)
    op,np=pairs(old_groups),pairs(new_groups)
    lost,gained=op-np,np-op
    old_attrs={v for v in oa if v[0] in common_docs}
    new_attrs={v for v in na if v[0] in common_docs}
    av=old_attrs&new_attrs
    changed={v for v in av if tuple(sorted(ol.get(v,())))!=tuple(sorted(nl.get(v,())))}
    value_changed={v for v in av if oa[v]!=na[v]}
    names_changed={m for m in common if on[m]!=nn[m]}
    refs=lambda snap:{r["mention_ref"] for r in snap["mentions"] if (r["document_id"],r["start"],r["end"]) in common}
    old_pending={r["mention_ref"] for r in osnap["pending"]}&refs(osnap)
    new_pending={r["mention_ref"] for r in nsnap["pending"]}&refs(nsnap)
    affected={m[0] for m in om^nm}|{v[0] for v in old_attrs^new_attrs}|{v[0] for v in changed|value_changed}|{m[0] for m in names_changed}|{m[0] for p in lost|gained for m in p}
    affected|={r["document_id"] for r in osnap["mentions"]+nsnap["mentions"] if r["mention_ref"] in old_pending^new_pending}
    return dict(old_total_groups=len(og),new_total_groups=len(ng),
        old_projected_groups=len(old_groups),new_projected_groups=len(new_groups),
        old_groups_outside_common_mentions=sum(not(g&common) for g in og),
        new_groups_outside_common_mentions=sum(not(g&common) for g in ng),
        common_mentions=len(common),old_only_mentions=len(om-nm),new_only_mentions=len(nm-om),
        common_attributes=len(av),old_only_attributes=len(old_attrs-av),new_only_attributes=len(new_attrs-av),
        old_pairs=len(op),new_pairs=len(np),lost_pairs=len(lost),gained_pairs=len(gained),
        old_only_owner_links=sum(bool(ol.get(v)) and not nl.get(v) for v in av),
        new_only_owner_links=sum(bool(nl.get(v)) and not ol.get(v) for v in av),
        changed_owner_occurrences=len(changed),changed_attribute_values=len(value_changed),changed_names=len(names_changed),
        old_pending=len(old_pending),new_pending=len(new_pending),pending_membership_equal=old_pending==new_pending,
        affected_document_ids=sorted(affected),
        exact_common_scope_parity=not(om^nm or old_attrs^new_attrs or lost or gained or changed or value_changed or names_changed or old_pending^new_pending))


def self_test():
    a=("A",0,3);b=("B",0,3);c=("C",0,3)
    v=("A","phone_number",4,17)
    def obj(gs,names,links):
        return gs,links,{v:("phone_number","x")},names,{},{"mentions":[],"pending":[]}
    old=obj([{a,b},{c}],{a:"x",b:"x",c:"y"},{v:(a,)})
    new=obj([{a,b}],{a:"x",b:"x"},{v:(a,)})
    r=compare(old,new,{"A","B"})
    require(r["exact_common_scope_parity"] and r["old_total_groups"]==2 and r["old_projected_groups"]==1,"REGISTRY_COMPARE_SCOPE_TEST")
    new=obj([{a},{b}],{a:"x",b:"x"},{})
    r=compare(old,new,{"A","B"})
    require(not r["exact_common_scope_parity"] and r["lost_pairs"]==1 and r["changed_owner_occurrences"]==1,"REGISTRY_COMPARE_DIFF_TEST")
    emit("V7_REBUILD_PARITY_SELF_TEST_PASS")


def main():
    home=Path.home()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--candidate",type=Path)
    p.add_argument("--documents",type=Path,default=home/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--old-snapshot",type=Path,default=home/"aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json")
    a=p.parse_args();self_test()
    if a.self_test:return
    require(a.candidate is not None,"REGISTRY_COMPARE_CANDIDATE")
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    c,*_=load_candidate(a,key)
    ns=c["registry"]
    os=json.loads(a.old_snapshot.read_text())
    old_ready=source_index(os);new_ready=source_index(ns)
    common=set(old_ready)&set(new_ready)
    require(common and all(old_ready[d]==new_ready[d] for d in common),"REGISTRY_COMPARE_SOURCE_DRIFT")
    rows,dbkey,dbready=read_detected(a.documents)
    require(dbkey==key and all(dbready.get(d)==h for d,h in old_ready.items()),"REGISTRY_COMPARE_OLD_SCOPE")
    raw={d:t for d,t,_ in rows}
    # The new READY scope must have source text available in the old DB for
    # this A187 replay comparison. Never fabricate missing spans.
    require(set(new_ready)<=set(raw),"REGISTRY_COMPARE_NEW_SOURCE")
    nr=[(d["doc_id"],raw[d["doc_id"]],[{k:r[k] for k in ("label","start","end")} for r in d["records"]]) for d in c["ingestion"]["documents"]]
    old=prior_tuple(os,[r for r in rows if r[0] in old_ready],key)
    new=prior_tuple(ns,nr,key)
    emit("V7_REBUILD_PARITY_RESULT",old_documents=len(old_ready),new_documents=len(new_ready),common_documents=len(common),
        old_only_documents=sorted(set(old_ready)-common),new_only_documents=sorted(set(new_ready)-common),
        **compare(old,new,common),db_writes=False,model_inference=False,target_gold_read=False)


if __name__=="__main__":main()
