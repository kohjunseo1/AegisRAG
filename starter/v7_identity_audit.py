"""Read-only V7 identity inventory. No model, Gold, external API or writes."""
import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

ANCHORS = {"resident_registration_number", "phone_number", "email", "account_number", "card_number"}


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def summarize(rows):
    # rows: doc, mention token, candidate group, name token, PID, status,
    # decided_by, role, evidence. Never emit individual values.
    people = {}
    names = defaultdict(set)
    groups = defaultdict(set)
    occurrences = {}
    counts = Counter()
    profile = Counter()
    states = Counter()
    for doc, mt, group, name, pid, status, by, role, ev in rows:
        require(isinstance(ev, dict), "BAD_EVIDENCE")
        states[str(status)] += 1
        if mt is None:
            counts["non_mention_rows"] += 1
            continue
        require(mt not in people and name and group, "MENTION_INTEGRITY")
        people[mt] = (doc, group, name, pid)
        names[name].add(group)
        groups[group].add(doc)
        counts["mentions"] += 1
        counts["pid_linked_mentions"] += int(pid is not None)
        counts["manual_mentions"] += int(by == "manual")
        counts["role_populated"] += int(bool(role))
        obs = ev.get("profile_observation") or {}
        for field in ("rank", "org", "role"):
            profile[field] += int(bool(obs.get(field)))
        for e in ev.get("ownership", []):
            k = (e["doc_id"], e["label"], e["start"], e["end"])
            owners = tuple(sorted(e["owner_mention_candidates"]))
            require(k[0] == doc and mt in owners and owners and len(owners) == len(set(owners)), "OWNER_OCCURRENCE")
            val = (e["value_token"], owners, e["status"], e["restore_authorized"])
            require(occurrences.setdefault(k, val) == val, "OWNER_DISAGREEMENT")
    anchor_names = defaultdict(set)
    anchor_groups = defaultdict(set)
    for (doc, label, start, end), (value, owners, status, restore) in occurrences.items():
        require(all(m in people and people[m][0] == doc for m in owners), "OWNER_SCOPE")
        gs = {people[m][1] for m in owners}
        counts["ownership_occurrences"] += 1
        counts["single_mention_ownership" if len(owners) == 1 else "multiple_mention_ownership"] += 1
        counts["split_group_ownership"] += int(len(gs) > 1)
        counts["ownership_restore_authorized"] += int(restore is True)
        counts["ownership_provisional"] += int(status == "PROVISIONAL")
        if label in ANCHORS and len(owners) == 1:
            m = owners[0]
            anchor_names[label, value].add(people[m][2])
            anchor_groups[label, value].add(people[m][1])
    return dict(counts=dict(counts), mention_status=dict(states),
                profile_observed=dict(profile), distinct_name_tokens=len(names),
                candidate_groups=len(groups),
                names_with_multiple_candidate_groups=sum(len(g) > 1 for g in names.values()),
                cross_document_candidate_groups=sum(len(ds) > 1 for ds in groups.values()),
                single_owner_anchors_shared_across_names=sum(len(ns) > 1 for ns in anchor_names.values()),
                single_owner_anchors_shared_across_groups=sum(len(gs) > 1 for gs in anchor_groups.values()),
                scope="provisional_inventory_not_identity_accuracy")


def self_test():
    e = dict(doc_id="a", label="phone_number", start=4, end=8,
             value_token="v", owner_mention_candidates=["m1", "m2"],
             status="PROVISIONAL", restore_authorized=False)
    rows = [("a","m1","g1","n",None,"held","auto",None,{"ownership":[e]}),
            ("a","m2","g2","n",None,"held","auto",None,{"ownership":[e]}),
            ("b","m3","g1","n",None,"held","auto","staff",{})]
    s = summarize(rows)
    assert s["counts"]["ownership_occurrences"] == 1
    assert s["counts"]["split_group_ownership"] == 1
    assert s["names_with_multiple_candidate_groups"] == 1
    assert s["cross_document_candidate_groups"] == 1
    assert s["counts"]["pid_linked_mentions"] == 0
    print("V7_IDENTITY_AUDIT_SELF_TEST_PASS", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test", action="store_true")
    a = p.parse_args()
    self_test()
    if a.self_test:
        return
    os.umask(0o077)
    import psycopg
    from dotenv import dotenv_values
    from . import config
    env = dotenv_values(Path.cwd() / ".env")
    require(Path.cwd().name == "privacy-rag-e2e"
            and config.DB_HOST == env.get("DB_HOST") == "127.0.0.1"
            and config.DB_PORT == 5545 and env.get("DB_PORT") == "5545"
            and config.DB_NAME == env.get("POSTGRES_DB") == "aegisrag_v7_e2e"
            and config.DATA_VERSION == "v1", "DB_TARGET_GUARD")
    with psycopg.connect(host="127.0.0.1", port=5545, dbname="aegisrag_v7_e2e",
                         user="migration_user", password=env["MIGRATION_PASSWORD"],
                         connect_timeout=5) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        require(cur.fetchall() == [("0008",)], "SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        require(cur.fetchall() == [("BUILDING",)], "VERSION_GUARD")
        cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status")
        privacy = dict(cur.fetchall())
        cur.execute("SELECT count(*) FROM vault.person")
        person_count = cur.fetchone()[0]
        cur.execute("""SELECT m.doc_id,m.mention_token,m.candidate_group_id,m.name_token,
                              m.pid,m.status,m.decided_by,m.role,m.evidence
                       FROM vault.person_mention m
                       JOIN rag.document_info d ON d.document_id=m.doc_id
                       WHERE d.privacy_status='READY'""")
        s = summarize(cur.fetchall())
    print("V7_IDENTITY_INVENTORY", json.dumps(dict(s, privacy_states=privacy,
          person_count=person_count, db_writes=False, external_calls=False),
          ensure_ascii=False, sort_keys=True), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        msg = str(e) if type(e) is RuntimeError and str(e).isupper() else getattr(e, "sqlstate", None)
        print("V7_IDENTITY_AUDIT_FAILED", type(e).__name__, msg, flush=True)
        raise SystemExit(1) from None
