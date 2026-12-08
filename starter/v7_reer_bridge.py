"""Offline V7 RE/ER bridge: detected READY spans, frozen F2, existing GB fit and selected graph policy.
Development hypotheses only; never mutates DB, creates confirmed PIDs, restores or calls an external model.
The local A187 experiment bundle is a temporary dependency, not a service dependency.
"""
import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

HOME = Path.home()
AUDIT = HOME / "aegis_private_audit"
PIN = "6dd90395376f70bac187912be183c285661ed541"
DATA_SHA = "995f4d817dbe178399c06fe564f011c477956d8d38b8406421a9ff4e9d26e969"
REV = "8ff10e86137c4abb2f402a0fd91264b7c02f6404"
TOOLS = ("benchmark_s2_ownership_o4", "benchmark_s2_ownership_o3",
         "benchmark_s2_ownership", "benchmark_s2_ownership_challenge",
         "benchmark_s2_identity_graph", "benchmark_s2_identity_incremental",
         "benchmark_step1")


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def emit(tag, **kw):
    print(tag, json.dumps(kw, ensure_ascii=False, sort_keys=True), flush=True)


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def locate_payload(explicit):
    if explicit:
        require(sha(explicit) == DATA_SHA, "TRAIN_DATA_HASH")
        return explicit
    # Identify the exact existing training export, never choose by latest timestamp.
    for root in (AUDIT, HOME / "Downloads" / "a187_finish", HOME / "Downloads"):
        if not root.is_dir():
            continue
        it = root.glob("*.json") if root.name == "Downloads" else root.rglob("*.json")
        for p in it:
            if p.is_file() and p.stat().st_size >= 100000 and sha(p) == DATA_SHA:
                return p
    raise RuntimeError("PINNED_TRAIN_DATA_NOT_FOUND_USE_DATA")


def install_imports(source, scratch):
    require((source / "benchmark_a187_finish.py").is_file(), "EXPERIMENT_SOURCE_MISSING")
    package = scratch / "tools"
    package.mkdir()
    (package / "__init__.py").write_text("")
    for name in TOOLS:
        for repo in (Path.cwd(), HOME / "AegisRAG", HOME / "AegisRAG-unified-v1"):
            try:
                data = subprocess.check_output(["git", "-C", str(repo), "show", PIN + ":tools/" + name + ".py"], stderr=subprocess.DEVNULL)
                break
            except (OSError, subprocess.CalledProcessError):
                data = None
        require(data is not None, "PINNED_TOOL_SOURCE_MISSING")
        (package / (name + ".py")).write_bytes(data)
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(scratch))
    importlib.invalidate_caches()


