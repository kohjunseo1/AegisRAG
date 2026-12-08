"""Repository-owned relation source and explicit private training asset paths.
The signed bridge and raw ingestion modules are deliberately unchanged.
No model training, external requests, or DB writes during asset checks.
"""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from . import v7_reer_bridge as J

ROOT = Path(__file__).resolve().parents[1]
RELATION_SOURCE = ROOT / "vendor/relation_v7"
SOURCE_DIGEST = "3b39994e27ddcced32a190e8d29c987e8b9bd8947590841ae339aba8f88d7a44"
OWN_PIN = "693bc3190ebbbb7f156a986848628afa80c8aba2"
TEAM4_REV = "5c0eb19126a39296a6d41d6ea951904f7e7f3f47"
TEAM4_HASH = {
    "person_resolve.py": "fb3f8c87bf3c2157d3c88039755f32ea95c71db0fa2e3db783d453107c73a643",
    "pii_pipeline.py": "724027acbc3bed48e9c66da504b3eb4a82d96c690336774a0856022cf1743170",
}


def relation_payload():
    # The original bridge verifies this exact training payload hash.
    return Path(os.environ.get("AEGIS_V7_RELATION_PAYLOAD") or
                J.AUDIT / "epr17/data/epr16f_synthetic.json").expanduser().resolve()


def verify_assets():
    actual = {p.name: J.sha(p) for p in sorted(RELATION_SOURCE.glob("*.py"))}
    manifest = json.loads((RELATION_SOURCE / "source_manifest.json").read_text())
    digest = hashlib.sha256("".join(f"{n} {h}\n" for n,h in sorted(actual.items())).encode()).hexdigest()
    J.require(len(actual) == 31 and actual == manifest and digest == SOURCE_DIGEST,
              "RELATION_VENDOR_HASH_DRIFT")
    for name in J.TOOLS:
        subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", J.PIN+":tools/"+name+".py"], check=True)
    for name in ("person_rules", "person_ownership"):
        subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", OWN_PIN+":starter/"+name+".py"], check=True)
    team = J.AUDIT / "source_cache/team4" / TEAM4_REV
    J.require({str(p.relative_to(team)): J.sha(p) for p in team.rglob("*.py")} == TEAM4_HASH,
              "RELATION_TEAM4_SOURCE_DRIFT")
    J.require(relation_payload().is_file() and J.sha(relation_payload()) == J.DATA_SHA,
              "RELATION_PAYLOAD_HASH_DRIFT")
    J.emit("V7_PACKAGED_RELATION_ASSETS_PASS", source_files=31, pinned_tools=len(J.TOOLS),
           team_source_files=2, db_writes=False)


def verify_db():
    # Exact same sealed metadata check as the final UI review preload.
    from . import config
    from .v7_acl_runtime import target_guard
    from .v7_rebuild_store import connect
    from .v7_rebuild_review_ui import state
    from .v7_rebuild_append_preflight import identity
    from .v7_gb_store import DEFAULT_ARTIFACT, load
    J.require(config.V7_HOLDOUT2_FINAL and config.V7_REBUILD_E2E and
              config.DB_PORT == 5548, "PACKAGED_VERIFY_FINAL_LOCAL_DB_ONLY")
    a = SimpleNamespace(documents=J.AUDIT/"holdout2/improved_v1/holdout2_public.jsonl",
        source=RELATION_SOURCE, data=relation_payload(),
        checkpoint=J.AUDIT/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123",
        cache=J.AUDIT/"epr17/epr18c3_cpu_scores",
        root=J.AUDIT/"external_datasets/team4"/TEAM4_REV,
        gb_artifact=DEFAULT_ARTIFACT, model_dir=None, threads=4, batch=8, allow_download=False)
    env=target_guard(); key=bytes.fromhex(env["HMAC_KEY"])
    with connect(env) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        base,_,_,_,ready,payload,_,docs=state(cur,a,key)
        with tempfile.TemporaryDirectory(prefix="v7-packaged-check-") as td:
            J.install_imports(a.source,Path(td))
            import benchmark_a187_scope as S
            load(a,key,S)
            J.require(payload["meta"]==identity(a,S,base,payload["meta"]["state_fingerprint"]),
                      "PACKAGED_F2_META_DRIFT")
    J.emit("V7_PACKAGED_F2_METADATA_PASS",ready=len(ready),documents=len(docs),
           db_writes=False,model_inference=False,training_executed=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("verify","verify-db"))
    a=p.parse_args()
    verify_assets()
    if a.action=="verify-db":verify_db()


if __name__=="__main__":main()
