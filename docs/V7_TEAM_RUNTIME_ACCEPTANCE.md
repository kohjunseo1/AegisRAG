# Team runtime acceptance (not deployment approval)

Baseline: ff851d1 offline 10/10; personal 737b4b8. No model or DB change in this patch.

## Confirmed code findings and first fix

- Generated Nginx configuration uses proxy_read_timeout 120s and upstream failover. This is not a measured production timeout, nor a process execution limit. Do not increase it to mask unbounded synchronous inference.
- Cloud drain previously treated missing /__node/active as zero. Now only a confirmed nonnegative integer zero permits stop; missing/malformed data retries until the existing deadline, then keeps node excluded and defers termination. Regression tests cover timeout, malformed status, recovery, normal drain/restart.
- Review jobs already implement 202 enqueue, persistent QUEUED/RUNNING/SUCCEEDED/FAILED, single advisory-lock worker, bounded restart recovery, approval provenance and actor revalidation. This is staging code, not proven live. Queue enabled disables the synchronous new-document endpoint intentionally: durable protected new-document payload, idempotency and ownership publication are still required.
- UI/HTTP new-document cap is 20,000 characters; job choices cap 2,000 and span end 20,000. F2 context is 512 tokenizer tokens, not characters. Long pairs that do not fit one window defer the entire attribute row rather than score missing competitors as negative. Existing incremental long-window path is Holdout2-gated. Initial ingestion and general team append require parity-safe coverage validation. Do not silently truncate, fabricate links or weaken privacy checks.
- Personal historical H20185 with 54 deferred rows remains an acceptance case, not a solved relation-extraction problem.
- Current production startup guard, BUILDING/v1 and local target guards remain. Real deployment needs ACTIVE/version-aware SQL, least privilege, actual authorization and shared state, not removal of guards.

## Acceptance matrix (pending unless separately logged)

| Area | Required integration tests |
|---|---|
| HTTP and queue | Request exceeding 120s; HTTP disconnect; duplicate/retry; lost acknowledgement; refresh/relogin; worker crash before and after commit; job polling; concurrent approvals; restart and permission revocation |
| Drain | Busy and unknown nodes must not stop; routing excluded until safe; worker lifecycle independently supervised; no automatic destructive force-stop |
| Inputs | 600-character chunk boundary; 511/512/513 tokenizer tokens; 19,999/20,000/20,001 code points; 2,000/2,001 review choices; Korean and astral Unicode offsets; long existing records; controlled resource caps with explicit UI errors |
| F2 / identity | Short-score parity; long within-window and beyond-window candidates; partial/all deferred attributes; no invented owner; old relation/embedding reuse; H20185; both initial and incremental ingestion |
| DB / security | Team base migration and additive V7 changes; isolated fresh and existing database; correct active version; role/ACL change; no raw text external send; audited restoration; rollback and duplicate protection |
| Nodes | Node A/B same version and corpus revision; request and conversation continuity; refresh after append; stale-node denial; safe restart under load |
| UI | Team existing admin/staff functions plus V7 review, search, partial restoration, metadata, document add; truthful pending/failed/committed state; no leaked raw response |
| Evaluation | H1 then H2 append vs fresh combined; 54 selected demo requests and 23 ACL checks; seven PII types; independent accuracy and latency |

Offline runner now includes review span, F2 window and signed append tests plus cloud drain mocks. They do not run inference, a real worker, Nginx, database migration or a provider. No deployment authorization.

## Isolated real DB phase

After d41f6ad offline 14/14, run `python -u tools/v7_team_stage.py initial` in the existing dedicated Mac staging checkout. Explicit stage profile uses only 127.0.0.1:5549/aegisrag_v7_team_stage, v1 BUILDING, and the team's unchanged migration head 0010. Uses a distinct Docker project/volume and generated passwords; existing GB-bound HMAC is read locally, never printed/copied into Git. No provider calls, no production migration, no personal DB writes or cleanup. The 12 short H1 records are a deterministic smoke subset (no labels or predictions used), not H1 accuracy evaluation. The command checks exact assets, actual GB load, schema, new initial F2 seal + embedding transaction and DB readback. It refuses unexpected partial state and never resets data. Use prepare for migration-only. Keep this test database separate from the final personal H2 demo. The staging profile is not an ACTIVE production profile. Auth bootstrap, worker, HTTP, initial long F2, new-document queue and two-node live checks follow independently.

