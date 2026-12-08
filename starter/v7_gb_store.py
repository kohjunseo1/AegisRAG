"""Explicit one-time export and fail-closed reload of the frozen Synth2 GB fit.

No document/Gold/DB access, external calls or automatic training on load.
The pickle is authenticated before deserialization; only locally exported
artifacts under the private audit directory are supported.
"""
import argparse
import hashlib
import hmac
from importlib.metadata import version
import json
import os
from pathlib import Path
import pickle
import platform
import stat
import tempfile
from . import v7_reer_bridge as J
from .v7_relation_assets import RELATION_SOURCE, relation_payload

DEFAULT_ARTIFACT=J.AUDIT/"e2e_runtime"/"models"/"gb_synth2_v1.bin"
MAGIC=b"AEGIS_V7_GB_V1\n"
MAX_BYTES=128*1024*1024
EXPECTED={"training_pairs":4496,"positive_pairs":3141,"feature_count":115,
          "validation_tp":107,"validation_fp":1,"validation_fn":8}
# Keep the existing sklearn/numpy/scipy environment; do not require unrelated ML backends.
PACKAGES=("numpy","scikit-learn","scipy")


def canonical(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()


def need(ok,code):
    J.require(ok,code)


def metadata(a,S):
    C,E=S.C,S.E
    need(C.SHA==J.DATA_SHA and J.sha(a.checkpoint/"best.safetensors")==C.CK,
         "GB_CHECKPOINT_DRIFT")
    sources=sorted(a.source.glob("*.py"))
    need(sources and (a.source/"benchmark_a187_scope.py").is_file(),"GB_SOURCE_MISSING")
    team=J.AUDIT/"source_cache/team4"/E.REV
    team_files=sorted(team.rglob("*.py"))
    need(team_files,"GB_TEAM_SOURCE_MISSING")
    return dict(schema="aegis_gb_synth2_v1",training_data_sha256=C.SHA,
        f2_checkpoint_sha256=C.CK,policies_sha256=J.sha(a.checkpoint/"policies.json"),
        base_revision=J.REV,tool_pin=J.PIN,team4_revision=E.REV,
        source_sha256={p.name:J.sha(p) for p in sources},
        team4_sha256={str(p.relative_to(team)):J.sha(p) for p in team_files},
        bridge_sha256=J.sha(Path(J.__file__)),python=platform.python_version(),
        packages={p:version(p) for p in PACKAGES},expected=EXPECTED)


def signature(key,body):
    need(isinstance(key,bytes) and len(key)==32,"GB_KEY")
    derived=hmac.digest(key,b"aegisrag/v7/gb-artifact-auth/v1","sha256")
    return hmac.digest(derived,body,"sha256")


def validate_fit(fit):
    need(isinstance(fit,(tuple,list)) and len(fit)>=1 and
         len(getattr(fit[0],"feature_names_",[]))==EXPECTED["feature_count"],
         "GB_FEATURE_SCHEMA")
    return fit


def encode(fit,meta,key):
    body=canonical(meta)+b"\n"+pickle.dumps(validate_fit(fit),protocol=4)
    result=MAGIC+signature(key,body)+body
    need(len(result)<=MAX_BYTES,"GB_SIZE")
    return result


def decode(data,meta,key):
    need(len(data)<=MAX_BYTES and data.startswith(MAGIC) and
         len(data)>len(MAGIC)+32,"GB_FORMAT")
    pos=len(MAGIC);tag=data[pos:pos+32];body=data[pos+32:]
    need(hmac.compare_digest(tag,signature(key,body)),"GB_AUTH_FAILED")
    header,sep,payload=body.partition(b"\n")
    need(sep and header==canonical(meta),"GB_METADATA_DRIFT")
    # Authentication and exact environment binding precede pickle loading.
    return validate_fit(pickle.loads(payload))


def private_path(path):
    path=Path(path)
    need(path.is_absolute() and path.resolve().is_relative_to(J.AUDIT.resolve())
         and not path.is_symlink(),"GB_ARTIFACT_PATH")
    return path


def read_private(path):
    path=private_path(path)
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and
             not (s.st_mode&0o077) and s.st_size<=MAX_BYTES,"GB_FILE_PERMISSIONS")
        data=f.read(MAX_BYTES+1)
    return data


