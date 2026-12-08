#!/usr/bin/env bash
# Local synthetic-only demo; never use this profile in the team deployment.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(basename "$PWD")" != "privacy-rag-e2e" ]]; then
  echo "Run from the existing privacy-rag-e2e local worktree." >&2
  exit 1
fi
export AEGIS_V7_REBUILD_E2E=1
export AEGIS_V7_HOLDOUT2=1
export AEGIS_V7_HOLDOUT2_FINAL=1
export AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO=1
export AEGIS_V7_HOLDOUT2_MANUAL_REVIEW=1
export AEGIS_V7_SYNTHETIC_UI=1
export AEGIS_V7_FINAL_UI=1
export AEGIS_V7_ADMIN_PREVIEW=1
export AEGIS_V7_REBUILD_REVIEW=1
export AEGIS_V7_NAME_CE4=1
export AEGIS_V7_RELEVANCE_GATE=1
export AEGIS_V7_REGION_QUERY_V2=1
export AEGIS_V7_NAME_CONTEXT_V2=1
export AEGIS_V7_LOCAL_PRIOR_V4=1
export AEGIS_V7_RETRIEVAL_V5=1
export AEGIS_V7_SEMANTIC_V6=1
export AEGIS_V7_EVIDENCE_V7=1
export AEGIS_V7_QUERY_RECOVERY_V8=1
export AEGIS_V7_SYNTHETIC_RESTORE=1
export AEGIS_V7_FINAL_SEND_SYNTHETIC=1
export AEGIS_V7_ANSWER_BALANCED=1
export AEGIS_V7_ANSWER_VERIFY=1
export AEGIS_V7_ANSWER_REPAIR_ONLY=1
export AEGIS_V7_DIALOGUE_V2=1
export AEGIS_V7_AUTO_REVIEW=0
export AEGIS_V7_ANSWER_V2=0
export AEGIS_V7_ANSWER_V3=0
export AEGIS_V7_ANSWER_V4=0
export AEGIS_V7_THREADS=4
python - <<'PY'
from starter.v7_acl_runtime import target_guard
from starter.v7_rebuild_store import connect, guard
from starter.v7_rebuild_append_lab import table_state
env = target_guard()
with connect(env) as conn, conn.cursor() as cur:
    cur.execute("SET TRANSACTION READ ONLY")
    guard(cur)
    if not table_state(cur):
        raise SystemExit("F2 storage is missing; finish baseline setup first.")
print("LOCAL_DEMO_PREFLIGHT_PASS")
PY
exec python -m uvicorn server:app --host 127.0.0.1 --port 8080
