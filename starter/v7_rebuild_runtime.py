"""Read-only adapter for the isolated 5546 V7 rebuild storage.

The initial registry and BGE-M3 vectors come from PostgreSQL, not the
initial-candidate artifact or a whole-corpus embedding cache. Source text
is still read from the local synthetic corpus for exact offset verification.
No writes, ACL bypass on an HTTP route, or external calls here.
"""
from collections import defaultdict
import numpy as np

from .v7_rebuild_store import connect, guard, digest, sha, canonical, vec_parse, vec_hash, vector_meta
from .v7_raw_ingestion import read_source
from .v7_ingestion_stage import LABEL_COL, scope
from .s2_pseudonymizer import make_hmac_token
from .v7_ranking import require, emit
from .v7_review_registry import source_index


def read_base(cur,documents,key,*,source_sha=None):
    from .data_version import fingerprint
    guard(cur)
    cur.execute("SELECT version,key_fingerprint,status FROM auth.data_version")
    require(cur.fetchall()==[("v1",fingerprint(key.hex()),"BUILDING")],"REBUILD_RUNTIME_VERSION")
    cur.execute("SELECT registry,source_sha256,embedding_meta FROM vault.v7_registry_base WHERE version='v1'")
    records=cur.fetchall()
    require(len(records)==1,"REBUILD_RUNTIME_BASE")
    snap,source,meta=records[0]
    require(source==(source_sha if source_sha is not None else digest(documents)),"REBUILD_RUNTIME_SOURCE_HASH")
    return snap,meta,source


def read_detected(cur,documents,key):
    """Recover actual stored typed offsets from READY rows; ignore source labels."""
    from .v7_rebuild_sources import read_sources
    raw={d:r["text"] for d,r in read_sources(cur,documents,key).items()}
    cur.execute("SELECT document_id,source_hash,privacy_status,privacy_reason FROM rag.document_info")
    states=cur.fetchall()
    ids={d for d,_,_,_ in states}
    require(len(states)==len(ids) and set(raw)<=ids,"REBUILD_RUNTIME_DOC_SCOPE")
    # Supplemental hard-blocked documents intentionally have metadata only.
    # No original text is loaded, no review override, and no search scope.
    missing=ids-set(raw)
    require(all(status=="BLOCKED" and isinstance(reason,str) and reason.startswith("supplemental_blocked:")
                for d,_,status,reason in states if d in missing),"REBUILD_RUNTIME_DOC_SCOPE")
    from .v7_rebuild_store import sha
    require(all(sha(raw[d].encode())==h for d,h,_,_ in states if d in raw),"REBUILD_RUNTIME_DOC_HASH")
    for table in ("rag.v7_embedding","vault.v7_f2_score"):
        # Initial F2 bootstrap reads detected offsets before its table exists.
        if table=="vault.v7_f2_score":
            cur.execute("SELECT to_regclass(%s)",(table,))
            if cur.fetchone()[0] is None:continue
        cur.execute("SELECT count(*) FROM "+table+" t JOIN rag.document_info d ON d.document_id=t.doc_id WHERE d.privacy_status<>'READY'")
        require(cur.fetchone()[0]==0,"REBUILD_RUNTIME_NONREADY_STORAGE")
    ready={d:h for d,h,status,_ in states if status=="READY"}
    require(bool(ready),"REBUILD_RUNTIME_NO_READY")
    spans=defaultdict(dict)
    def add(d,lab,a,b,token):
        require(d in ready and lab in LABEL_COL and type(a) is int and type(b) is int and 0<=a<b<=len(raw[d]),"REBUILD_RUNTIME_SPAN")
        require(make_hmac_token(key,lab,raw[d][a:b])[0]==token,"REBUILD_RUNTIME_SPAN_TOKEN")
        require(spans[d].setdefault((lab,a,b),token)==token,"REBUILD_RUNTIME_SPAN_COLLISION")
    cur.execute("""SELECT m.doc_id,m.owner_key,m.start_offset,m.end_offset,m.mention_token,
        m.name_token,m.evidence,m.source_hash,m.data1,m.data2,m.data3,m.data4,m.data5,m.data6,m.data7
        FROM vault.person_mention m LEFT JOIN rag.document_info d ON d.document_id=m.doc_id""")
    for d,owner,a,b,mt,nt,ev,rev,*values in cur.fetchall():
        require(d in ready and rev==ready[d] and isinstance(ev,dict),"REBUILD_RUNTIME_MENTION_SCOPE")
        if mt is not None:
            require(mt=="<PERSON_"+scope(key,"mention",[d,rev,a,b])+">","REBUILD_RUNTIME_MENTION_TOKEN")
            add(d,"person",a,b,nt)
            for e in ev.get("ownership",[]):
                require(e["doc_id"]==d,"REBUILD_RUNTIME_OWNER_SCOPE")
                add(d,e["label"],e["start"],e["end"],e["value_token"])
        else:
            lab=owner.split("|")[1] if owner.startswith("orphan|") else None
            require(lab in LABEL_COL and lab!="person","REBUILD_RUNTIME_ORPHAN")
            vals=values[int(LABEL_COL[lab][-1])-1]
            require(len(vals)==1,"REBUILD_RUNTIME_ORPHAN_VALUE")
            add(d,lab,a,b,vals[0])
    rows=[]
    for d in sorted(ready):
        es=[dict(label=l,start=a,end=b) for l,a,b in sorted(spans[d],key=lambda x:(x[1],x[2],x[0]))]
        require(all(a["end"]<=b["start"] for a,b in zip(es,es[1:])),"REBUILD_RUNTIME_OVERLAP")
        rows.append((d,raw[d],es))
    cur.execute("SELECT count(*) FROM rag.chunks c LEFT JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.document_id IS NULL OR d.privacy_status<>'READY'")
    require(cur.fetchone()[0]==0,"REBUILD_RUNTIME_NONREADY_CHUNK")
    emit("V7_REBUILD_DETECTED_LOAD",documents=len(rows),mentions=sum(e["label"]=="person" for _,_,es in rows for e in es),
        attributes=sum(e["label"]!="person" for _,_,es in rows for e in es),model_inference=False)
    return rows,ready


