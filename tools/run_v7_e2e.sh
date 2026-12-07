#!/usr/bin/env bash
# Local synthetic E2E only. Review indexing is explicit and administrator-approved.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! nc -z 127.0.0.1 5545; then
  docker start aegisrag-v7-e2e-db-1
fi
export SERVER_ADMIN_STATE_DIR="$HOME/aegis_private_audit/business-admin-v7"
export AEGIS_V7_SYNTHETIC_UI=1 AEGIS_V7_ADMIN_PREVIEW=1 AEGIS_V7_FREE_QUERY=1
export AEGIS_V7_GATE_PRUNE=1 AEGIS_V7_CE_BUCKET=1 AEGIS_V7_CE_INT8=1
export AEGIS_V7_TYPED_RECORDS=0 AEGIS_V7_EVIDENCE_FIRST=1 AEGIS_V7_GROUNDED_SUMMARY=1
export AEGIS_V7_DIRECT_ANSWER=1 AEGIS_V7_PLAIN_ANSWER=0 AEGIS_V7_ALIAS_ANSWER=1
export AEGIS_V7_FOCUSED_GENERATION=0 AEGIS_V7_ANSWER_AUDIT=0 AEGIS_V7_ANSWER_SHADOW=0
export AEGIS_V7_E2E_RECALL=0 AEGIS_V7_WARMUP=1 AEGIS_V7_THREADS=2
export AEGIS_V7_SYNTHETIC_RESTORE=1 AEGIS_V7_AUTO_REVIEW=1
python -m compileall -q starter server.py
python -m starter.v7_restore --prepare-audit
python -m starter.v7_conversation
python -m starter.v7_record_lookup
python -m starter.v7_evidence_gate
python -m starter.v7_acl_runtime --self-test
python -m starter.v7_document_review --check-storage
exec python -m uvicorn server:app --host 127.0.0.1 --port 8000 --workers 1
