"""Check frozen engine plus exact approved packaging-only changes."""
import hashlib
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
LOCK=json.loads((ROOT/"scripts/relation_packaging_lock.json").read_text())
PROTECTED=("starter/","server.py","web/","server_admin/","migrations/","init/",
           "models/v7_model_release.json","requirements.txt",
           "scripts/run_v7_portfolio_demo.sh","docker-compose.v7-holdout2-final.yml")

def git(*args):return subprocess.check_output(["git",*args],cwd=ROOT)
def sha(b):return hashlib.sha256(b).hexdigest()
def names(b):return {p.decode() for p in b.split(b"\0") if p}

def main():
    changed=names(git("diff","--name-only","-z",LOCK["engine"],"--",*PROTECTED))
    untracked=names(git("ls-files","--others","--exclude-standard","-z","--",*PROTECTED))
    expected=set(LOCK["files"])
    if (changed|untracked)-expected:
        raise SystemExit("UNAPPROVED_ENGINE_DRIFT: "+str(sorted((changed|untracked)-expected)))
    for path,digest in LOCK["files"].items():
        if not (ROOT/path).is_file() or sha((ROOT/path).read_bytes())!=digest:
            raise SystemExit("PACKAGING_FILE_DRIFT: "+path)
    for path in ("starter/v7_reer_bridge.py","starter/v7_raw_ingestion.py"):
        if (ROOT/path).read_bytes()!=git("show",LOCK["engine"]+":"+path):
            raise SystemExit("SIGNED_SOURCE_DRIFT: "+path)
    print("PORTFOLIO_FROZEN_ENGINE_MATCH (approved packaging-only adapter)")

if __name__=="__main__":main()