## Real staging phase 2 (after initial 12-document commit)

Run `python -u tools/v7_team_stage_next.py auth` and then `python -u tools/v7_team_stage_next.py append` in the same 5549 worktree. No reset, no production connection. Fixture credentials and signing key live only in the protected team_stage_v1 directory. The real team auth_user setup uses the stage .env and cannot reuse the personal state directory. The test uses actual endpoint handlers, real signed cookies/CSRF and PostgreSQL roles, not a live HTTP proxy. Assign three baseline documents to explicit test owners, validate OWN/TEAM/ALL/NONE, and finish with NONE. Append tests new short/long/blocked inputs through the actual incremental engine, preserve existing embeddings, held rows and signed F2 records, and isolate supplemental originals in team_stage_v1. Stage append selects the already tested conservative long-window policy without touching the byte-bound initial raw inference source. Actual long-document outcome and manual-review work remain separately verified. Do not re-run the initial 12-only readback once append changes the corpus. No claim of production readiness, Worker or live proxy verification.

## Append recovery after first real staging run

The eaadb80 run verified real auth/ACL but exposed a missing transition:
first-gate READY + independent review items raised AUTO_UNRESOLVED_REVIEW and
dropped the short source instead of staging it. Now stage that source as
supplemental_detector_review; the existing review backend reproduces its
items using detector_protection. No automatic clearance or privacy bypass.
The original long residual REVIEW_REQUIRED and reserved-token BLOCKED are
already committed; keep them and retry by exact ID/hash, without resetting
5549. The extended fixed suite adds independent ordinary/relationship/long
fictional records, and separately reports actual F2 and multi-chunk coverage
instead of equating a generic READY record with a relationship test. A
repeat submission must be read-only and skip all IDs. No manual approval,
worker, HTTP, or live deployment acceptance is claimed.

## Retrieval regression backlog: Korean address whitespace (2026-12-09)

- ID: V7-QNORM-001; priority: high; status: OPEN, user-observed during personal H2 demo, not independently reproduced.
- A03-style address lookup: a space between a numeric floor and the Korean floor suffix (e.g. `4 층` vs `4층`) was associated with zero displayed documents versus a successful card-delivery answer. The successful query also had a terminal period, so isolate punctuation and whitespace in a 2x2 replay with fresh conversation IDs, identical ACL and corpus. Use the existing protected A03 fixture locally; do not copy raw addresses or answer contents into Git.
- Diagnose detected spans, canonical address/value token equality, query region/name/context features, retrieval candidate ranks and evidence gate decisions in order. Record only sanitized diagnostics, no raw PII or provider credentials. Do not assume the exact failing layer before replay.
- Fix general address normalization only if confirmed: numeric-unit spacing, repeated/Unicode spaces, and equivalent punctuation where semantically safe. Preserve raw offsets and original display/restore values. Do not globally remove spaces, alter address numbers, conflate floors/units, weaken ACL/evidence gates, or hardcode the A03 query.
- Acceptance: equivalent forms retrieve the same authorized evidence and support equivalent factual answers; distinct floor/unit/address values and unauthorized documents must not match through the normalization. Include PARTIAL/NONE restoration checks, existing A03 baseline, and nearby address negatives. Assess stored token compatibility before any reindex or key migration.
- Keep personal recording version and DB unchanged until the user finishes capturing. Documentation-only backlog entry, not an implemented fix.

## Query intent regression: standalone numeral triggers document listing (2026-12-09)

