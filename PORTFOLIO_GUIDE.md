# Personal portfolio / local reproduction guide

## Frozen release

Runtime source: 1db8944217b55547d1a357d0bc8d286965072d41. The main consolidation keeps the validated Python engine, DB schema, UI, detector manifest, and existing run_v7_portfolio_demo.sh byte-for-byte. The new wrapper is an entry-point convenience, not a new runtime policy.

Existing installation only: the worktree must be named privacy-rag-e2e because the original target guard enforces that basename. Keep the current .env and Conda environment aegisrag-retrieval. No new install or model download is required for an already validated machine.

## Commands

~~~bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh check
bash scripts/portfolio.sh serve
~~~

check verifies the frozen runtime diff, compiles the selected final modules, and runs the existing dialogue, balanced answer and UI self-tests. serve delegates to the unchanged isolated local demo script. The server is bound to 127.0.0.1:8080. Do not use a generic uvicorn invocation that omits the V7 profile.

To replay the selected cases, use a separate terminal:

~~~bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh replay
~~~

This runs v7_demo_final_check with the existing 5 evaluation flags, temporary isolated ACL fixture and 10-second interval. The report is private, under ~/aegis_private_audit/demo_final/. The fixture may write temporary assignments, test accounts and audit history; do not run on a real team DB.

## Required existing assets (do not delete)

| Asset | Current location or contract |
| --- | --- |
| Local .env | Worktree root; underlying base selector DB_HOST=127.0.0.1, DB_PORT=5545, POSTGRES_DB=aegisrag_v7_e2e, DATA_VERSION=v1, EMBED_DIM=1024; actual keys/passwords private |
| Final local DB | 127.0.0.1:5548 / aegisrag_v7_holdout2_final, sealed F2/registry and document state |
| Compose definition | docker-compose.v7-holdout2-final.yml; keep existing volume and compose project identity |
| H2 source | ~/aegis_private_audit/holdout2/improved_v1/holdout2_public.jsonl |
| H2 replay manifests / gold | ~/aegis_private_audit/holdout2/query_recovery_v8/; evaluation only |
| Detector | models/v7_model_release.json; cached pinned weights or ~/AegisRAG-unified-v1/step2_privacy_rag/local_eval/models/ax_v7_final_onepass/best_model |
| Dense / reranker | pinned local Hugging Face model caches; no runtime downloads |
| GB | ~/aegis_private_audit/e2e_runtime/models/gb_synth2_v1.bin |
| F2 checkpoint | ~/aegis_private_audit/epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123 |
| External feature source | ~/Downloads/a187_finish; review/append preflight imports pinned source modules |
| Relation cache / source metadata | ~/aegis_private_audit/epr17/epr18c3_cpu_scores and the external_datasets tree; preserve |
| Private snapshot, source and embedding artifacts | ~/aegis_private_audit/e2e_runtime/ and existing sealed source artifacts |

The base .env DB selection is intentionally not changed to 5548; the existing flags remap it to the final isolated database. Retain all local private assets until the personal and team replay, ingestion and full rebuild dependencies have been checked. Do not copy them into Git.

Existing requirements.txt and SETUP.md are historical mixed-environment material; a clean dependency lock and fresh-machine installation are not yet validated. Do not reinstall the working Conda environment during this consolidation.

## Read-only local inventory

~~~bash
bash scripts/portfolio.sh inventory
~~~

This checks tracked Python imports and prints Git worktree status and ignored cleanup candidates (dry run only). It does not delete files, dump values, connect to DB, load models, run inference or export secrets. Static dependency classification is conservative, not proof that a file is unused. Do not use git clean -fdx, Docker volume deletion, or reset --hard to clean the working installation.

## Next validation

Use the original final Q&A v3 document locally after team integration preparation is reviewed. Verify actual responses, citations and display modes on main; do not assume exact LLM wording is deterministic. Fresh installation, seven-category E2E, H1/H2 combined ingestion and deployment are not release-complete.

## Packaged relation source (supersedes earlier Downloads instructions)

- The 31 exact verified Python files are now in `vendor/relation_v7`. No source code needs to be installed in Downloads.
- A full Git clone must retain pins `6dd90395376f70bac187912be183c285661ed541` (seven tools; retained experiment/team-v7-integration branch) and `693bc3190ebbbb7f156a986848628afa80c8aba2` (ownership code). The current bridge reads the Git objects from this checkout first; the asset check fails before server startup if they are missing. Do not use shallow clones or delete the only ref to a pinned commit.
- Team4 code remains a private reproducible cache of two exact Git-pinned files from BBuSang/likelion-AI-4team at `5c0eb19126a39296a6d41d6ea951904f7e7f3f47`. Do not publish third-party source without authorization.
- Set `AEGIS_V7_RELATION_PAYLOAD` for the private, hash-checked training payload if needed. Model/checkpoint/DB setup is unchanged.
- Use `python -m starter.v7_relation_entry raw-ingestion ...` and `python -m starter.v7_relation_entry bridge ...` rather than the original byte-frozen module defaults. The original CLI implementations still exist for historical compatibility; their explicit source/data args are supplied by the wrapper.
- `bash scripts/portfolio.sh check` verifies exact engine bytes except the locked packaging-only patch. The signed bridge and raw ingestion source are unchanged. `python -m starter.v7_relation_assets verify-db` with the existing H2 final flags verifies GB and sealed F2 metadata without writes or inference.
- Removing external experiment directories is a separate step after actual runtime checks and preservation of non-Python assets. This is not a fresh-install or production release certification.
