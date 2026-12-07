# Holdout2 — first completed execution baseline

- Frozen policy parent: `d64ffb03a0ebdef92b8045c9efd88b8c0d4dc654`
- Completed evaluation commit: `6323a7e80e1711d0b4f0f0f36cd2f00893f61063`
- First unmodified attempt failed at F2 on input exceeding 512 tokens; first completed result follows the documented long-window execution fix. No model retraining or threshold change.
- Independent database: 756 documents / 155 retrieval queries; 658 READY, 77 REVIEW_REQUIRED, 21 BLOCKED (2 blank).
- Detection: exact label/span micro TP 5353, FP 154, FN 37; precision 0.9720355911, recall 0.9931354360, F1 0.9824722401. Local scorer; official run_compare not yet confirmed.
- Ranked retrieval: Hit@1 116/155 (0.7483871), Hit@5 126/155 (0.8129032), Hit@10 128/155 (0.8258065), macro Recall@5 0.5983646, Recall@10 0.6637834, MRR 0.7708693.
- Serving selection: Hit@1 0.7483871, Hit@5 0.8129032, Hit@10 0.8193548, macro Recall@5 0.6084229, Recall@10 0.6660339, MRR 0.7735484.
- Mean offline search latency 1.4765774 seconds/query, 0 query execution errors; 7 DEFERRED.
- Identity registry: 2733 mentions, 1915 attributes, 778 candidate groups; 1536 attributes with ownership evidence, 1086 unique-owner attributes. These are counts, not accuracy.
- BLOCKED: invalid_phone_value 15, invalid_email_value 3, invalid_account_value 1, invalid_text 2. REVIEW_REQUIRED: detector_review 77.
- HCX answer generation, live ACL, character-level masking recall, and identity accuracy were not evaluated in this baseline.
- Aggregate results only. Private raw documents, labels, predictions, candidate and run files remain local. Subsequent Holdout2-informed changes must be reported separately.
