"""Train-only hard-negative reweighting of existing ER GB, using cached Synth2 F2.
No A187/Holdout2 access, no detector/encoder forward, no DB, no external calls.
This is a cheap validation screen, not the final graph or independent benchmark.
"""
import argparse
from collections import Counter
from itertools import combinations
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from . import v7_reer_bridge as B

def name_of(nodes,m):
    n=nodes[m]
    if isinstance(n,dict):n=n["name"]
    B.require(isinstance(n,str) and bool(n),"NAME_CONTRACT")
    return n

def weighted_indices(pairs,truth,nodes,factor):
    """Integer sample weights implemented by row replication to reuse exact
    frozen fit_model API, with all original positive and negative rows retained.
    A label is accessed only for supervised training.
    """
    indices=list(range(len(pairs)));hard=[]
    for i,(a,b) in enumerate(pairs):
        if a[0]!=b[0] and truth[a]!=truth[b] and name_of(nodes,a)==name_of(nodes,b):
            hard.append(i)
    indices.extend(hard*(factor-1))
    return indices,hard

def take_rows(rows,indices):
    if hasattr(rows,"iloc"):return rows.iloc[indices].reset_index(drop=True)
    if isinstance(rows,(list,tuple)):return [rows[i] for i in indices]
    return rows[indices]

def metric(tp,fp,fn):
    return dict(tp=tp,fp=fp,fn=fn,precision=tp/(tp+fp) if tp+fp else None,
                recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)

def homonym_metric(truth,nodes,pred):
    by_name={}
    for m in truth:by_name.setdefault(name_of(nodes,m),[]).append(m)
    pred={tuple(sorted(p)) for p in pred}
    c=Counter();names=0
    for ms in by_name.values():
        if len({truth[m] for m in ms})<2:continue
        names+=1
        for a,b in combinations(sorted(ms),2):
            if a[0]==b[0]:continue
            same=truth[a]==truth[b];linked=(a,b) in pred
            c["tp" if same and linked else "fn" if same else "fp" if linked else "tn"]+=1
    return dict(metric(c["tp"],c["fp"],c["fn"]),tn=c["tn"],homonym_names=names,
                negative_pairs=c["fp"]+c["tn"],
                false_merge_rate=c["fp"]/(c["fp"]+c["tn"]) if c["fp"]+c["tn"] else None)

def self_test():
    a,b,c,d=("A",0,3),("B",0,3),("C",0,3),("D",0,3)
    truth={a:"p",b:"q",c:"p",d:"r"}
    nodes={a:"same",b:"same",c:"same",d:"different"}
    pairs=[(a,b),(a,c),(a,d)]
    ix,hard=weighted_indices(pairs,truth,nodes,3)
    assert ix==[0,1,2,0,0] and hard==[0]
    assert take_rows(["a","b","c"],ix)==["a","b","c","a","a"]
    h=homonym_metric(truth,nodes,{(a,b),(a,c)})
    assert h["tp"]==1 and h["fp"]==1 and h["tn"]==1 and h["fn"]==0
    assert h["false_merge_rate"]==.5
    print("V7_ER_HARD_NEGATIVE_SELF_TEST_PASS",flush=True)

def run(a):
    import benchmark_a187_scope as S
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from .s2_pseudonymizer import make_hmac_token
    from threadpoolctl import threadpool_limits
    C,E=S.C,S.E
    B.require(C.SHA==B.DATA_SHA and B.sha(a.checkpoint/"best.safetensors")==C.CK,"CHECKPOINT_HASH")
    policies=json.loads((a.checkpoint/"policies.json").read_text())
    locked=dict(policies["unique_alias"])
    B.require(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"LOCKED_POLICIES")
    model={"locked_policies":policies}
    p=json.loads(B.locate_payload(a.data).read_text())
    B.require(p["base_revision"]==B.REV and p["source_revision"]==E.REV,"PINNED_TRAIN_PAYLOAD")
    key=b"x"*32 # ephemeral evaluation key, no storage
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(B.AUDIT/"source_cache/team4"/E.REV,False)
    joined=[];designs=[]
    orig_join=C.join_scope;orig_design=C.design
    def capture_join(*args,**kwargs):
        r=orig_join(*args,**kwargs);joined.append(r);return r
    def capture_design(*args,**kwargs):
        r=orig_design(*args,**kwargs);designs.append(r);return r
    started=time.perf_counter()
    with threadpool_limits(limits=a.threads):
        # Exact prior training code validates cached logits and baseline parity.
        with patch.object(C,"join_scope",capture_join),patch.object(C,"design",capture_design):
            baseline=B.train_gb(a,p,model,own,token,refine,nodes_for,t4,suffix,S)
        B.require(len(joined)==len(designs)==2,"CAPTURE_CONTRACT")
        (td,tb),(vd,vb)=joined;tr,va=designs
        y=[int(td["truth"][x]==td["truth"][z]) for x,z in tr[1]]
        B.require(len(y)==4496 and sum(y)==3141,"TRAIN_PARITY")
        _,hard=weighted_indices(tr[1],td["truth"],td["nodes"],1)
        def evaluate(fit):
            sc=C.scores_for(fit,va)
            pred=E.pairs_for(E.cluster(va[0],sc,.3,True))
            return dict(identity=E.pair_score(vd["truth"],pred)["cross_doc"],
                        homonym=homonym_metric(vd["truth"],vd["nodes"],pred))
        results={"GB_original":evaluate(baseline)}
        if hard:
            for factor in (2,4):
                ix,_=weighted_indices(tr[1],td["truth"],td["nodes"],factor)
                fit=C.fit_model(take_rows(tr[2],ix),[y[i] for i in ix],"GB")
                results["GB_same_name_negative_x"+str(factor)]=evaluate(fit)
    h=results["GB_original"]["homonym"]
    report=dict(scope="synth2_existing_train_validation_cached_F2_only",
                training_pairs=len(y),training_same_name_cross_doc_negatives=len(hard),
                validation_candidate_pairs=len(va[1]),validation_homonym_negative_pairs=h["negative_pairs"],
                homonym_validation_informative=bool(h["negative_pairs"]),
                results=results,seconds=round(time.perf_counter()-started,3),
                a187_accessed=False,holdout2_accessed=False,db_writes=False,
                external_calls=0,model_forward_calls=0,independent_test=False)
    print("V7_ER_HARD_NEGATIVE_RESULT",json.dumps(report,ensure_ascii=False),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--source",type=Path,default=B.HOME/"Downloads/a187_finish")
    p.add_argument("--data",type=Path)
    p.add_argument("--checkpoint",type=Path,default=B.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=B.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=B.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--threads",type=int,default=4)
    a=p.parse_args();self_test()
    if a.self_test:return
    B.require(1<=a.threads<=8,"THREADS")
    a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
                      TOKENIZERS_PARALLELISM="false")
    with tempfile.TemporaryDirectory(prefix="v7-er-hard-negative-") as td:
        B.install_imports(a.source,Path(td))
        run(a)

if __name__=="__main__":main()
