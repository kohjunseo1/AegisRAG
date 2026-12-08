"""Fresh V7 storage writer; only the dedicated loopback 5546 rebuild DB.

Consumes a newly computed initial candidate. Validates the source and signed
identity snapshot, embeds only unique actual index inputs, then commits data,
vectors and base registry in one transaction. No writes to the old 5545 DB.
The additional tables are a rebuild-only prototype, not a team migration.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
from importlib.metadata import version

import numpy as np
from .v7_ingestion_stage import build, COLS, POLICY, need
from .s2_pseudonymizer import make_hmac_token
from .v7_raw_ingestion import read_source
from .v7_retrieval_final_v3 import Dense, Corpus, Registry, BGE_REPO, BGE_REV, plain, passage_views
from .v7_ranking import emit
from .v7_acl_runtime import target_guard

HOME=Path.home()
AUDIT=HOME/"aegis_private_audit"
HOST="127.0.0.1"
from . import config
PORT,DB=(5549,"aegisrag_v7_team_stage") if config.V7_TEAM_STAGING else (5548,"aegisrag_v7_holdout2_final") if config.V7_HOLDOUT2_FINAL else (5547,"aegisrag_v7_holdout2") if config.V7_HOLDOUT2 else (5546,"aegisrag_v7_rebuild")
LOCK=738219461083
TABLES=("rag.document_info","rag.chunks","vault.person","vault.person_mention","vault.token_map","auth.data_version")
COL_NAMES=["doc_id","owner_key","role","name_token",*COLS,"source_hash","reason","start_offset","end_offset","mention_token","candidate_group_id","evidence"]


def sha(data):return hashlib.sha256(data).hexdigest()
def digest(path):return sha(path.read_bytes())
def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
def vec_sql(v):return "["+",".join(map(str,v.tolist()))+"]"
def vec_hash(v):return sha(np.asarray(v,dtype="<f4").tobytes())
def vec_parse(v):return np.asarray(json.loads(v),dtype=np.float32)


def load_candidate(a,key):
    need(a.candidate.resolve().is_relative_to(AUDIT.resolve()),"REBUILD_CANDIDATE_PATH")
    c=json.loads(a.candidate.read_text())
    need(c["schema"]=="v7_raw_initial_candidate_v1" and c["source_sha256"]==digest(a.documents),"REBUILD_SOURCE")
    need(all(c[k] is False for k in ("target_gold_read","target_snapshot_read","target_score_cache_read","db_writes","external_transfer_approved")),"REBUILD_FLAGS")
    raw=read_source(a.documents)
    docs,chunks,mapping,mentions,counts=build(c["ingestion"],raw,key,make_hmac_token)
    need(counts==c["counts"],"REBUILD_COUNTS")
    ready={d:v[3] for d,v in docs.items() if v[2]=="READY"}
    rows=[]
    for d in c["ingestion"]["documents"]:
        did=d["doc_id"]
        es=[{k:r[k] for k in ("label","start","end")} for r in d["records"]]
        rows.append((did,raw[did]["text"],es))
    registry=Registry(c["registry"],rows,key,ready)
    allowed=set(ready)
    need(allowed and {v[1] for v in chunks}==allowed,"REBUILD_CHUNK_SCOPE")
    mp={t:(l,n) for t,(l,n,_) in mapping.items()}
    corpus=Corpus([v[:3]+(v[4],v[5]) for v in sorted(chunks,key=lambda v:(v[1],v[2]))],mp,registry.group_rows,key,allowed)
    inputs=[]
    for d in sorted(allowed):
        inputs.append((d,"document",0,corpus.plain[d]))
        for i,(text,_) in enumerate(passage_views(corpus.text[d],mp)):
            inputs.append((d,"passage",i,text))
    return c,docs,chunks,mapping,mentions,counts,inputs


def connect(env):
    import psycopg
    return psycopg.connect(host=HOST,port=PORT,dbname=DB,user="migration_user",
        password=env["MIGRATION_PASSWORD"],connect_timeout=5)


def guard(cur):
    cur.execute("SELECT current_database(),current_user")
    need(cur.fetchone()==(DB,"migration_user"),"REBUILD_DB_TARGET")
    cur.execute("SELECT version_num FROM public.alembic_version")
    need(cur.fetchall()==[("0010",)],"REBUILD_SCHEMA")


def empty(cur):
    guard(cur)
    for table in TABLES:
        cur.execute("SELECT count(*) FROM "+table)
        need(cur.fetchone()[0]==0,"REBUILD_DB_NOT_EMPTY")
    cur.execute("SELECT to_regclass('rag.v7_embedding'),to_regclass('vault.v7_registry_base')")
    need(cur.fetchone()==(None,None),"REBUILD_EXTRA_TABLES_EXIST")


def migrate(env):
    from sqlalchemy import create_engine,URL
    from sqlalchemy.pool import NullPool
    from .migrate import migrate as run
    with connect(env) as conn,conn.cursor() as cur:
        cur.execute("SELECT current_database(),current_user")
        need(cur.fetchone()==(DB,"migration_user"),"REBUILD_DB_TARGET")
    engine=create_engine(URL.create("postgresql+psycopg",username="migration_user",password=env["MIGRATION_PASSWORD"],
        host=HOST,port=PORT,database=DB),poolclass=NullPool,hide_parameters=True,connect_args={"connect_timeout":5})
    try:run(engine=engine)
    finally:engine.dispose()
    with connect(env) as conn,conn.cursor() as cur:guard(cur)
    emit("V7_REBUILD_SCHEMA_OK",db=DB,port=PORT)


def vector_meta(dense):
    return dict(schema="v7_embedding_v1",repo=BGE_REPO,revision=BGE_REV,pooling=dense.mode,
        max_length=512,precision="float32",dimension=1024,projection="v7_plain_passage_v3",
        torch=version("torch"),transformers=version("transformers"))


def encode_inputs(dense,inputs,chunks):
    # Reuse identical encoder inputs across document, passage and legacy
    # chunk columns. No kind-specific prompts in this pinned BGE encoder.
    texts=list(dict.fromkeys([x[3] for x in inputs]+[plain(c[4]) for c in chunks]))
    vectors=dense.encode(texts,"rebuild_unique")
    need(vectors.dtype==np.float32 and vectors.shape==(len(texts),1024) and np.isfinite(vectors).all()
         and np.allclose(np.linalg.norm(vectors,axis=1),1,atol=1e-4),"REBUILD_VECTORS")
    return dict(zip(texts,vectors))


def check(cur,a,key,plan):
    c,docs,chunks,mapping,mentions,counts,inputs=plan
    guard(cur)
    cur.execute("SELECT version,key_fingerprint,status FROM auth.data_version")
    from .data_version import fingerprint
    need(cur.fetchall()==[("v1",fingerprint(key.hex()),"BUILDING")],"REBUILD_VERSION")
    cur.execute("SELECT document_id,document_type,privacy_status,source_hash,privacy_reason FROM rag.document_info")
    need({r[0]:tuple(r) for r in cur.fetchall()}==docs,"REBUILD_DOC_READBACK")
    cur.execute("SELECT chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text FROM rag.chunks")
    need({r[0]:tuple(r) for r in cur.fetchall()}=={v[0]:tuple(v) for v in chunks},"REBUILD_CHUNK_READBACK")
    cur.execute("SELECT token,label,normalized,originals FROM vault.token_map")
    need({t:(l,n,set(o)) for t,l,n,o in cur.fetchall()}=={t:(l,n,o) for t,(l,n,o) in mapping.items()},"REBUILD_MAP_READBACK")
    cur.execute("SELECT "+",".join(COL_NAMES)+",pid FROM vault.person_mention")
    expected={(r["doc_id"],r["owner_key"]):tuple(r[n] for n in COL_NAMES)+(None,) for r in mentions}
    need({(r[0],r[1]):tuple(r) for r in cur.fetchall()}==expected,"REBUILD_MENTION_READBACK")
    cur.execute("SELECT count(*) FROM vault.person");need(cur.fetchone()[0]==0,"REBUILD_CONFIRMED_PID")
    cur.execute("SELECT registry,source_sha256,candidate_sha256,embedding_meta FROM vault.v7_registry_base WHERE version='v1'")
    result=cur.fetchall();need(len(result)==1,"REBUILD_REGISTRY_COUNT")
    registry,source,artifact,meta=result[0]
    need(registry==c["registry"] and source==c["source_sha256"] and artifact==digest(a.candidate),"REBUILD_REGISTRY_READBACK")
    need(meta["repo"]==BGE_REPO and meta["revision"]==BGE_REV and meta["dimension"]==1024 and
         meta["projection"]=="v7_plain_passage_v3","REBUILD_VECTOR_META")
    fp=sha(canonical(meta))
    expected_inputs={(d,k,i):sha(t.encode()) for d,k,i,t in inputs}
    cur.execute("SELECT doc_id,kind,ordinal,input_sha256,model_fingerprint,vector_sha256,embedding::text FROM rag.v7_embedding")
    seen={};by_text={}
    for d,k,i,h,m,vh,vector in cur.fetchall():
        v=vec_parse(vector)
        need(v.shape==(1024,) and np.isfinite(v).all() and abs(float(np.linalg.norm(v))-1)<1e-4 and vec_hash(v)==vh and m==fp,"REBUILD_VECTOR_READBACK")
        need(by_text.setdefault(h,vh)==vh,"REBUILD_DUP_VECTOR_DRIFT")
        seen[d,k,i]=h
    need(seen==expected_inputs,"REBUILD_VECTOR_SCOPE")
    cur.execute("SELECT chunk_id,embedding::text FROM rag.chunks")
    chunk_hash={r[0]:sha(plain(r[4]).encode()) for r in chunks}
    for cid,vector in cur.fetchall():
        # A one-chunk document has the same encoder input as its document
        # vector. Multi-chunk inputs are separately verified for unit norm.
        v=vec_parse(vector)
        need(v.shape==(1024,) and np.isfinite(v).all() and abs(float(np.linalg.norm(v))-1)<1e-4,"REBUILD_CHUNK_VECTOR")
        if chunk_hash[cid] in by_text:need(vec_hash(v)==by_text[chunk_hash[cid]],"REBUILD_CHUNK_VECTOR_DRIFT")
    emit("V7_REBUILD_STORAGE_OK",**counts,document_vectors=sum(k=="document" for _,k,_,_ in inputs),
         passage_vectors=sum(k=="passage" for _,k,_,_ in inputs),unique_index_inputs=len(by_text),
         nonready_chunks=0,nonready_mentions=0,registry_validated=True,embedding_readback=True)


def validate_initial_seed(a,key,plan):
    c=plan[0]
    if "f2_seed" not in c:
        # Only historical research/recovery artifacts predate this contract.
        need(config.V7_HOLDOUT2,"REBUILD_INITIAL_F2_SEED_REQUIRED")
        return None
    import tempfile
    from . import v7_reer_bridge as J
    from .v7_rebuild_append_preflight import identity,unseal,validate_rows
    from .v7_raw_ingestion import load_relation_policies
    seed=unseal(key,canonical(c["f2_seed"]))
    raw=read_source(a.documents)
    rows=[(d["doc_id"],raw[d["doc_id"]]["text"],
           [{k:r[k] for k in ("label","start","end")} for r in d["records"]])
          for d in c["ingestion"]["documents"]]
    with tempfile.TemporaryDirectory(prefix="v7-initial-seed-check-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        from tools.benchmark_s2_ownership_o4 import refine,nodes_for
        from tools.benchmark_s2_identity_graph import team_source,suffix
        need(seed["meta"]==identity(a,S,c["registry"],None),"INITIAL_F2_META_DRIFT")
        def token(_,lab,val):return make_hmac_token(key,lab,val)
        _,_,docs,mapping=J.build(rows,team_source(False),
            S.E.team4_source(J.AUDIT/"source_cache/team4"/S.E.REV,False),token,
            refine,nodes_for,suffix,{"locked_policies":load_relation_policies(a)},S.B)
        validate_rows(key,seed["records"],docs,mapping)
    emit("V7_INITIAL_F2_SEED_VALIDATED",relation_rows=len(seed["records"]),f2_model_inference=0)
    return seed


def apply(a,env,key,plan,*,reuse_vectors=None):
    from psycopg.types.json import Jsonb
    from .data_version import fingerprint
    c,docs,chunks,mapping,mentions,counts,inputs=plan
    seed=validate_initial_seed(a,key,plan)
    with connect(env) as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        empty(cur)
    dense=Dense(a.batch,a.threads)
    meta=vector_meta(dense);fp=sha(canonical(meta))
    if reuse_vectors is None:vectors=encode_inputs(dense,inputs,chunks)
    else:
        need(config.V7_HOLDOUT2_FINAL,"REUSE_BASELINE_SCOPE")
        vectors=reuse_vectors(dense,meta,inputs,chunks)
    emit("V7_REBUILD_EMBEDDINGS_READY",unique_inputs=len(vectors),index_entries=len(inputs),
         chunk_entries=len(chunks),duplicate_inference_avoided=len(inputs)+len(chunks)-len(vectors))
    with connect(env) as conn,conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        empty(cur)
        cur.execute("""CREATE TABLE vault.v7_registry_base (
          version text PRIMARY KEY REFERENCES auth.data_version(version),
          source_sha256 text NOT NULL,candidate_sha256 text NOT NULL,
          registry jsonb NOT NULL,embedding_meta jsonb NOT NULL)""")
        cur.execute("""CREATE TABLE rag.v7_embedding (
          doc_id text NOT NULL REFERENCES rag.document_info(document_id),
          kind text NOT NULL CHECK (kind IN ('document','passage')),
          ordinal integer NOT NULL CHECK (ordinal>=0),
          input_sha256 text NOT NULL,model_fingerprint text NOT NULL,
          vector_sha256 text NOT NULL,embedding public.vector(1024) NOT NULL,
          PRIMARY KEY(doc_id,kind,ordinal))""")
        cur.execute("GRANT SELECT ON rag.v7_embedding TO rag_user")
        cur.execute("INSERT INTO auth.data_version(version,rag_schema,vault_schema,key_fingerprint,status,note) VALUES ('v1','rag','vault',%s,'BUILDING','Isolated fresh V7 rebuild')",(fingerprint(key.hex()),))
        cur.executemany("INSERT INTO rag.document_info(document_id,document_type,metadata_status,privacy_status,source_hash,pipeline_version,privacy_reason) VALUES (%s,%s,'PENDING',%s,%s,%s,%s)",[(*d[:4],POLICY,d[4]) for d in docs.values()])
        cur.executemany("INSERT INTO rag.chunks(chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text,embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)",[(*v,vec_sql(vectors[plain(v[4])])) for v in chunks])
        cur.executemany("INSERT INTO vault.token_map(token,label,normalized,originals) VALUES (%s,%s,%s,%s)",[(t,l,n,sorted(o)) for t,(l,n,o) in mapping.items()])
        cur.executemany("INSERT INTO vault.person_mention("+",".join(COL_NAMES)+",status,policy_version,sensitivity) VALUES ("+",".join(["%s"]*len(COL_NAMES))+",'held',%s,'strict')",[tuple(Jsonb(r[n]) if n=="evidence" else r[n] for n in COL_NAMES)+(POLICY,) for r in mentions])
        cur.execute("INSERT INTO vault.v7_registry_base VALUES ('v1',%s,%s,%s,%s)",(c["source_sha256"],digest(a.candidate),Jsonb(c["registry"]),Jsonb(meta)))
        cur.executemany("INSERT INTO rag.v7_embedding VALUES (%s,%s,%s,%s,%s,%s,%s::vector)",[(d,k,i,sha(t.encode()),fp,vec_hash(vectors[t]),vec_sql(vectors[t])) for d,k,i,t in inputs])
        check(cur,a,key,plan)
        if seed is not None:
            from .v7_rebuild_append_preflight import state_from_cursor
            from .v7_rebuild_append_lab import install_payload
            base,rows,ready,summary,state_fp=state_from_cursor(a,cur,key)
            need(base==c["registry"],"INITIAL_F2_REGISTRY_DRIFT")
            payload=dict(meta=dict(seed["meta"],state_fingerprint=state_fp),records=seed["records"])
            install_payload(cur,key,payload,ready)
            emit("V7_INITIAL_F2_ATOMIC_READBACK",relation_rows=len(seed["records"]),
                 f2_model_inference=0,transaction_committed=False)
    emit("V7_REBUILD_COMMITTED",db=DB,port=PORT,ready=counts["ready"],review=counts.get("review",0),db_writes=True)


def self_test():
    class FakeDense:
        def encode(self,texts,kind):
            need(texts==["abc","def"],"REBUILD_DEDUP_TEST")
            v=np.zeros((2,1024),dtype=np.float32);v[:,0]=1;return v
    vs=encode_inputs(FakeDense(),[("a","document",0,"abc"),("a","passage",0,"abc"),("b","document",0,"def")],
        [("a#0","a",0,"x","abc",[],"abc")])
    need(len(vs)==2 and vec_hash(vec_parse(vec_sql(vs["abc"])))==vec_hash(vs["abc"]),"REBUILD_VECTOR_TEST")
    emit("V7_REBUILD_SELF_TEST_PASS")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group()
    g.add_argument("--self-test",action="store_true");g.add_argument("--migrate",action="store_true")
    g.add_argument("--apply",action="store_true");g.add_argument("--check",action="store_true")
    p.add_argument("--candidate",type=Path)
    from .v7_gb_store import DEFAULT_ARTIFACT
    from .v7_relation_assets import RELATION_SOURCE
    p.add_argument('--source',type=Path,default=RELATION_SOURCE)
    p.add_argument('--checkpoint',type=Path,default=AUDIT/'epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123')
    p.add_argument('--gb-artifact',type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--documents",type=Path,default=HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=4)
    a=p.parse_args();self_test()
    if a.self_test:return
    from .v7_team_paths import configure_paths
    configure_paths(a,relation=True)
    env=target_guard()  # validates existing local .env, not a DB connection
    key=bytes.fromhex(env["HMAC_KEY"])
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",TOKENIZERS_PARALLELISM="false")
    if a.migrate:migrate(env);return
    need(a.candidate is not None and 1<=a.threads<=8 and 1<=a.batch<=16,"REBUILD_ARGS")
    plan=load_candidate(a,key)
    emit("V7_REBUILD_PLAN",**plan[5],embedding_entries=len(plan[6]),db=DB,port=PORT)
    if a.apply:apply(a,env,key,plan)
    elif a.check:
        with connect(env) as conn,conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            check(cur,a,key,plan)
        emit("V7_REBUILD_RELOAD_OK",model_inference=False,db_writes=False)
    else:emit("V7_REBUILD_DRY_RUN",db_writes=False)


if __name__=="__main__":main()
