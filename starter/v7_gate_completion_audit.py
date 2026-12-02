"""Read-only audit of the CURRENT runtime identity gate on A187/88.
No ranking, HCX, identity confirmation, restoration, DB writes or Holdout2.
Gold is loaded only after every gate decision is frozen.
"""
import argparse
import json
import os
import time
from collections import Counter, defaultdict
from types import SimpleNamespace


def person_shape(names, evidence, allowed, suffix):
    """Number the query targets; never export names, tokens or group IDs."""
    result = []
    for i, name in enumerate(names, 1):
        exact = defaultdict(set)
        other = defaultdict(set)
        for doc, group, actual in evidence.mentions.values():
            if doc not in allowed:
                continue
            if actual == name:
                exact[doc].add(group)
            elif suffix(actual, name):
                other[doc].add(group)
        result.append(dict(target=i, exact_doc_ids=sorted(exact),
                           suffix_doc_ids=sorted(other),
                           exact_groups=len(set().union(*exact.values())) if exact else 0,
                           possible_groups=len(set().union(*exact.values(), *other.values())),
                           per_doc_exact_group_count={d: len(gs) for d, gs in sorted(exact.items())}))
    return result


def annotate(rows, gold, allowed, source):
    if len(rows) != len(gold) or {r["qid"] for r in rows} != set(gold):
        raise RuntimeError("GOLD_QUERY_SCOPE")
    for r in rows:
        expected = gold[r["qid"]]
        if not expected <= source:
            raise RuntimeError("GOLD_DOCUMENT_SCOPE")
        ready = expected & allowed
        eligible = set(r["eligible_ids"])
        if not eligible <= allowed:
            raise RuntimeError("GATE_SCOPE")
        r.update(ready_gold_ids=sorted(ready),
                 pending_gold_ids=sorted(expected - allowed),
                 gate_missing_ready_gold_ids=sorted(ready - eligible))
        targets = [set(t["exact_doc_ids"]) for t in r["targets"]]
        union = set().union(*targets) if targets else set()
        joint = set.intersection(*targets) if targets else set()
        r["ready_gold_with_any_exact_name"] = sorted(ready & union)
        r["ready_gold_with_all_exact_names"] = sorted(ready & joint)
    return rows


