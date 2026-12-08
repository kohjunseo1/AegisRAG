# V7 final validation backlog — 2026-12-08
Source: local synthetic report(20261208-061946).json, engine commit 8390fff484774ba4482a0d775e2cc23c29b62d54. Report itself and raw values are not committed.
68 requests, 46/69 automated checks, mean 4.479s, median 3.541s. Selected and expanded synthetic cases, not a blind benchmark or factual accuracy metric.
## Before release
- Verify actual UI review correction → one approval → READY +1 / REVIEW -1 → retrieval, with old F2 and embedding inference zero and old graph preserved. Verify only approved document is indexed; backup DB and private artifacts before writes.
- Verify permission-dependent document and answer restoration separately, including restricted staff, exact source/alias binding, and no unrelated person restoration. RESTORED report status is not proof of answer restoration. S10 table-row projection must also apply to display/restoration when the request is person-scoped.
- Team integration: use existing DB/auth/two-node server contracts, validate migrations, production ACL, ACTIVE version, assets, and shared runtime state. Preserve V7 engine; never silently fall back to V6. No production-ready claim until staging execution succeeds.
## Deferred algorithm / UX improvements
- S05 numeric scope: normalize units (won / ten-thousand won etc.) and dates using typed facts; rejected draft not recorded, root cause needs confirmation. Do not weaken numeric safety.
- S07 postal code + content request: inspect query detector/gate, separate search conditions from requested facts. Preserve privacy gate.
- S09 source count / M03 malformed alias: strengthen structured output and claim-level citations, no benchmark-specific exception.
- S03 missing table facts, S08 unsupported-by-cited-evidence cause, E03 approval request incorrectly described as approval: improve claim grounding, event status and abstention.
- E06/E09/E17 extra documents; E20 missed expected record: distinguish person record from relevant task and improve evidence selection. E13–E15 unowned account anchors and other ambiguous cases: distinguish authorized record lookup from identity ownership, never assume a person.
- M01 omitted actual processing result; M02/M03 incomplete facts and excess privacy placeholders: improve concise task-focused synthesis; retain exact aliases only for necessary authorized facts.
- M05/M07/M08: cumulative clarification not validated. M07 broad first condition prematurely resolved a record and subsequent detail failed; M08 second condition routed to private-detail restriction. General state/condition handling, not case-specific rules.
- F2 70 unavailable attributes in baseline: track conservative fallback and long-window coverage. Exact registry parity is not accuracy.
## First-load handoff
- Holdout2 F2 forward 1839.9924 + 36.4698 seconds (~31m16s), excluding detector/embedding/DB. CPU hardware changes runtime. Install F2 scores atomically with initial graph/vectors; cache resume, no full inference on startup or review.
- Holdout1+2 combined initial import preferred as one service operation, but not assumed equivalent to sequential append. Verify source ID uniqueness, dedup, provenance, document privacy statuses, graph/ownership parity or adjudicate differences, no cross-split leakage in evaluation, and retrieval metrics on combined corpus. Holdout2 current parity reproduces two separate batches (658 + 83 READY), not full combined Holdout1+2. No combined rebuild has been executed. Preserve current demo DB.
- Reuse the validated release model and policy; preserve staff/team/owner metadata and create new AI index data version. Explicitly document server-team reingestion instructions and CPU cost.
