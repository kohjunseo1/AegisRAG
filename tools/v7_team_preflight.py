"""Read-only syntax/contract checks. Does not imply DB or model E2E success."""
from pathlib import Path
import ast
import shutil
import subprocess
import sys
import json

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def main():
    errors = []
    count = 0
    for top in ("starter", "server_admin", "migrations", "tools"):
        for path in sorted((ROOT / top).rglob("*.py")):
            try:
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path.relative_to(ROOT)))
                count += 1
            except (SyntaxError, UnicodeError) as exc:
                errors.append(f"{path.relative_to(ROOT)}: {type(exc).__name__} line={getattr(exc, 'lineno', None)}")
    ast.parse(read("server.py"), filename="server.py")
    revisions = {}
    for path in sorted((ROOT / "migrations/versions").glob("*.py")):
        obj = {}
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign):
                for key in node.targets:
                    if isinstance(key, ast.Name) and key.id in ("revision", "down_revision"):
                        obj[key.id] = ast.literal_eval(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in ("revision", "down_revision"):
                obj[node.target.id] = ast.literal_eval(node.value)
        if "revision" not in obj:
            continue
        rev = obj["revision"]
        if rev in revisions:
            errors.append("DUPLICATE_REVISION " + rev)
        revisions[rev] = obj.get("down_revision")
    if revisions.get("0008") != "0007" or revisions.get("0009") != "0008" or revisions.get("0010") != "0009":
        errors.append("MIGRATION_CHAIN_0007_0008_0009_0010")
    if len(set(revisions) - {v for v in revisions.values() if isinstance(v,str)}) != 1:
        errors.append("MIGRATION_HEAD_COUNT")
    if "ALL" not in read("migrations/versions/0008_policy_search_all.py"):
        errors.append("TEAM_ALL_MIGRATION_MISSING")
    for name, needle in (
        ("server.py", "V7_TEAM_SERVICE_NOT_VALIDATED_USE_ISOLATED_STAGING"),
        ("server.py", "RedirectResponse('/chat',status_code=303)"),
        ("server.py", "/__node/active"),
        ("server.py", '@app.get("/staff")'),
        ("web/staff_login.html", "location.replace('/chat')"),
        ("starter/v7_acl_runtime.py", 'if col=="ALL":'),
        ("starter/v7_rebuild_store.py", "install_payload(cur,key,payload,ready)"),
        ("starter/v7_admin_documents.py", "ingest_rows("),
        ("web/business_admin.js", "v7_review_available"),
        ("web/admin.html", 'href="/chat" role="menuitem"'),
    ):
        if needle not in read(name):
            errors.append(name + ": missing expected contract")
    js_count = 0
    if shutil.which("node"):
        for top in ("web", "server_admin/web"):
            for path in sorted((ROOT / top).glob("*.js")):
                result = subprocess.run(["node", "--check", str(path)], capture_output=True)
                if result.returncode:
                    errors.append(str(path.relative_to(ROOT)) + ": JS syntax error")
                else:
                    js_count += 1
    else:
        print("NODE_SYNTAX_SKIPPED: node is not installed")
    print(json.dumps(dict(python_files=count+1, js_files=js_count, revisions=revisions,
                          errors=errors, db_runtime_verified=False, model_runtime_verified=False),
                     ensure_ascii=False, sort_keys=True))
    if errors:
        return 1
    print("V7_TEAM_STATIC_PREFLIGHT_PASS (NOT E2E)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