def write_new(path,data):
    path=private_path(path)
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".gb-")
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        # Atomic publication without replacing a previously validated artifact.
        os.link(tmp,path)
    finally:
        os.unlink(tmp)


def load(a,key,S):
    path=private_path(getattr(a,"gb_artifact",DEFAULT_ARTIFACT))
    need(path.is_file(),"GB_ARTIFACT_MISSING_RUN_EXPLICIT_EXPORT")
    data=read_private(path)
    fit=decode(data,metadata(a,S),key)
    J.emit("V7_GB_ARTIFACT_LOADED",feature_count=EXPECTED["feature_count"],
           artifact_sha256=hashlib.sha256(data).hexdigest(),training_executed=False,
           fit_component_types=[type(x).__module__+"."+type(x).__qualname__ for x in fit],
           db_writes=False)
    return fit


def export(a,key,S):
    from .s2_pseudonymizer import make_hmac_token
    from .v7_raw_ingestion import load_relation_policies
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    path=private_path(a.gb_artifact)
    need(not path.exists(),"GB_ARTIFACT_ALREADY_EXISTS")
    meta=metadata(a,S)
    model={"locked_policies":load_relation_policies(a)}
    payload=json.loads(J.locate_payload(a.data).read_text())
    need(payload["base_revision"]==J.REV and payload["source_revision"]==S.E.REV,
         "GB_TRAIN_PAYLOAD")
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False)
    t4=S.E.team4_source(J.AUDIT/"source_cache/team4"/S.E.REV,False)
    def on_validated(fit,vs,scores):
        data=encode(fit,meta,key)
        restored=decode(data,meta,key)
        scores2=S.C.scores_for(restored,vs)
        need(scores2.keys()==scores.keys() and
             all(float(scores2[p])==float(scores[p]) for p in scores),
             "GB_SERIALIZATION_SCORE_DRIFT")
        need(metadata(a,S)==meta,"GB_EXPORT_ASSET_DRIFT")
        write_new(path,data)
        need(read_private(path)==data,"GB_ARTIFACT_READBACK")
        J.emit("V7_GB_ARTIFACT_EXPORTED",artifact=str(path),
               artifact_sha256=hashlib.sha256(data).hexdigest(),
               validation_pairs_scored=len(scores),score_differences=0,
               training_executed=True,db_writes=False,**EXPECTED)
    with threadpool_limits(limits=a.threads):
        J.train_gb(a,payload,model,own,token,refine,nodes_for,t4,suffix,S,
                   on_validated=on_validated)


def self_test():
    from types import SimpleNamespace
    fit=(SimpleNamespace(feature_names_=["f"+str(i) for i in range(115)]),)
    meta={"test":1};key=b"T"*32
    data=encode(fit,meta,key)
    need(decode(data,meta,key)[0].feature_names_==fit[0].feature_names_,"GB_TEST")
    for bad,m,k,expected in ((data[:-1]+bytes([data[-1]^1]),meta,key,"GB_AUTH_FAILED"),
                             (data,meta,b"U"*32,"GB_AUTH_FAILED"),
                             (data,{"test":2},key,"GB_METADATA_DRIFT")):
        try:decode(bad,m,k)
        except RuntimeError as e:need(str(e)==expected,"GB_TEST_WRONG_ERROR")
        else:raise RuntimeError("GB_TEST_ACCEPTED_INVALID")
    J.emit("V7_GB_STORE_SELF_TEST_PASS")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--self-test",action="store_true")
    g.add_argument("--export",action="store_true")
    g.add_argument("--verify",action="store_true")
    p.add_argument("--gb-artifact",type=Path,default=DEFAULT_ARTIFACT)
    p.add_argument("--source",type=Path,default=RELATION_SOURCE)
    p.add_argument("--data",type=Path,default=relation_payload())
    p.add_argument("--checkpoint",type=Path,default=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=J.AUDIT/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=J.AUDIT/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--threads",type=int,default=4)
    a=p.parse_args();self_test()
    if a.self_test:return
    need(1<=a.threads<=8,"GB_THREADS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    from .v7_acl_runtime import target_guard
    key=bytes.fromhex(target_guard()["HMAC_KEY"])  # configuration only; no DB connection
    with tempfile.TemporaryDirectory(prefix="v7-gb-") as td:
        J.install_imports(a.source,Path(td))
        import benchmark_a187_scope as S
        if a.export:export(a,key,S)
        else:load(a,key,S)


if __name__=="__main__":main()