def load_vectors(cur,meta,dense,dids,corpus,passages,indices):
    require(meta==vector_meta(dense),"REBUILD_RUNTIME_ENCODER_VERSION")
    fp=sha(canonical(meta))
    docs=[(d,"document",0,corpus.plain[d]) for d in dids]
    ps=[(d,"passage",ordinal,passages[i][0]) for d in dids for ordinal,i in enumerate(indices[d])]
    require([i for d in dids for i in indices[d]]==list(range(len(passages))),"REBUILD_RUNTIME_PASSAGE_ORDER")
    expected={(d,k,i):sha(t.encode()) for d,k,i,t in docs+ps}
    cur.execute("SELECT doc_id,kind,ordinal,input_sha256,model_fingerprint,vector_sha256,embedding::text FROM rag.v7_embedding")
    values={}
    for d,k,i,h,m,vh,vtext in cur.fetchall():
        ident=(d,k,i)
        require(ident in expected and expected[ident]==h and m==fp and ident not in values,"REBUILD_RUNTIME_VECTOR_PROVENANCE")
        v=vec_parse(vtext)
        require(v.shape==(1024,) and np.isfinite(v).all() and abs(float(np.linalg.norm(v))-1)<1e-4 and vec_hash(v)==vh,"REBUILD_RUNTIME_VECTOR_INTEGRITY")
        values[ident]=v
    require(set(values)==set(expected),"REBUILD_RUNTIME_VECTOR_COVERAGE")
    dv=np.stack([values[d,k,i] for d,k,i,_ in docs]);pv=np.stack([values[d,k,i] for d,k,i,_ in ps])
    emit("V7_REBUILD_VECTORS_LOADED",document_vectors=len(dv),passage_vectors=len(pv),
        corpus_embedding_inference=0,storage="pgvector",db_writes=False)
    return dv,pv


def self_test():
    from types import SimpleNamespace
    from .v7_rebuild_store import vec_sql
    dense=SimpleNamespace(mode="pooling_mode_cls_token")
    meta=vector_meta(dense);fp=sha(canonical(meta))
    v=np.zeros(1024,dtype=np.float32);v[0]=1
    w=np.zeros(1024,dtype=np.float32);w[1]=1
    records=[("A","passage",0,sha(b"pass"),fp,vec_hash(w),vec_sql(w)),
             ("A","document",0,sha(b"doc"),fp,vec_hash(v),vec_sql(v))]
    class Cursor:
        def execute(self,q):pass
        def fetchall(self):return records
    corpus=SimpleNamespace(plain={"A":"doc"})
    dv,pv=load_vectors(Cursor(),meta,dense,["A"],corpus,[("pass",set())],{"A":[0]})
    require(np.array_equal(dv[0],v) and np.array_equal(pv[0],w),"REBUILD_RUNTIME_VECTOR_ORDER_TEST")
    records.pop()
    try:load_vectors(Cursor(),meta,dense,["A"],corpus,[("pass",set())],{"A":[0]})
    except RuntimeError as e:require(str(e)=="REBUILD_RUNTIME_VECTOR_COVERAGE","REBUILD_RUNTIME_TEST_ERROR")
    else:raise AssertionError("REBUILD_RUNTIME_MISSING_VECTOR_ACCEPTED")
    emit("V7_REBUILD_RUNTIME_SELF_TEST_PASS")


if __name__=="__main__":self_test()
