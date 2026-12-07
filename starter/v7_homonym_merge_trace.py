"""A187 merge-stage forensics. Gold is evaluation-only; no DB writes or model calls.
Requires existing pinned F2 cache. Exports only local anonymized pair evidence and code.
"""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import tempfile

def need(ok, code):
    if not ok: raise RuntimeError(code)

def row_manifest(docs, mapping):
    out={}
    for doc in docs:
        for q in doc["rows"]:
            i=q["index"];v,ms,groups=mapping[i]
            need(v not in out and q["groups"]==groups and len(q["pairs"])==len(ms),"F2_ROW_MAPPING")
            out[v]=(i,json.dumps([doc["text"],{k:x for k,x in q.items() if k!="index"},ms],
                 ensure_ascii=False,sort_keys=True,separators=(",",":")))
    need(len(out)==len(mapping),"F2_ROW_COVERAGE")
    return out

def pair(a,b): return tuple(sorted((a,b)))

def atomic_json(path,data):
    path=path.resolve()
    need(path.is_relative_to((Path.home()/"aegis_private_audit").resolve()),"OUTPUT_PATH")
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".merge-trace-")
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def pair_facts(ms, scores, local_pairs, gb_pairs, features):
    out=[]
    for i,j in combinations(range(len(ms)),2):
        x,y=ms[i],ms[j];k=pair(x,y)
        f=features.get(k,{})
        # Feature names are static model-schema keys. Never output strings or tokens as values.
        numeric={str(a):float(b) for a,b in f.items()
                 if isinstance(b,(int,float)) and math.isfinite(float(b))}
        out.append(dict(a=i+1,b=j+1,same_doc=x[0]==y[0],
                        gb_score=scores.get(k),local_link=k in local_pairs,
                        gb_050_link=k in gb_pairs,numeric_features=numeric))
    return out

def self_test():
    a,b,c=[(d,0,3) for d in "ABC"]
    f=pair_facts([a,b,c],{pair(a,b):.8},{pair(a,b)},{pair(a,b)},
                 {pair(a,b):{"distance":3,"raw":"not exported"}})
    need(len(f)==3 and f[0]["gb_score"]==.8 and f[1]["gb_score"] is None,"PAIR_FACTS")
    need(f[0]["numeric_features"]=={"distance":3.0},"NUMERIC_ONLY")
    print("V7_MERGE_TRACE_SELF_TEST_PASS",flush=True)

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
    # Freeze pair evidence for ALL groups before reading labels.
    frozen=[]
    for g in sorted(gs,key=lambda g:sorted(g)):
        ms=sorted(g)
        frozen.append((ms,pair_facts(ms,scores,local_pairs,gb_pairs,feature_map)))
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(d,e["start"],e["end"]):e["person_id"] for d in ready for e in pg[d]}
    need(set(truth)==set(names),"SPAN_DRIFT")
    cases=[]
    for ms,pairs in frozen:
        if len({truth[m] for m in ms})<2:continue
        pid={p:i+1 for i,p in enumerate(dict.fromkeys(truth[m] for m in ms))}
        nc={p:i+1 for i,p in enumerate(dict.fromkeys(names[m] for m in ms))}
        refs=[]
        for i,m in enumerate(ms):
            refs.append(dict(member=i+1,doc_id=m[0],start=m[1],end=m[2],
                gold_class=pid[truth[m]],name_class=nc[names[m]],
                profile_present={k:bool(v) for k,v in profiles[m].items()}))
        counts=Counter()
        for p in pairs:
            x,y=ms[p["a"]-1],ms[p["b"]-1]
            p["gold_same"]=truth[x]==truth[y]
            p["same_name"]=names[x]==names[y]
            if not p["gold_same"]:
                counts["false_pairs"]+=1
                counts["false_already_local"]+=int(p["local_link"])
                counts["false_already_gb050"]+=int(p["gb_050_link"])
                counts["false_new_in_final_vs_gb050"]+=int(not p["gb_050_link"])
                counts["false_score_missing"]+=int(p["gb_score"] is None)
        cases.append(dict(members=refs,pairs=pairs,summary=dict(counts)))
    report=dict(scope="A187_DEVELOPMENT_EVALUATION_ONLY",gold_after_prediction=True,
                db_writes=False,external_calls=0,contains_raw_text=False,
                f2_cache_reused=True,parity=True,cases=cases,
                graph_source=inspect.getsource(Z.graph),
                cluster_source=inspect.getsource(E.cluster),
                filtered_evidence_source=inspect.getsource(Z.filtered_evidence))
    atomic_json(a.out,report)
    print("V7_MERGE_TRACE_RESULT",json.dumps(dict(cases=[dict(mentions=len(c["members"]),**c["summary"]) for c in cases],
          frozen_parity=True,output=str(a.out),db_writes=False,external_calls=0),sort_keys=True),flush=True)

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
    p.add_argument("--out",type=Path,default=audit/"e2e_runtime/homonym_merge_trace_v1.json")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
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
