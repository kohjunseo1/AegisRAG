#!/usr/bin/env bash
# Personal local synthetic profile only. Never used by team production.
set -euo pipefail
cd "$(dirname "$0")/.."
BASELINE="1db8944217b55547d1a357d0bc8d286965072d41"

verify_engine() {
  if ! git diff --quiet "$BASELINE" -- starter/ server.py web/ server_admin/ migrations/ init/ models/v7_model_release.json requirements.txt scripts/run_v7_portfolio_demo.sh docker-compose.v7-holdout2-final.yml; then
    echo "Frozen engine differs from validated baseline; inspect local changes before replay." >&2
    exit 1
  fi
  echo "PORTFOLIO_FROZEN_ENGINE_MATCH"
}
case "${1:-help}" in
  check)
    verify_engine
    python -m py_compile starter/v7_record_scope.py starter/v7_final_ui_preview.py starter/v7_demo_final_check.py
    python -m starter.v7_dialogue_v2
    python -m starter.v7_answer_balanced
    python -m starter.v7_final_ui_preview --self-test
    echo "PORTFOLIO_SELF_TEST_PASS"
    ;;
  serve)
    verify_engine
    exec bash scripts/run_v7_portfolio_demo.sh
    ;;
  replay)
    verify_engine
    export AEGIS_V7_REBUILD_E2E=1
    export AEGIS_V7_HOLDOUT2=1
    export AEGIS_V7_HOLDOUT2_FINAL=1
    export AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO=1
    export AEGIS_V7_HOLDOUT2_MANUAL_REVIEW=1
    exec python -u -m starter.v7_demo_final_check --acl-fixture --interval 10
    ;;
  inventory)
    python scripts/portfolio_inventory.py
    printf '\n=== Git status (read-only) ===\n'
    git status --short --untracked-files=normal
    printf '\n=== Ignored files, dry run ONLY; not a deletion list ===\n'
    git clean -ndX
    ;;
  help|-h|--help)
    echo "Usage: bash scripts/portfolio.sh {check|serve|replay|inventory}"
    ;;
  *)
    echo "Unknown command; use check, serve, replay or inventory." >&2
    exit 2
    ;;
esac