- ID: V7-QINTENT-002; priority: high; status: OPEN; user-observed during personal demo, not independently reproduced.
- Input: `1`. Observed response: "조회 조건에 해당하는 문서 19건을 찾았습니다. - 포인트 이관 신청서 (19건)". The query alone does not specify a document category or actionable search intent. Prior conversation state is unknown; isolate fresh chat and follow-up cases before diagnosing.
- Trace dialogue routing, query recovery, document-type/category matching, aggregation/listing branches, and evidence gating. Determine whether a numeric substring matched a category or document identifier, a stale prior intent was reused, or another fallback caused the response. No root cause established yet.
- Introduce context-sensitive intent sufficiency checks before retrieval/list/count routes. An isolated numeral, punctuation, fragment, greeting, or arbitrary token with no grounded actionable intent should not trigger broad corpus search or counts. Ask for a specific task or clarification in natural Korean. Preserve explicit numbered-option selection, valid contextual follow-ups, and exact authorized identifiers; do not implement a blanket short-query or numeric-query ban.
- Regression tests: fresh chats with 1, 0, 123, punctuation-only, whitespace-only, greetings, random fragments; valid option selection after an explicit clarification; explicit document identifiers, quantities, dates, and address numerals; unrelated prior topic followed by a numeral; fresh and resumed sessions; FULL/PARTIAL/NONE/NO_SEARCH. For ambiguous inputs verify no document enumeration, no provider call if clarification can be resolved locally, no inappropriate counts or unrelated evidence. Preserve ACL and existing v3 demo behavior. Test category/list routing and retrieval independently.
- Documentation only; do not modify the recording baseline or DB until capture is complete.

## Concurrent review ingestion and chat availability (2026-12-09)

- ID: V7-CONCUR-003; priority: high; OPEN. User reports chat unavailable while review approval/indexing is in progress on personal demo. Whether navigation, HTTP waiting, error response, CPU starvation, lock contention, or runtime revision drift is responsible has not been established.
- Personal native review runs synchronously in an HTTP request and shares resident detector/dense model objects with retrieval. Chat has history/final runtime locks; writer has its own lock and a transaction; refresh verifies the committed READY set. These facts alone do not prove a common blocking lock. Do not remove authorization, audit, transaction, or revision checks.
- Reproduce with separate authenticated browser sessions and a short/long approval: collect sanitized per-phase timing, HTTP status, CPU/memory/thread utilization, PostgreSQL wait events/lock timings, runtime refresh times, and chat latency before/during/after. Distinguish admin UI overlay from actual chat unavailability. Test requests arriving both before and across commit.
- Target: independently supervised bounded review worker, persistent job state, bounded concurrency and CPU thread budget, separate inference resources where memory allows, short atomic publication transaction and verified version refresh. Serve only a validated committed corpus, recheck current ACL before release; if a revision transition makes a request unsafe, return a bounded retriable status rather than stale or partial evidence. Preserve two-node coherence. Never route raw text externally or bypass existing safeguards.
- Acceptance: ordinary authorized chat remains responsive during long review (including >120s), pending documents remain unsearchable, committed documents become visible only after validation, no partial registry/embedding/score state, no unauthorized restoration, no duplicate job/commit, and report concurrent p50/p95/error rate vs idle. Exercise both successful and failed jobs and worker/node restart. CPU-only mode may be slower but must not deliberately serialize all service traffic behind a long review.
- Documentation only; leave personal recording baseline unchanged.

## First candidate: manual review / HTTP gate (2026-12-09)

Real 5549 append accepted: 16 READY, 2 REVIEW_REQUIRED, 1 BLOCKED; 3 new F2 rows, 5 new chunks, all 7 duplicate retries skipped without writes. Existing storage/F2 unchanged. No initial re-run. The personal demo is complete; port 5548 remains separate.
The explicit manual staging profile enables queue-backed review only on 5549, with provider and restoration disabled. Run `python -u tools/v7_team_stage_review.py serve` (loopback 8081), `python -u tools/v7_team_stage_review.py worker` in a separate terminal, and `python tools/v7_team_stage_review.py credentials` in a private terminal to see the existing staging admin credential. Human decisions only: inspect pending records through the real existing UI; never auto-label or force approval. Run `python tools/v7_team_stage_review.py status` for read-only job/provenance and nonready-index validation. Server and worker share the protected source path but not resident neural models; each uses two CPU threads. This is an explicit isolated synthetic profile, not production authorization. New document jobs and real provider serving remain gated. The two personal demo UI patches are ported without overwriting team-specific pages. No browser/worker acceptance is claimed before the actual run. Do not re-run the original append fixture after a manual approval changes its expected REVIEW_REQUIRED status.

