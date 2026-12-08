# Holdout2 V8 retrieval freeze candidate

Measured code 6dde4a4755a88b3e5a0f27029d6030e92368a7e2; DB 5548, 741 READY, 13 REVIEW, 2 empty BLOCKED. Holdout2-informed development result, not the first blind attempt.

- Full 155-query selected evidence: Hit@1 136/155 (87.74%), Hit@5 142/155 (91.61%), Hit@10 145/155 (93.55%), MRR 0.89908113.
- READY-conditioned (150 queries): evidence Hit@1 136/150, Hit@5 142/150, Hit@10 145/150; precision 709/875; micro recall 709/1092; macro recall 0.89403114.
- Cap-20 oracle 781 pairs: utilization 709/781 = 90.78%. Actual-count oracle 736 pairs: utilization 709/736 = 96.33%. These are budget-normalized auxiliary metrics, not conventional Recall.
- Semantic no-PII: 741 READY gold pairs, 727 candidate matches, 388/406 correct selected; cap-20 oracle 430. Of 353 missed, 311 structurally unavoidable at cap 20, 24 additional budget opportunity, 18 fixed-count oracle gap.
- Mean offline query latency 1.9277s, 0 execution errors. HCX/live ACL not yet evaluated.
- Keep cap 20 for demo. Later: token-budget evidence packing, passage compression and hierarchical summaries, homonym/role ownership audit (V8 Confuse@1 37.5%), query normalization, residual name masking (12 uncovered characters in 5 READY documents), incremental recovery cross-batch identity merge, Holdout2 approval/write path.
- Synthetic demo only; no production readiness claim. Review approvals on Holdout2 remain read-only. Do not expose raw documents or restoration maps in shared deliverables.