def read_detected(documents):
    from dotenv import dotenv_values
    import psycopg
    from . import config
    from .v7_ingestion_stage import LABEL_COL, scope
    from .s2_pseudonymizer import make_hmac_token
    env = dotenv_values(Path.cwd() / ".env")
    require(Path.cwd().name == "privacy-rag-e2e"
            and config.DB_HOST == env.get("DB_HOST") == "127.0.0.1"
            and config.DB_PORT == 5545 and env.get("DB_PORT") == "5545"
            and config.DB_NAME == env.get("POSTGRES_DB") == "aegisrag_v7_e2e"
            and config.DATA_VERSION == "v1", "DB_TARGET_GUARD")
    key = bytes.fromhex(config.HMAC_KEY)
    require(len(key) == 32 and config.HMAC_KEY == env.get("HMAC_KEY"), "KEY_GUARD")
    raw = {}
    # Only ID and text are read; annotation fields in the source JSONL are ignored.
    for line in documents.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            x = json.loads(line)
            did = str(x["id"])
            require(did not in raw, "DUP_DOCUMENT")
            raw[did] = x["text"]
    spans = defaultdict(dict)
    with psycopg.connect(host="127.0.0.1", port=5545, dbname="aegisrag_v7_e2e",
                         user="migration_user", password=env["MIGRATION_PASSWORD"],
                         connect_timeout=5) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        require(cur.fetchall() == [("0008",)], "SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        require(cur.fetchall() == [("BUILDING",)], "VERSION_GUARD")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        ready = dict(cur.fetchall())
        require(ready and set(ready) <= set(raw), "READY_SOURCE_MISSING")
        for did, rev in ready.items():
            require(hashlib.sha256(raw[did].encode()).hexdigest() == rev, "DOCUMENT_SOURCE_DRIFT")
        cur.execute("""SELECT m.doc_id,m.owner_key,m.start_offset,m.end_offset,m.mention_token,
                              m.name_token,m.evidence,m.source_hash,
                              m.data1,m.data2,m.data3,m.data4,m.data5,m.data6,m.data7
                       FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id
                       WHERE d.privacy_status='READY'""")
        def add(did, lab, a, b, token):
            require(lab in LABEL_COL and type(a) is int and type(b) is int and 0 <= a < b <= len(raw[did]), "SPAN_INTEGRITY")
            require(make_hmac_token(key, lab, raw[did][a:b])[0] == token, "SPAN_TOKEN_DRIFT")
            require(spans[did].setdefault((lab,a,b), token) == token, "DUPLICATE_TOKEN_CONFLICT")
        for did, owner, a, b, mt, nt, ev, rev, *values in cur.fetchall():
            require(rev == ready[did] and isinstance(ev, dict), "MENTION_SOURCE_DRIFT")
            if mt is not None:
                require(mt == "<PERSON_" + scope(key,"mention",[did,rev,a,b]) + ">", "MENTION_TOKEN_DRIFT")
                add(did,"person",a,b,nt)
                for e in ev.get("ownership",[]):
                    require(e["doc_id"] == did, "OWNER_SCOPE")
                    add(did,e["label"],e["start"],e["end"],e["value_token"])
            else:
                lab = owner.split("|")[1] if owner.startswith("orphan|") else None
                require(lab in LABEL_COL and lab != "person", "UNEXPECTED_ORPHAN")
                vals = values[int(LABEL_COL[lab][-1])-1]
                require(len(vals) == 1, "ORPHAN_VALUE_COUNT")
                add(did,lab,a,b,vals[0])
    rows = []
    for did in sorted(ready):
        es = [dict(label=lab,start=a,end=b) for lab,a,b in sorted(spans[did],key=lambda x:(x[1],x[2],x[0]))]
        require(all(x["end"] <= y["start"] for x,y in zip(es,es[1:])), "OVERLAPPING_SPANS")
        rows.append((did,raw[did],es))
    emit("V7_REER_DETECTED_INPUT", documents=len(rows),
         mentions=sum(e["label"]=="person" for _,_,es in rows for e in es),
         attributes=sum(e["label"]!="person" for _,_,es in rows for e in es),
         source="READY_DB_DETECTED_OFFSETS", target_gold_read=False)
    return rows, key, ready


def build(rows, own, t4, token, refine, nodes_for, suffix, model, B):
    # Exact inference portion of benchmark_a187_frozen.build, without truth/owner/reference.
    R,E,O,K = B.R,B.E,B.O,B.K
    d=dict(nodes={},attrs={},queries={},local={},inputs={},spans={},model=model)
    base={"nodes":{}};docs=[];raw_features=[];mapping={};idx=0
    for did,text,entities in rows:
        rec=[];d["inputs"][did]={"id":did,"text":text};ms0=set()
        for e in entities:
            lab,a,b=e["label"],e["start"],e["end"]
            tok,norm=token(None,lab,text[a:b])
            rec.append(dict(label=lab,start=a,end=b,token=tok,normalized=norm))
            if lab=="person":
                m=(did,a,b);d["nodes"][m]=R.norm_name(text[a:b]);ms0.add(m)
            else:d["attrs"][did,lab,a,b]=(lab,tok)
        rec.sort(key=lambda e:(e["start"],e["end"],e["label"]))
        ss=[{k:e[k] for k in ("label","start","end")} for e in rec]
        d["spans"][did]=ss
        if not ms0:continue
        subjects,_,_,_,strict,wide=refine(text,rec,own)
        sn=nodes_for(did,subjects,strict,rec);wn=nodes_for(did,subjects,wide,rec)
        names=[s["checks"][0] for s in subjects]
        require(len(names)==len(ms0)==len(sn)==len(wn),"SINGLETONS")
        ms=[(did,n["start"],n["end"]) for n in names]
        require(set(ms)==ms0,"MENTION_COVERAGE")
        meta=[];rrns=defaultdict(set)
        for i,(m,x,y) in enumerate(zip(ms,sn,wn)):
            require(x["mentions"]==y["mentions"]==(m,),"NODE_ORDER")
            base["nodes"][m]=dict(name=x["name"],role=x["role"],strict=x["attrs"],wide=y["attrs"])
            meta.append((m[1:],d["nodes"][m],x["role"]))
            rrns[i].update(x["attrs"].get(E.RRN,set()))
        for i,e in enumerate(ss):
            if e["label"]=="person":
                raw_features.append(((did,e["start"],e["end"]),t4[0].mention_features(text,ss,i)))
        groups=K.groups(meta,rrns,"unique_alias",suffix)
        d["local"].update({min(ms[i] for i in g):{ms[i] for i in g} for g in groups})
        qrows=[]
        for e in rec:
            lab,a,b=e["label"],e["start"],e["end"]
            if lab=="person":continue
            si,wi=strict[lab,a,b][0],wide[lab,a,b][0]
            pairs=[]
            for i,p in enumerate(names):
                f,_=O.features(text,rec,p,e,subjects[i]["role"],si==i,wi==i)
                pairs.append(dict(p=list(ms[i][1:]),v=[a,b],f=f))
            # Collation API requires a dummy target vector; no target labels supplied.
            qrows.append(dict(index=idx,label=lab,gold=[False]*len(ms),groups=groups,pairs=pairs))
            mapping[idx]=((did,lab,a,b),ms,groups);idx+=1
        if qrows:docs.append(dict(text=text,rows=qrows))
    t4[0]._check_prefix_affs(raw_features)
    for m,f in raw_features:
        anchors=defaultdict(set)
        for lab,val in f["anchors"]:anchors[lab].add(token(None,lab,val)[0])
        base["nodes"][m].update(role4=f["role"],aff=f["aff"],team4=dict(anchors))
    require(set(base["nodes"])==set(d["nodes"])==set(R.index_groups(d["local"])),"MENTION_PARTITION")
    return d,base,docs,mapping


def train_gb(a,p,model,own,token,refine,nodes_for,t4,suffix,S,*,on_validated=None):
    C,E,R=S.C,S.E,S.R
    # Frozen existing Synth2 training recipe and cached F2 scores.
    # No A187 labels or score cache used for fitting.
    scores={}
    for k,count in (("synth2_train",763),("synth2_validation",123)):
        x=json.loads((a.cache/(k+".json")).read_text())
        meta=x["meta"]
        require(meta["data_sha256"]==C.SHA and meta["checkpoint_sha256"]==C.CK
                and meta["precision"]=="fp32_cpu" and meta["base_revision"]==REV
                and x["scope"]==k and len(x["probabilities"])==count,"TRAIN_SCORE_CACHE")
        rr=sorted((q for doc in p["sets"][k] for q in doc["rows"]),key=lambda q:q["index"])
        import numpy as np
        require(len(rr)==count and all(len(z)==len(q["pairs"]) and np.isfinite(z).all()
                and all(0<=v<=1 for v in z) for q,z in zip(rr,x["probabilities"])),"TRAIN_SCORE_ROWS")
        scores[k]=x["probabilities"]
    old=E.prepare("synth2",a.root,own,token,refine,nodes_for,t4,suffix,True)
    orig=E.read(a.root/"synth2/synth2_labeled.jsonl",E.HASHES["synth2"][0])
    tr,va="synth2_train","synth2_validation"
    td,tb=C.join_scope(p["sets"][tr],orig,old,scores[tr],token,model)
    vd,vb=C.join_scope(p["sets"][va],orig,old,scores[va],token,model)
    require(not(set(td["inputs"])&set(vd["inputs"])) and not(set(td["truth"].values())&set(vd["truth"].values())),"SPLIT_LEAK")
    des=C.design(td,tb,suffix,"confidence")
    y=[int(td["truth"][x]==td["truth"][z]) for x,z in des[1]]
    fit=C.fit_model(des[2],y,"GB")
    require((len(y),sum(y),len(fit[0].feature_names_))==(4496,3141,115),"GB_TRAIN_PARITY")
    vs=C.design(vd,vb,suffix,"confidence");sc=C.scores_for(fit,vs)
    m=E.pair_score(vd["truth"],E.pairs_for(E.cluster(vs[0],sc,.3,True)))["cross_doc"]
    require(tuple(m[k] for k in ("tp","fp","fn"))==(107,1,8),"GB_VALIDATION_DRIFT")
    emit("V7_REER_GB_PARITY", validation=m, training_pairs=len(y))
    if on_validated is not None:
        on_validated(fit,vs,sc)
    return fit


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
        links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
        h=E.cluster(n,sc,.5,True)
        f=H.features(d)
        obs=Z.filtered_evidence(d,links,ev)
        groups,diag=Z.graph(n,sc,h,f,obs,.35,"rank",suffix)
    loc=R.index_groups(groups)
    require(set(loc)==set(d["nodes"]) and sum(map(len,groups.values()))==len(loc),"FINAL_PARTITION")
    require(all(v in d["attrs"] and ms and all(m in loc and m[0]==v[0] for m in ms)
                for v,ms in links.items()),"FINAL_OWNERSHIP_SCOPE")
    # Keep ambiguous links in the proposal as evidence, not as confirmed ownership.
    out=dict(schema="v7_reer_candidate_v1", policy="g_0.35_rank_holder",
             scope="READY_DETECTED_DEVELOPMENT", external_transfer_approved=False,
             restore_authorized=False, db_writes=False, document_hashes=ready,
             groups=[sorted(ms) for _,ms in sorted(groups.items())],
             links=[dict(occurrence=v,mentions=sorted(ms),value_token=d["attrs"][v][1],
                         status="PROVISIONAL") for v,ms in sorted(links.items())])
    a.out.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(dir=a.out.parent,prefix=".reer-")
    with os.fdopen(fd,"w") as f:json.dump(out,f,ensure_ascii=False)
    os.replace(tmp,a.out)
    emit("V7_REER_CANDIDATE_COMPLETE", policy=out["policy"], mentions=len(loc),
         groups=len(groups), attributes=len(d["attrs"]), proposed_ownership=len(links),
         unresolved_attributes=len(d["attrs"])-len(links),
         cross_group_ownership=sum(len({loc[m] for m in ms})>1 for ms in links.values()),
         db_writes=False, external_calls=False, restore_authorized=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",type=Path,default=HOME/"Downloads/a187_finish")
    p.add_argument("--data",type=Path)
    p.add_argument("--documents",type=Path,default=HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--checkpoint",type=Path,default=AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--out",type=Path,default=AUDIT/"e2e_runtime/reer_candidates_v1.json")
    p.add_argument("--threads",type=int,default=4)
    p.add_argument("--batch",type=int,default=8)
    p.add_argument("--preflight",action="store_true")
    a=p.parse_args();a.allow_download=False
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    require(a.threads>0 and a.batch>0 and a.out.resolve().is_relative_to(AUDIT.resolve()),"ARGUMENT_GUARD")
    with tempfile.TemporaryDirectory(prefix="v7-reer-") as td:
        install_imports(a.source,Path(td))
        import benchmark_a187_finish as Z
        Z.self_test()
        if a.preflight:
            locate_payload(a.data)
            require(sha(a.checkpoint/"best.safetensors")==Z.C.CK,"CHECKPOINT_HASH")
            read_detected(a.documents)
            emit("V7_REER_PREFLIGHT_PASS",db_writes=False)
            return
        run(a)


if __name__=="__main__":
    try:main()
    except Exception as e:
        msg=str(e) if type(e) is RuntimeError and str(e).isupper() else getattr(e,"sqlstate",None)
        print("V7_REER_FAILED",type(e).__name__,msg,flush=True)
        raise SystemExit(1) from None