## Actual manual review worker result (2026-12-09)

User-provided 5549 readback on 846690b: TEAM_STAGE_REVIEW_COMMIT_PASS.
19 documents: READY 18, BLOCKED 1, REVIEW_REQUIRED 0; STAGE_APPEND_LONG and STAGE_APPEND_SHORT both SUCCEEDED on attempt 1 with no error and relation_status EVALUATED. Zero nonready index rows. The status runner verified job input integrity and committed approval provenance. This confirms the observed real worker commit/readback, not independent verification of reviewer label correctness, long-window F2 coverage, concurrent chat latency, duplicate enqueue/restart recovery, or multi-node production behavior. No worker/HTTP timing logs were supplied. Do not repeat initial/append fixtures after these approvals. Retire or rotate the local staging admin credential after testing; never reuse it in production. No secrets recorded here.

Remaining first-share gates: reconcile team branch UI/DB differences, validate portable dependencies and deployment configuration, document explicit staged-only startup and operational limitations. Production remains blocked pending actual ACTIVE/version-aware migration, protected new-document queue, multi-node coherence and real-service checks.

## 팀 분기 기능 대조 및 1차 공유 범위 (2026-12-09)

기준: 팀 feature/integration f5216fa, detect-review 2467146, staff-chat 82c7710, ui 4adbb2e. 개인 통합 준비 브랜치 7fa4dbb의 실제 파일과 비교.

| 구분 | 반영 기준 |
| --- | --- |
| 직원 로그인 | 별도 /staff 화면이 누락되어 팀 원본 HTML을 복원하고 기존 로그인·비밀번호 변경·세션 API에 연결. 기존 /login 및 /start 흐름과 관리자 권한 검사는 그대로 유지. 실브라우저 재검증 필요 |
| 직원·팀·문서 관리 | 기존 팀 관리 함수, 문서 메타데이터 관리, 일괄 상태 변경, CSV 및 시스템 점검 경로가 존재. V7 권한별 복원 및 문서 조회/신규 등록 확장 경로 유지. 전체 UI 행동 검증은 미완료 |
| detect-review | 별도 V6 기반 rag.detect_review의 0008/0009는 현재 Alembic 체인과 충돌하고 검토 후 실제 재적재가 아닌 판정 기록 중심. 그대로 병합하지 않음. V7 검토·승인·적재·감사 경로 유지. V6 전용 판정 내보내기/이전 데이터 이관이 필요한 경우 독립 호환 설계 필요 |
| UI mock | 실제 업무 DB에 연결되지 않는 mock 화면은 운영 경로에 병합하지 않음 |
| 실행 환경 | 기존 requirements.txt와 .python-version은 V6/팀 과거 설정이며 GB 서명 아티팩트는 실제 검증된 Python 및 numpy/scipy/scikit-learn 버전에 종속. 로컬 성공 환경의 패키지 버전 인벤토리를 먼저 확보하고 별도 V7 실행 명세를 작성. 기존 환경 재설치 금지 |

현재 팀 서버의 운영 프로필은 의도적으로 기동 차단되어 있으며, 5549 격리 검증용 HTTP/Worker만 확인된 상태. 팀 원격 저장소에 1차 공유할 경우 별도 검토 브랜치와 한국어 실행 안내를 사용하고 운영 integration/main을 덮어쓰지 않는다. 새 문서 비동기 적재, ACTIVE 데이터 버전, 두 노드 공유 상태 및 실제 배포는 미검증.
