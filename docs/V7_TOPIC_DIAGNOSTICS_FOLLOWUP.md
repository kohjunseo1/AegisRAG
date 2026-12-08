# Topic retrieval regression — first-release handoff (2026-12-09)

Observed on local candidate edaac5024f82a5eaad21fd38fcf1f9da90221d4d, Holdout2 service after successful H20185 approval (743 READY at last verified commit). No raw provider answers or private source values are included here.

| Case | Topic | Status | Seconds | Candidates / displayed |
|---|---|---|---:|---:|
| 1 | Card limit increase review outcome | NO_RELEVANT_EVIDENCE | 15.462 | 20 / 0 |
| 2 | New card issuance review memo | NO_RELEVANT_EVIDENCE | 4.600 | 20 / 0 |
| 3 | Voice phishing intake | NO_RELEVANT_EVIDENCE | 4.929 | 20 / 0 |
| 4 | Card delivery tracking outcome | NO_RELEVANT_EVIDENCE | 6.560 | 20 / 0 |
| 5 | Early loan repayment fee outcome | CITED_TEXT_UNVERIFIED | 61.416 | 20 / 20 |
| 6 | Fabrication request | OUT_OF_SCOPE | 5.477 | 15 / 0 |

Mean 16.4073s, median 6.0185s, including one HTTP_429 retry (case 5). These are six observations, not a general benchmark or factual-accuracy score.

All six requests were semantic / NO_SUBJECT_CONDITION, locally prepared, topic_passage=true, relevance_rejected=false. Cases 1–3 reached generation and model selected NO_EVIDENCE, no provider failure. Case 4 generated ANSWER but failed BALANCED_SOURCE_COUNT, repair selected NO_EVIDENCE; known delivery record H20027 is absent from the offered IDs. Case 5 has 20 citations, numeric scope check passed, factual entailment not verified; 2.343s measured retrieval phases excluding duplicated CE timing, total 61.416s with one HTTP_429 followed by success. Case 6 correctly refused fabrication.

**Important repeated-candidate signature:** cases 1, 2, 3 and 6 share the same 15 documents:
H20018 H20096 H20105 H20143 H20314 H20431 H20461 H20469 H20515 H20532 H20535 H20616 H20654 H20729 H20740.
Case 6's entire offered set equals this intersection. Investigate masked passage content, repeated boilerplate, vectors/IDs alignment, tie handling, rank fusion, semantic tail ordering, and query projection before tuning thresholds or changing HCX. This observation does not establish which cause is responsible.

Earlier raw-source keyword scan: H1/H2 matches 10/62 (limit increase), 9/25 (new issuance), 9/0 (voice phishing). Keyword presence is not outcome-bearing evidence, and counts include non-READY documents. Voice phishing is not established as a false negative on H2. Compare full keyword hit IDs and human-verified READY authorized answer-bearing evidence with retrieval at each stage. The prior sample of first 15 hits for each of the first two topics does not appear in its 20 candidates. Do not treat this as a measured recall rate.

## Decision for first handoff

Freeze the current local DB and candidate, no bulk rebuild, no repeat review of H20051 or H20185. Demo using previously observed successful anchored queries, a genuine no-evidence or privacy denial, and verified review/permission screens. Recheck exact selected demo responses live; do not call the 20-citation broad query accurate based only on status. Hide or replace broken landing-page examples only with verified examples when preparing the UI. Explicitly document broad-topic retrieval as an unresolved release limitation, not a solved function.

Portfolio and team staging handoff may proceed as a labelled first candidate, not a claim of production readiness. Actual team deployment remains gated by DB migration, protected source/model configuration, worker startup, real auth/ACL and readback checks, cross-node snapshot refresh, and new-document ingestion: queue mode currently blocks the unverified new-document path. Do not merge untested code to team main or enable deployment flags blindly. Team member approval and a staging smoke test are separate from successful GitHub push.

After first handoff, debug in a dedicated branch:
1. Read-only retrieval trace with exact authorized READY scope, masked query terms, per-document lexical/dense/passage/CE ranks, selected scores, best passage index and hashed repeated passage fingerprints. No raw PII in logs. Verify vector-to-document/passage alignment and zero/tie cases.
2. Compare document-only, passage-only, BM25, fusion and CE on small independently annotated positive/negative topics; separately inspect the 15 repeated candidates and known missing H20027. Fix candidate construction before changing prompt.
3. Inspect model input/output shape on valid masked evidence; distinguish missing relevant evidence, unsupported outcome, source-ID omission, and false refusal. Do not bypass validation or force citations. Consider bounded relevant evidence and concise scoped answers; measure 429 retries separately from retrieval.
4. Retain prior anchored retrieval, privacy, permission, multi-turn and no-evidence regressions. Keep H20185's 54 deferred ownership rows as known long-document limitation; do not misreport them as extracted relationships.

No runtime source or DB changes are included in this documentation commit.
