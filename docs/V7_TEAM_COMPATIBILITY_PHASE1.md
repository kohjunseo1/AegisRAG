# Team V7 compatibility phase 1 — staging only

Personal validated package: 737b4b882de2f4e27ab2cfcb76f67c83f3fab845; team source base: f5216fa87167ec8a0a8ed96d66dea026712a2948 (feature/integration, 2026-12-07); DB branch 15bbf5f57672afcc29cf49b4fb3f1078a6ac7de5 is an ancestor of integration. Team preparation before this patch: 4c99125913ab2bd2109ff6a03626a9e0eb790d09.

## Scope
- Copy the exact personal answer, conversation and dated-record selector modules, plus repository-owned relation sources and packaging entry points. Preserve team final UI path configuration and team ACL ALL. Do not copy personal local demo policy defaults, fixture accounts, or local migration 0008.
- Keep the team raw-ingestion F2 seed and initial transaction installation (install_payload/state_from_cursor), review queue, worker preload, revalidation and document-add engine. Adapt relation source defaults to vendor/relation_v7. The old byte-bound raw/bridge CLI defaults remain historical; use the canonical relation_entry CLI or pass explicit source/data.
- Preserve server.py, server_admin, business_admin, existing web UI, migrations 0008 -> 0009 -> 0010, and team version/auth gates unchanged in this phase.
- The exact signed bridge is retained; team raw ingestion includes initial F2 seed capture and is intentionally not byte-identical to personal raw ingestion. A team's fresh F2 baseline must bind its own source hash; do not import the personal sealed DB as a team DB.

## Branch compatibility
- feature/detect-review (2467146) has 3 commits outside integration, including competing 0008/0009 review migrations, business_admin, ingest and review UI. Do not merge those revisions blindly. Reconcile equivalent behavior against V7 review.
- feature/staff-chat (82c7710) has 3 commits outside integration, including /staff and staff login UI. Preserve the integration login flow; separately review any required staff-only route or UI.
- feature/detect-merge, feature/v3, main and feature/db are already ancestors of integration. Do not replace the latest integration tree with these older branches.

## Verification, not production release
1. Run python tools/v7_team_preflight.py and path tests; run dialogue/answer/final UI self-tests and ACL runtime self-test. Do not run the personal frozen-file wrapper or personal ACL fixture against team data.
2. Run python -m starter.v7_relation_assets verify and python -m starter.v7_gb_store --verify only with an isolated correctly configured staging profile and private assets. The personal verify-db command was designed for personal 5548; it is not a team migration or production verification command.
3. Provision exact pinned Git objects (6dd90395376f70bac187912be183c285661ed541 and 693bc3190ebbbb7f156a986848628afa80c8aba2) and the two authorized Team4 cache files. A normal full clone of the personal repository with retained refs supplies the first two pins. Team deployment must explicitly provision them or package them without weakening the signed source contract. No training payload, model binary, HMAC key, raw document or restore map is committed.
4. Remaining hard blockers: production ACTIVE version/schema and least-privilege integration, production (non-synthetic) authorization/restoration/provider gates, initial/append transaction on team schema, durable new document queue input, concurrent node refresh, sticky/shared history, key-bound GB artifact provisioning, and actual H1/H2 staging replay. Do not deploy this branch to a live DB or set synthetic flags on a public endpoint.
5. Team-side profile must be verified before any changes to operational DB, two nodes, migrations, or authentication. No claim of E2E success from this commit.

## Offline environment isolation

Use `python -u tools/v7_team_offline_check.py` in the dedicated staging worktree without .env. The runner supplies a minimal environment, strips inherited personal demo flags and credentials, and gives config an inert loopback destination. It never invokes live DB verification or server startup. It reports every independent check even if one fails. The asset verification still needs the private pinned assets and retained Git objects.

The source guard remains unchanged. An inherited AEGIS_V7_REBUILD_E2E=1 in a staging checkout without the matching base .env correctly triggers REBUILD_E2E_SOURCE_GUARD; do not remove the guard or copy a personal .env to bypass it. This runner is for offline validation only, not a production profile.
