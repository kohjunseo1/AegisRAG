"""Offline team checks in a fresh process environment (no live DB or provider).

Run from a dedicated staging checkout with no .env. Do not use this runner to
start the server, migrate a database, or exercise a live account. It never
changes the parent shell. All independent checks are attempted and reported.
"""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
KEEP = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TMP", "TEMP",
    "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "WINDIR", "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV", "VIRTUAL_ENV", "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
}
OFFLINE = {
    "AEGIS_V7_REBUILD_E2E": "0",
    "AEGIS_V7_HOLDOUT2": "0",
    "AEGIS_V7_HOLDOUT2_FINAL": "0",
    "AEGIS_V7_HOLDOUT2_SYNTHETIC_DEMO": "0",
    "AEGIS_V7_HOLDOUT2_MANUAL_REVIEW": "0",
    "AEGIS_V7_SYNTHETIC_UI": "0",
    "AEGIS_V7_ADMIN_PREVIEW": "0",
    "AEGIS_V7_SYNTHETIC_RESTORE": "0",
    "AEGIS_V7_FINAL_SEND_SYNTHETIC": "0",
    "AEGIS_V7_REVIEW_JOBS": "0",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "1",
    "POSTGRES_DB": "aegis_offline_selftest",
    "DATA_VERSION": "v1",
    "EMBED_DIM": "1024",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "PYTHON_DOTENV_DISABLED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
}
CHECKS = (
    ("STATIC", ["tools/v7_team_preflight.py"]),
    ("PATHS", ["-m", "unittest", "discover", "-s", "tests",
               "-p", "test_v7_team_paths.py", "-v"]),
    ("CONFIG_ISOLATION", ["-c",
        "from starter import config as c; "
        "assert not (c.V7_REBUILD_E2E or c.V7_HOLDOUT2 or c.V7_HOLDOUT2_FINAL); "
        "assert (c.DB_HOST,c.DB_PORT,c.DB_NAME)==('127.0.0.1',1,'aegis_offline_selftest'); "
        "assert not c.HMAC_KEY and not c.LLM_API_KEY; "
        "print('V7_OFFLINE_CONFIG_ISOLATION_PASS')"]),
    ("RELATION_ASSETS", ["-m", "starter.v7_relation_assets", "verify"]),
    ("ACL", ["-m", "starter.v7_acl_runtime", "--self-test"]),
    ("DIALOGUE", ["-m", "starter.v7_dialogue_v2"]),
    ("ANSWER", ["-m", "starter.v7_answer_balanced"]),
    ("FINAL_UI", ["-m", "starter.v7_final_ui_preview", "--self-test"]),
    ("STORAGE", ["-m", "starter.v7_rebuild_store", "--self-test"]),
    ("GB_SELF_TEST", ["-m", "starter.v7_gb_store", "--self-test"]),
    ("REVIEW_SPANS", ["-m", "starter.v7_document_review", "--self-test"]),
    ("F2_LONG_WINDOWS", ["-m", "starter.v7_f2_inference"]),
    ("F2_APPEND_SEAL", ["-m", "starter.v7_rebuild_append_preflight", "--self-test"]),
    ("CLOUD_DRAIN", ["-m", "unittest", "server_admin.test_cloud.CloudOperationsTest.test_drain_timeout_keeps_node_excluded",
                     "server_admin.test_cloud.CloudOperationsTest.test_unknown_active_status_never_stops_server",
                     "server_admin.test_cloud.CloudOperationsTest.test_drain_recovers_after_temporary_status_timeout",
                     "server_admin.test_cloud.CloudOperationsTest.test_restart_drains_then_restarts_and_restores_traffic", "-v"]),
)


def child_env(parent):
    env = {k: v for k, v in parent.items() if k in KEEP}
    env.update(OFFLINE)
    return env


def main():
    # Never load a personal or service .env in the offline staging worktree.
    if (ROOT / ".env").exists() or (ROOT / ".env").is_symlink():
        print("TEAM_OFFLINE_REFUSED_DOTENV_PRESENT", flush=True)
        print("Use a staging worktree without .env; do not delete a real service config.")
        return 2
    # Regression: a shell left in the personal 5548 demo profile cannot
    # activate any of its flags, credentials or destination in child tests.
    polluted = dict(os.environ, AEGIS_V7_REBUILD_E2E="1",
                    AEGIS_V7_HOLDOUT2="1", AEGIS_V7_HOLDOUT2_FINAL="1",
                    DB_PORT="5545", HMAC_KEY="sentinel", LLM_API_KEY="sentinel",
                    AEGIS_V7_UNUSED_FUTURE_FLAG="1", PYTHONPATH="/invalid")
    clean = child_env(polluted)
    assert clean["AEGIS_V7_REBUILD_E2E"] == "0"
    assert clean["AEGIS_V7_HOLDOUT2_FINAL"] == "0"
    assert clean["DB_PORT"] == "1"
    assert all(k not in clean for k in ("HMAC_KEY", "LLM_API_KEY",
        "AEGIS_V7_UNUSED_FUTURE_FLAG", "PYTHONPATH"))
    print("TEAM_OFFLINE_ENV_SELF_TEST_PASS", flush=True)
    env = child_env(os.environ)
    subprocess.run(["git", "log", "-1", "--oneline"], cwd=ROOT, env=env, check=True)
    results = []
    for name, args in CHECKS:
        print("\n=== " + name + " ===", flush=True)
        try:
            code = subprocess.run([sys.executable, "-u", *args], cwd=ROOT,
                                  env=env, check=False).returncode
        except OSError as exc:
            print("TEAM_TEST_LAUNCH_FAILED", type(exc).__name__, flush=True)
            code = 125
        results.append((name, code))
        print("TEAM_CHECK", name, "PASS" if code == 0 else "FAIL",
              "exit=" + str(code), flush=True)
    print("\n=== TEAM OFFLINE SUMMARY ===", flush=True)
    for name, code in results:
        print(name, "PASS" if code == 0 else "FAIL", flush=True)
    passed = sum(code == 0 for _, code in results)
    print("TEAM_OFFLINE_RESULT", str(passed) + "/" + str(len(results)),
          "db_runtime_verified=false model_runtime_verified=false", flush=True)
    if passed != len(results):
        return 1
    print("TEAM_PHASE1_ALL_PASS (OFFLINE ONLY)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
