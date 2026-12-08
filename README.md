# AegisRAG
Privacy-preserving retrieval-augmented generation for Korean financial documents.

AegisRAG integrates local PII detection, pseudonymized retrieval, entity and attribute association, evidence validation, and permission-dependent answer/document restoration.

## Current release: local synthetic demonstration

The engine and UI are frozen at [1db8944](https://github.com/kohjunseo1/AegisRAG/commit/1db8944217b55547d1a357d0bc8d286965072d41), the Holdout2 demonstration validated on 2026-12-08. This repository's main is the personal portfolio/reproduction line, not the team's production deployment.

| Validation | Result |
| --- | --- |
| Holdout2 document status | 743 READY / 11 REVIEW_REQUIRED / 2 BLOCKED (756 total) |
| Selected dialogue structural checks | 54/54 |
| ACL checks | 23/23 |
| Mean / median response latency | 4.396 / 4.394 s |
| Provider attempts | 32/32 successful |

These are selected synthetic demo replay checks, not a blind accuracy benchmark or a claim that all responses are factually correct. Six PII categories were exercised at FULL/PARTIAL/NONE document-display levels; resident registration number E2E is still pending. Production ACL, combined H1/H2, general-topic quality and long-document relation extraction remain separate validation tasks.

## Quick start (existing validated local installation)

Use the existing Conda environment and worktree with its protected .env, private artifacts and initialized local database. Do not initialize or reset a database to replay the demo.

~~~bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh check
bash scripts/portfolio.sh serve
~~~

Open http://127.0.0.1:8080/chat or http://127.0.0.1:8080/admin. Only synthetic data may be used with the local administrator preview.

Optional regression in a separate terminal (temporary isolated ACL fixture; audit rows retained):

~~~bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh replay
~~~

See [portfolio guide](PORTFOLIO_GUIDE.md) for required private artifacts, supported commands and safety boundaries. See [release status](docs/V7_RELEASE_STATUS.md) for the open validation backlog. Fresh installation and combined-corpus initialization have not been verified in this release.

## Architecture

1. Local document ingestion: V7 ModernBERT detection, protection policy, HMAC pseudonymization, manual review gate.
2. Entity and relation layer: F2 and GB scoring, local occurrence binding, conservative entity registry, incremental guarded publication.
3. Authorized hybrid retrieval: scope before search; token, region and name conditions; BGE-M3, lexical ranking and local cross-encoder.
4. Evidence Gate: document and identity hypotheses, selected masked evidence, no inferred cross-document ownership.
5. HCX-007: structured, masked evidence-based response; validation and output scanning; bounded conversational context.
6. Audited display: source-bound alias restoration independently checks current FULL/PARTIAL/NONE permissions.

| Location | Role |
| --- | --- |
| starter/ | Shared engine, local adapters, historical regression and research modules |
| server.py, web/ | FastAPI chat, authentication, document review and existing UI |
| migrations/, init/, docker-compose*.yml | DB schema and isolated local environments |
| models/v7_model_release.json | Pinned detector manifest (not model weights) |
| scripts/ | Canonical personal launch/check/replay and read-only inventory |
| eval/, tests/, tools/ | Evaluation, regression and historical tooling |
| deliverables/ | Aggregate Holdout2 evaluation summaries |
| docs/ | Current validation status and retained supporting documentation |

Historical modules named lab, preview, smoke or final_v3 can be active engine dependencies. Do not remove or rename them merely based on filenames. Older Windows/server-admin paths remain for compatibility; they are not the recommended local V7 start path.

## Data and security

Do not commit .env, credentials, private checkpoints, model caches, raw documents, gold data, restoration maps or private replay reports. Local synthetic full restoration and synthetic external-send flags must never become production defaults. The user-provided report and actual Q&A document are not published here.

Earlier team-operation notes and generated reports remain available in the repository history, not as current run instructions. See [historical index](docs/V7_RELEASE_STATUS.md#historical-reference).
