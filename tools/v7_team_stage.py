"""Isolated local team DB + small real-model initial ingestion acceptance.

No production DB, no provider call, no personal DB writes, no reset.
Use the existing validated Conda env. Only the local GB-bound HMAC key is
read from personal .env; all stage DB passwords are generated separately.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import time

from dotenv import dotenv_values
from v7_team_offline_check import child_env

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
PRIVATE = HOME / "aegis_private_audit" / "team_stage_v1"
ENV = ROOT / ".env.team-staging"
SOURCE_ENV = HOME / "projects/aegis-v7-next/privacy-rag-e2e/.env"
H1 = HOME / "AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl"
DOCS = PRIVATE / "initial_short12.jsonl"
CANDIDATE = PRIVATE / "initial_candidate.json"
PROJECT = "aegis-v7-team-stage"
DB = "aegisrag_v7_team_stage"
COMPOSE = ["docker", "compose", "-p", PROJECT, "--env-file", str(ENV),
           "-f", "docker-compose.v7-team-stage.yml"]


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def private_file(path):
    need(path.is_file() and not path.is_symlink(), "STAGE_PRIVATE_FILE_MISSING")
    s = path.stat()
    need(s.st_uid == os.getuid() and not (s.st_mode & 0o077), "STAGE_PRIVATE_FILE_MODE")


def write_once(path, data):
    if path.exists():
        private_file(path)
        need(path.read_bytes() == data, "STAGE_EXISTING_INPUT_DRIFT")
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def runtime_env():
    env = child_env(os.environ)
    # Offline runner's inert DB values must not shadow explicit staging file.
    for name in list(env):
        if name.startswith("AEGIS_V7_") or name in (
                "DB_HOST", "DB_PORT", "POSTGRES_DB", "DATA_VERSION",
                "EMBED_DIM", "PYTHON_DOTENV_DISABLED"):
            env.pop(name)
    env["AEGIS_V7_TEAM_STAGING"] = "1"
    return env


def run(args, env):
    print("TEAM_STAGE_RUN", " ".join(str(v) for v in args), flush=True)
    subprocess.run([str(v) for v in args], cwd=ROOT, env=env, check=True)


def prepare(env):
    need(ROOT == HOME / "projects/aegis-team-staging/privacy-rag-e2e",
         "STAGE_WORKTREE_REQUIRED")
    need(not (ROOT / ".env").exists() and not (ROOT / ".env").is_symlink(),
         "STAGE_REFUSED_PERSONAL_DOTENV")
    # Refuse remote Docker engines; do not send staging secrets to remote Docker.
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        cwd=ROOT, env=env, text=True).strip()
    need(endpoint.startswith("unix://"), "STAGE_LOCAL_DOCKER_REQUIRED")
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    need(not PRIVATE.is_symlink() and PRIVATE.stat().st_uid == os.getuid()
         and not (PRIVATE.stat().st_mode & 0o077), "STAGE_PRIVATE_DIR")
    need(SOURCE_ENV.is_file() and H1.is_file(), "STAGE_LOCAL_ASSETS_MISSING")
    source = dotenv_values(SOURCE_ENV)
    need(source.get("DB_HOST")=="127.0.0.1" and source.get("DB_PORT")=="5545"
         and source.get("POSTGRES_DB")=="aegisrag_v7_e2e", "STAGE_PERSONAL_SOURCE_PROFILE")
    key = source.get("HMAC_KEY") or ""
    need(len(bytes.fromhex(key))==32, "STAGE_GB_KEY")
    if not ENV.exists():
        need(not ENV.is_symlink(), "STAGE_ENV_SYMLINK")
        existing = subprocess.check_output(
            ["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project="+PROJECT],
            cwd=ROOT, env=env, text=True).strip()
        volumes = subprocess.check_output(
            ["docker", "volume", "ls", "-q", "--filter", "label=com.docker.compose.project="+PROJECT],
            cwd=ROOT, env=env, text=True).strip()
        need(not existing and not volumes, "STAGE_EXISTING_DOCKER_WITHOUT_ENV")
        cfg = dict(AEGIS_V7_TEAM_STAGING="1", AEGIS_V7_REBUILD_E2E="1",
                   DB_HOST="127.0.0.1", DB_PORT="5549", POSTGRES_DB=DB,
                   POSTGRES_USER="admin", DATA_VERSION="v1", EMBED_DIM="1024",
                   HMAC_KEY=key)
        for name in ("POSTGRES_PASSWORD", "MIGRATION_PASSWORD", "RAG_PASSWORD", "VAULT_PASSWORD"):
            cfg[name] = secrets.token_hex(24)
        write_once(ENV, "".join(f"{k}={v}\n" for k,v in cfg.items()).encode())
    private_file(ENV)
    cfg = dotenv_values(ENV)
    expected = dict(AEGIS_V7_TEAM_STAGING="1", AEGIS_V7_REBUILD_E2E="1",
                    DB_HOST="127.0.0.1", DB_PORT="5549", POSTGRES_DB=DB,
                    POSTGRES_USER="admin", DATA_VERSION="v1", EMBED_DIM="1024", HMAC_KEY=key)
    keys = set(expected) | {"POSTGRES_PASSWORD", "MIGRATION_PASSWORD", "RAG_PASSWORD", "VAULT_PASSWORD"}
    need(set(cfg)==keys and all(cfg.get(k)==v for k,v in expected.items())
         and all(cfg.get(k) for k in keys), "STAGE_ENV_DRIFT")
    # Deterministic smoke subset: only original id/type/text, no Gold labels
    # or previous predictions. Short records intentionally isolate the
    # initial transaction from the unresolved initial long-F2 contract.
    records = []
    for line in H1.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if isinstance(row.get("text"),str) and 60 <= len(row["text"]) <= 240:
            records.append(dict(id=str(row["id"]), text=row["text"], doc_type=row.get("doc_type")))
    records = sorted(records,key=lambda x:x["id"])[:12]
    need(len(records)==12 and len({r["id"] for r in records})==12, "STAGE_SUBSET")
    data = "".join(json.dumps(r,ensure_ascii=False)+"\n" for r in records).encode()
    write_once(DOCS,data)
    print("TEAM_STAGE_SOURCE_READY", "documents=12", "sha256="+hashlib.sha256(data).hexdigest(),
          "gold_used=false", flush=True)
    return cfg


def connect(cfg):
    import psycopg
    return psycopg.connect(host="127.0.0.1",port=5549,dbname=DB,user="migration_user",
                           password=cfg["MIGRATION_PASSWORD"],connect_timeout=3)


def wait_db(cfg):
    import psycopg
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        try:
            with connect(cfg) as c,c.cursor() as cur:
                cur.execute("SELECT current_database(),current_user")
                need(cur.fetchone()==(DB,"migration_user"), "STAGE_DB_IDENTITY")
                return
        except psycopg.OperationalError:
            time.sleep(2)
    raise RuntimeError("STAGE_DB_NOT_READY")


def inventory(cfg):
    with connect(cfg) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT current_database(),current_user")
        need(cur.fetchone()==(DB,"migration_user"), "STAGE_DB_IDENTITY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        need(cur.fetchall()==[("0010",)],"STAGE_SCHEMA")
        cur.execute("SELECT count(*) FROM rag.document_info")
        n=cur.fetchone()[0]
        cur.execute("SELECT to_regclass('vault.v7_registry_base'),to_regclass('vault.v7_f2_meta'),to_regclass('vault.v7_f2_score')")
        exists=tuple(x is not None for x in cur.fetchone())
        need((n==0 and not any(exists)) or (n==12 and all(exists)), "STAGE_PARTIAL_OR_UNEXPECTED_STATE")
        return n


def verify_f2(cfg):
    with connect(cfg) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status")
        states=dict(cur.fetchall())
        need(sum(states.values())==12 and states.get("READY",0)>0,"STAGE_STATE_COUNTS")
        for table in ("rag.chunks","rag.v7_embedding","vault.person_mention","vault.v7_f2_score"):
            cur.execute("SELECT count(*) FROM "+table+" t JOIN rag.document_info d ON d.document_id=t.doc_id WHERE d.privacy_status<>'READY'")
            need(cur.fetchone()[0]==0,"STAGE_NONREADY_INDEX")
        cur.execute("SELECT count(*) FROM vault.v7_f2_meta")
        need(cur.fetchone()[0]==1,"STAGE_F2_META_COUNT")
        cur.execute("SELECT count(*) FROM vault.v7_f2_score")
        rows=cur.fetchone()[0]
    print("TEAM_STAGE_INITIAL_DB_PASS",json.dumps(dict(states=states,f2_rows=rows,
          migration="0010",nonready_index_rows=0,db_runtime_verified=True,
          external_provider_calls=0),ensure_ascii=False),flush=True)


def main():
    if len(sys.argv)!=2 or sys.argv[1] not in ("prepare","initial"):
        raise SystemExit("Usage: python tools/v7_team_stage.py {prepare|initial}")
    env=runtime_env()
    cfg=prepare(env)
    py=sys.executable
    run([py,"-m","starter.v7_relation_assets","verify"],env)
    run([py,"-m","starter.v7_gb_store","--verify"],env)
    run(COMPOSE+["up","-d"],env)
    wait_db(cfg)
    run([py,"-m","starter.v7_rebuild_store","--migrate"],env)
    n=inventory(cfg)
    print("TEAM_STAGE_MIGRATION_PASS", "port=5549", "revision=0010",
          "documents="+str(n),flush=True)
    if sys.argv[1]=="prepare":
        return
    if n==0 and not CANDIDATE.exists():
        run([py,"-m","starter.v7_relation_entry","raw-ingestion","--documents",DOCS,
             "--out",CANDIDATE,"--threads","4","--batch","4"],env)
    private_file(CANDIDATE)
    args=[py,"-m","starter.v7_rebuild_store","--documents",DOCS,"--candidate",CANDIDATE,
          "--threads","4","--batch","4"]
    if n==0:
        run(args+["--apply"],env)
    run(args+["--check"],env)
    verify_f2(cfg)
    print("TEAM_STAGE_INITIAL_COMPLETE",flush=True)


if __name__=="__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print("TEAM_STAGE_FAILED",str(exc),flush=True)
        sys.exit(1)
