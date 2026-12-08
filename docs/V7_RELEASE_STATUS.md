# V7 release status — 2026-12-09

## Verified synthetic demo baseline
- 1db8944217b55547d1a357d0bc8d286965072d41; Holdout2 final 756 documents, READY 743 / REVIEW_REQUIRED 11 / BLOCKED 2.
- Selected structural checks 54/54; ACL checks 23/23; mean 4.396 s, median 4.394 s; 32 successful provider attempts; no missing planned cases or reported issues.
- All three tested restoration levels passed both the split 5-turn and compound 4-turn record scenarios.
- The report flags factual_accuracy_verified=false and selected_demo_replay=true. No claim of blind accuracy or production readiness.
- No raw report, actual Q&A values, original documents or restoration maps are included in this consolidation.

## Known limitations and release blockers
- Resident registration number: FULL/PARTIAL/NONE E2E still untested. Confirm OWN/TEAM/NONE, session and permission changes, access-scoped search, source/answer parity, and negative cross-record restoration.
- Broad topic and multi-document requests: earlier failures and incomplete summaries remain in historical diagnostics; demo replay does not cover general factual entailment, all numeric facts, or prompt injection variants. Preserve strict output and citation checks.
- Long-document H20185: ingested, but 54 relations deferred; cannot call relation extraction solved. Profile coverage and validate scoring/ownership, no silent pruning or weakened privacy.
- H1/H2: validate final V7 engine independently on 187 H1 and 756 H2 originals; then H1 initial + H2 incremental, dedup/source IDs, review status, graph/owner preservation, independent vs combined retrieval; compare to full combined initial load. Neither combined approach is currently verified.
- Team deployment: use the existing team DB and auth, migration chain, two nodes, worker/queue and UI. Do not enable synthetic admin or synthetic external-send privileges on production. Verify durable job lifecycle, actor revalidation, duplicate/retry/rollback, publication/refresh, long requests, resource limits, and no silent legacy fallback.
- Personal fresh-machine setup is not yet independently verified. Existing working assets and environment are required for the current release.
- Local UI reproduction on main is pending. Do not delete local assets or the final demo baseline before it succeeds.

## Historical reference
- [Validated baseline full tree](https://github.com/kohjunseo1/AegisRAG/tree/1db8944217b55547d1a357d0bc8d286965072d41)
- [Previous main setup and operations README](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/README.md)
- [Previous main V7 reproduction notes](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/docs/V7_REPRODUCTION.md)
- [Previous main evaluation notes](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/docs/V7_EVALUATION.md)
- [Previous team operations baseline](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/docs/TEAM_OPERATIONS_BASELINE.md)
- [Earlier personal prep guide and backlog](https://github.com/kohjunseo1/AegisRAG/tree/7497753ac981540c39f4a34ab43a66443fe843a8/docs)
- [Earlier deliverables](https://github.com/kohjunseo1/AegisRAG/tree/1db8944217b55547d1a357d0bc8d286965072d41/deliverables) and [standup notes](https://github.com/kohjunseo1/AegisRAG/tree/1db8944217b55547d1a357d0bc8d286965072d41/standup) are retained in Git history, not current release documentation. Some historical notes contain obsolete instructions; do not execute them against the final DB.
