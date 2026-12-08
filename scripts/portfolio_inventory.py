"""Read-only tracked Python dependency inventory; no runtime imports.

All literal references to starter/server_admin modules count conservatively,
including imports inside functions and references in strings/comments.
Not reachable is NOT equivalent to unused (dynamic imports, external tooling,
tests, data paths, and historical reproducibility may still require files).
"""
import ast
from pathlib import Path
import re
import subprocess
import tokenize

ROOT = Path(__file__).resolve().parent.parent
MODULE = re.compile(r"\b(?:starter|server_admin)\.([A-Za-z_]\w*)\b")
ROOTS = ("server.py", "starter/v7_final_ui_preview.py",
         "starter/v7_rebuild_review_backend.py")
REPLAY = ("starter/v7_demo_final_check.py",)


def inventory():
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.py"], cwd=ROOT
    ).decode("utf-8").split("\0")
    paths = {p for p in tracked if p}
    by_module = {p[:-3].replace("/", "."): p for p in paths}
    edges = {p: set() for p in paths}
    problems = []
    for p in sorted(paths):
        try:
            with tokenize.open(ROOT / p) as f:
                source = f.read()
            tree = ast.parse(source, filename=p)
        except (OSError, UnicodeError, SyntaxError) as e:
            problems.append((p, type(e).__name__))
            continue
        package = p.rsplit("/", 1)[0].replace("/", ".") if "/" in p else ""
        names = set(re.findall(r"\b(?:starter|server_admin)\.[A-Za-z_]\w*", source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    parts = package.split(".") if package else []
                    if node.level > len(parts):
                        continue
                    parent = ".".join(parts[:len(parts)-node.level+1])
                    base = ".".join(x for x in (parent, node.module) if x)
                else:
                    base = node.module or ""
                names.add(base)
                names.update(base + "." + a.name for a in node.names if base)
        for name in names:
            while name:
                if name in by_module:
                    edges[p].add(by_module[name])
                name = name.rpartition(".")[0]
        # A bare module name in a string/comment can be an invocation or
        # dynamically loaded dependency. Count it too; favor over-retention.
        for n in set(re.findall(r"\bv7_[A-Za-z0-9_]+\b", source)):
            target = by_module.get("starter." + n)
            if target:
                edges[p].add(target)
    def closure(roots):
        seen = set()
        todo = list(roots)
        while todo:
            p = todo.pop()
            if p in seen or p not in paths:
                continue
            seen.add(p)
            todo.extend(edges[p] - seen)
        return seen
    runtime = closure(ROOTS)
    replay = closure(REPLAY) - runtime
    other = paths - runtime - replay
    print("TRACKED_PYTHON", len(paths))
    for label, items in (("RUNTIME_OR_REFERENCED", runtime),
                         ("REPLAY_ADDITIONAL", replay),
                         ("OTHER_RETAIN_PENDING_AUDIT", other)):
        print("\n" + label, len(items))
        for p in sorted(items):
            print(p)
    print("\nPARSE_ERRORS", len(problems))
    for p, kind in problems:
        print(p, kind)
    print("STATIC_ONLY: not a safe-delete list")
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    inventory()