def self_test():
    ev = SimpleNamespace(mentions={"p": ("A", "g1", "가상민"),
                                    "q": ("B", "g2", "가상민"),
                                    "r": ("B", "g3", "가상진"),
                                    "s": ("C", "g4", "가상민")})
    shape = person_shape(["가상민", "가상진"], ev, {"A", "B"}, lambda a, b: False)
    assert shape[0]["exact_groups"] == 2 and shape[0]["exact_doc_ids"] == ["A", "B"]
    assert shape[1]["exact_doc_ids"] == ["B"]
    rows = [dict(qid="Q", targets=shape, eligible_ids=[])]
    annotate(rows, {"Q": {"A", "B", "C"}}, {"A", "B"}, {"A", "B", "C"})
    assert rows[0]["ready_gold_with_all_exact_names"] == ["B"]
    assert rows[0]["gate_missing_ready_gold_ids"] == ["A", "B"]
    assert rows[0]["pending_gold_ids"] == ["C"]
    assert "가상민" not in json.dumps(rows, ensure_ascii=False)
    print("V7_GATE_COMPLETION_SELF_TEST_PASS", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--threads", type=int, default=2)
    a = p.parse_args()
    self_test()
    if a.self_test:
        return
    from . import v7_ui_preview as ui
    from .business_admin import connection
    from .v7_acl_runtime import prepare_query, load_scope, synthetic_admin_enabled
    from .v7_evidence_gate import prepare_packet
    from .v7_ranking import suffix
    from .v7_answer_replay import sanitize_again
    ui.need(1 <= a.threads <= 8, "THREADS")
    ui.preflight()
    source = ui.source_hashes()
    # Same persisted account and preview restriction as ui.preload; no fake user
    # or document metadata. This is an offline synthetic developer audit.
    with connection() as conn:
        admin = conn.execute("""SELECT u.user_id,u.role_code,u.status,u.must_change_password,r.can_manage_users
            FROM auth.user_info u JOIN auth.role_info r USING(role_code)
            WHERE u.login_id='businessadmin'""").fetchone()
    ui.need(admin and synthetic_admin_enabled(admin), "ADMIN_PREVIEW_ACCOUNT_NOT_READY")
    scope = load_scope(admin, set(source), synthetic_admin=True)
    ui.need(scope is not None and len(scope.allowed) == 184, "ADMIN_FULL_SCOPE_PREFLIGHT")
    detector = ui.load_detector(SimpleNamespace(threads=a.threads, model_dir=None))
    queries = {}
    for row in ui.read_jsonl(ui.EVAL / "holdout_retrieval_queries.jsonl"):
        vals = [row[k] for k in ("query", "question", "text") if isinstance(row.get(k), str)]
        ui.need(vals and len(set(vals)) == 1 and row["qid"] not in queries, "QUERY_FORMAT")
        queries[row["qid"]] = vals[0]
    ui.need(len(queries) == 88, "QUERY_COUNT")
    rows = []
    states = Counter()
    for i, (qid, query) in enumerate(queries.items(), 1):
        qstatus, prepared = prepare_query(query, detector, scope)
        targets = []
        eligible = []
        masked_question = None
        attrs = regions = 0
        if prepared is None:
            status = "QUERY_NOT_READY"
        else:
            _, masked, manifest, names, region_keys = prepared
            attrs = sum(e["label"] != "person" for e in manifest)
            regions = len(region_keys)
            targets = person_shape(names, scope.evidence, scope.allowed, suffix)
            if names or manifest or region_keys:
                packet = prepare_packet(prepared, sorted(scope.allowed), scope.allowed,
                                        scope.corpus, scope.evidence, scope.views, scope.mapping)
                status = packet["status"]
                eligible = [d["doc_id"] for d in packet["documents"]]
                ui.need(not any(packet[k] for k in ("answer_authorized", "restore_authorized",
                           "external_transfer_approved", "identity_confirmed")), "GATE_AUTHORITY")
            else:
                status = "UNCONSTRAINED_SCOPE"
                eligible = sorted(scope.allowed)
            if status.startswith("CLARIFY") or status == "NO_LOCAL_CONDITION_EVIDENCE":
                # Export only re-scanned masked text for intent inspection.
                masked_question, _ = sanitize_again(masked, detector)
        states[status] += 1
        rows.append(dict(qid=qid, query_status=qstatus, gate_status=status,
                         attribute_count=attrs, region_count=regions,
                         targets=targets, eligible_ids=eligible,
                         masked_question=masked_question))
        if i == 1 or i % 10 == 0 or i == len(queries):
            ui.emit("V7_GATE_COMPLETION_PROGRESS", done=i, total=len(queries), states=dict(states))
    # No evaluation labels influence the gate.
    gold = {}
    for row in ui.read_jsonl(ui.EVAL / "holdout_retrieval_queries_gold.jsonl"):
        ui.need(row["qid"] not in gold, "DUP_GOLD")
        gold[row["qid"]] = set(row["relevant_doc_ids"])
    annotate(rows, gold, scope.allowed, set(source))
    missing = [r for r in rows if r["gate_missing_ready_gold_ids"]]
    report = dict(schema="v7_gate_completion_audit_v1", scope="A187_development_synthetic_admin",
                  queries=len(rows), ready_count=len(scope.allowed), states=dict(states),
                  gate_missing_ready_gold_queries=len(missing),
                  gate_missing_ready_gold_documents=sum(len(r["gate_missing_ready_gold_ids"]) for r in missing),
                  ranking_evaluated=False, independent_test=False, db_writes=False,
                  external_calls=0, identity_confirmed=False, restore_authorized=False, rows=rows)
    path = ui.AUDIT / "e2e_runtime" / ("gate_completion_" + str(time.time_ns()) + ".json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    ui.emit("V7_GATE_COMPLETION_COMPLETE", queries=len(rows), states=dict(states),
            missing_ready_gold_queries=len(missing), missing_ready_gold_documents=report["gate_missing_ready_gold_documents"],
            db_writes=False, external_calls=0, private_report=str(path))


if __name__ == "__main__":
    main()
