# AegisRAG

> **Privacy-Preserving RAG for Korean Financial Documents**  
> 금융 업무 환경을 위한 개인정보 보호형 RAG 시스템

개인정보를 단순히 마스킹하는 데 그치지 않고, **누구의 정보인지, 어떤 근거로 답변할지, 누구에게 어느 수준까지 공개할지**를 분리하여 판단하는 RAG 프로젝트입니다.

**현재 상태 — V7 로컬 통합 프로토타입 (2026-12-07)**  
실전 프로젝트 1·2의 결과를 종합 프로젝트로 통합했습니다. 기존 적재 문서에 대한 인증·검색·답변·권한별 복원 E2E를 개발했으며, 관리자 승인 이후의 인물 사전 증분 갱신, 신규 데이터 일반화, 팀 서버 통합은 개발 중입니다. 운영 배포나 실제 금융 데이터의 안전성을 인증받은 시스템은 아닙니다.

- **팀 프로젝트:** LIKELION AI · TEAM 05
- **개인 저장소:** 팀 프로젝트 기반 탐지·가명처리·RE/ER·검색·답변 검증 통합 개발 및 실험 기록
- [평가 결과 및 해석](docs/V7_EVALUATION.md) · [현재 실행·재현 조건](docs/V7_REPRODUCTION.md) · [개발 브랜치](https://github.com/kohjunseo1/AegisRAG/tree/feature/v7-rag-e2e)

## 1. 프로젝트 발전 과정

| 단계 | 해결 과제 | 주요 구현 |
| --- | --- | --- |
| **실전 1 — PII Detection** | 한국어 금융 문서에서 개인정보 유형과 경계 탐지 | 모델·규칙 결합 실험, ModernBERT 단일 모델 개선, 유형·경계와 보호 범위 분리 |
| **실전 2 — Privacy-Preserving RAG** | 원문 개인정보를 감추면서 정확한 개체·문서 검색 | 정규화, HMAC 가명 토큰, 지역 조건, Privacy Gate, 의미 검색 및 HCX-007 연동 |
| **종합 — AegisRAG V7** | 동명이인, 잘못된 정보 귀속, 검색 후보 혼입, 권한별 공개 | RE/ER 인물 사전, Hybrid Retrieval, 가변 문서 선별, Evidence Gate, 답변·문서 복원 분리, 팀 UI·DB 통합 |

초기 실전 1·2의 연구 계획은 [Stage 1](docs/stage1_research_plan.md), [Stage 2](docs/stage2_research_plan.md)에 보존되어 있습니다. 기존 V6 코드와 결과는 [archive/v6-baseline](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline)에서 확인할 수 있습니다.

## 2. System Architecture

```mermaid
flowchart TD
    subgraph Ingestion["Offline · 내부 문서 처리"]
        D["금융 문서"] --> N["ModernBERT + 후처리"]
        N --> G{"Privacy Gate"}
        G -->|READY| R["RE / ER 관계 후보"]
        G -->|REVIEW| V["관리자 검토"]
        G -->|BLOCKED| X["처리 중단"]
        V -. "승인 후 증분 통합: 개발 중" .-> R
        R --> P["HMAC 가명처리 · 청킹"]
        P --> I[("가명 문서 · PostgreSQL / pgvector")]
        P --> M[("Vault · 매핑")]
        R --> E[("인물 관계 스냅샷")]
    end
    subgraph Serving["Online · 내부 검색 및 외부 LLM"]
        Q["사용자 질의"] --> A["인증 · ACL"]
        A --> T["질의 탐지 · 보호"]
        T --> H["Hybrid Retrieval"]
        I --> H
        E --> H
        H --> K["조건 일치 · RRF · 재정렬 · 가변 선별"]
        K --> B["Evidence Gate · 요청별 가명 근거"]
        B --> L["HCX-007"]
        B --> F["근거 발췌 / 추가 확인"]
        L --> C["출처 · 별칭 · 결합 위험 검사"]
        C --> F
        C --> O["답변 복원 정책"]
        F --> O
        K --> W["관련 문서 복원 정책"]
        M --> O
        M --> W
        O --> U["기존 팀 챗봇 UI"]
        W --> U
    end
```

검색 및 복원은 내부에서 수행합니다. 외부 LLM에는 보호 처리된 질문과 문서 근거를 전달하도록 설계했으며, 현재 합성 데이터로만 연동을 검증했습니다. 탐지 누락 가능성 때문에 개인정보 유출이 없다고 보장하지 않습니다.

## 3. Technical Contributions

### 01 · Detection & Privacy Gate
- ModernBERT 기반 7종 개인정보 토큰 분류와 한국어 문맥·형식 후처리.
- 유형/경계가 정확한 탐지 결과와 실제 보호할 문자 범위를 구분합니다.
- 불확실한 구간은 보호 범위에 남기고 자동 처리·검토·차단 경로로 나눕니다. 검토 후 적재는 최종 런타임 증분 갱신과 연결하는 단계입니다.

### 02 · Entity Resolution & Relation Extraction
- RE: 문서 내 인물과 속성 사이의 소유 관계 후보를 문맥 모델 및 구조 검증으로 분석.
- ER: Gradient Boosting 기반 인물 쌍 점수, 그래프 충돌 제약, 직접 근거를 조합해 잘못된 병합을 줄입니다.
- 동일 이름 HMAC 토큰을 동일 인물 ID로 간주하지 않으며, 근거가 부족한 연결은 유보합니다. 인물 사전은 확정 신원이나 공개 승인 목록이 아닙니다.

### 03 · Identity-Aware Hybrid Retrieval
- 정규화한 가명 토큰·지역 조건과 BGE-M3 의미 검색, Kiwi/BM25 키워드 검색을 결합합니다.
- RRF(Reciprocal Rank Fusion), 조건별 순위, 로컬 BGE Cross-Encoder의 문서·구절 재평가를 사용합니다.
- 질의 유형과 조건 일치에 따라 반환 문서 수를 조절하고, 검색 후보와 답변 근거를 구분합니다.

### 04 · Evidence Gate & Grounded Generation
- 인물/속성 관계 및 조건 충족 여부를 검토하고, 문서 내 등장 위치에 대응하는 요청별 별칭으로 근거를 전달합니다.
- HCX-007 구조화 출력의 출처와 별칭 범위를 검사하고 위험한 다중 문서 결합을 제한합니다.
- 불확실한 경우 원문에 대응하는 가명 구절 발췌 또는 추가 질문으로 전환합니다. 모든 생성 문장의 의미적 참·거짓을 완벽하게 검증하는 것은 아닙니다.

### 05 · Access Control & Operations
- 계정·팀·직책 정책에 따라 검색 전 문서 범위를 제한합니다.
- 이름, 전화번호, 이메일, 주소, 주민등록번호, 계좌번호, 카드번호에 개별 복원 정책을 적용합니다. 주민등록번호·계좌·카드는 일부 복원까지만 허용합니다.
- 최신 코드에서는 답변의 귀속 검증과 관련 문서의 독립적인 복원 경로를 분리했습니다. 전체 회귀 검증은 진행 중입니다.
- 복원 감사 로그, 관리자 UI, 제한적인 세션 기반 멀티턴을 포함합니다. 키·데이터 버전 및 서버 순차 전환은 팀 운영 구조이며 V7 다중 서버 실측 검증은 남아 있습니다.

## 4. Evaluation Highlights

> 아래 수치는 합성 데이터 기반 **오프라인 개발 평가**입니다. 모델 학습 데이터와 별도로 평가했더라도 후처리·검색 정책 개선 과정에서 사용한 데이터이므로 독립적인 블라인드 일반화 성능으로 해석하지 않습니다.

### PII Detection

| 데이터 | 문서 수 | Strict P | Strict R | Strict F1 | Mask Char Recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| A187 (Holdout 1) | 187 | 99.67% | 99.67% | **99.67%** | 100.00% |
| B171 | 171 | 96.24% | 99.72% | **97.95%** | 100.00% |
| Hard403 | 403 | 89.10% | 92.70% | **90.86%** | 99.19% |

단일 모델 one-pass + core postal join / semantic guard 후보 평가. Mask Char Recall은 정답 개인정보 문자에 대한 보호 구간 커버리지이며 실제 외부 전송 안전성 인증이 아닙니다.

### RE / ER — A187

| 평가 대상 | Precision | Recall | F1 | TP / Gold |
| --- | ---: | ---: | ---: | ---: |
| 속성 소유 관계 | 100.00% | 97.20% | 98.58% | 278 / 286 |
| 문서 간 인물 연결 | 100.00% | 99.28% | 99.64% | 2,193 / 2,209 |
| 동명이인 내 연결 | 100.00% | 92.05% | 95.86% | 81 / 88 |
| 인물 사전 후보 | 100.00% | 99.53% | 99.76% | 210 / 211 |

동명이인 음성 쌍 104개 중 오병합 38 → 0개, F1 82.24% → 95.86%. 잘못 연결하는 대신 일부 판단을 유보하는 정책을 채택했습니다.

### Retrieval — A187 / 88 queries

**Hit@1 96.59% (85/88) · Hit@5 100% (88/88) · MRR 0.9792**

| 반환 정책 | Precision | Micro Recall | Micro F1 | 평균 반환 수 |
| --- | ---: | ---: | ---: | ---: |
| Top-5 | 44.77% | 74.06% | 55.81% | 5.00 |
| Top-10 | 29.32% | 96.99% | 45.03% | 10.00 |
| **V7 가변 선별** | **72.88%** | **96.99%** | **83.23%** | **4.02** |

Top-10과 같은 정답 문서 회수 건수(258/266)를 유지하면서 반환 문서를 880 → 354건으로 약 **59.77% 감소**시켰습니다. 이는 사용자별 ACL 적용 전 검색 후보 평가이며, 답변 정확도나 실제 LLM 비용 절감률을 뜻하지 않습니다.

### Generalization & E2E
- Holdout 2 (756문서 / 155질의) 초기 평가: Strict F1 92.4%, Hit@1 80.6%; 검색 병합 오류 수정 후 Hit@1 87.1%. 최신 V7 전체 재평가는 예정입니다.
- 기존 합성 READY 문서의 로컬 인증·검색·HCX 응답·복원은 시연했습니다. 최신 문서/답변 복원 분리 패치와 전체 직원 계정 회귀 검증은 남아 있습니다.
- 세부 평가 조건과 제한은 [Evaluation](docs/V7_EVALUATION.md)에 정리했습니다.

## 5. Repository Guide

| 목적 | 경로 |
| --- | --- |
| 최신 탐지 모델 및 검증 | [v7_context_validated.py](starter/v7_context_validated.py), [v7_model_store.py](starter/v7_model_store.py) |
| 가명처리 및 질의 보호 | [s2_pseudonymizer.py](starter/s2_pseudonymizer.py), [s2_query_controller.py](starter/s2_query_controller.py) |
| 관계 분석 및 증분 실험 | [v7_er_final_policy.py](starter/v7_er_final_policy.py), [v7_er_append_guard_v3.py](starter/v7_er_append_guard_v3.py) |
| 최종 검색 정책 | [v7_retrieval_final_v3.py](starter/v7_retrieval_final_v3.py) |
| 근거·응답 검증 | [v7_evidence_gate_lab.py](starter/v7_evidence_gate_lab.py), [v7_grounded_response.py](starter/v7_grounded_response.py) |
| V7 로컬 통합 경로 | [v7_final_live_smoke.py](starter/v7_final_live_smoke.py), [v7_final_ui_preview.py](starter/v7_final_ui_preview.py) |
| 권한·복원·기록 | [business_admin.py](starter/business_admin.py), [restore.py](starter/restore.py), [v7_chat_history.py](starter/v7_chat_history.py) |
| 적재·검토 | [v7_ingestion_stage.py](starter/v7_ingestion_stage.py), [v7_document_review.py](starter/v7_document_review.py) |
| 서비스·운영 | [server.py](server.py), [web/](web/), [server_admin/](server_admin/), [migrations/](migrations/) |

**Stack:** Python · PyTorch · Transformers · ModernBERT · BGE-M3 · BM25/Kiwi · PostgreSQL/pgvector · FastAPI · HyperCLOVA X HCX-007 · Docker · HTML/CSS/JS.

## 6. Run & Reproduce

현재 버전은 **기존 격리 로컬 A187 환경을 전제로 한 연구·개발용 통합 프로토타입**입니다. 새 clone만으로 모델, 데이터, DB, 인물 스냅샷이 자동 준비되지는 않습니다.

- [현재 V7 재현 조건 및 실행 명령](docs/V7_REPRODUCTION.md)
- [팀 기존 설치 가이드](SETUP.md) — V7 최종 실행과 구분
- [팀 운영 문서 원본](docs/TEAM_OPERATIONS_BASELINE.md)
- 탐지 모델 manifest: [models/v7_model_release.json](models/v7_model_release.json)

실제 모델 접근 권한, 별도 합성 데이터, 로컬 비밀 설정이 필요합니다. 공개 저장소에 원본 데이터나 비밀 값을 추가하지 않습니다. 기존 실험 코드도 재현 및 변경 이력 보존을 위해 유지합니다.

## 7. Remaining Work

- [ ] 관리자 승인 → 원자적 증분 적재 → 인물 사전 및 런타임 갱신
- [ ] 문서 수정·삭제, 중복 적재, 실패 롤백 및 재시작 검증
- [ ] 범용 데이터 경로 및 신규 DB 실행 환경
- [ ] 멀티턴 조건 누적·반복 검색, 누적 개인정보 공개 검증
- [ ] Holdout 2 최신 통합 재평가 및 별도 미사용 데이터 평가
- [ ] 계정별 권한 회귀, 팀 서버·데이터 버전 전환 통합 검증

## History

| 브랜치 | 역할 |
| --- | --- |
| [main](https://github.com/kohjunseo1/AegisRAG/tree/main) | 최신 공개 개발 스냅샷 |
| [feature/v7-rag-e2e](https://github.com/kohjunseo1/AegisRAG/tree/feature/v7-rag-e2e) | V7 통합 개발 |
| [archive/v7-rehearsal](https://github.com/kohjunseo1/AegisRAG/tree/archive/v7-rehearsal) | 2026-12-03 리허설 코드 보존 |
| [archive/v6-baseline](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline) | 기존 실전 1·2 코드 및 평가 보존 |

팀 공통 구현과 개인 개발 작업은 Git 이력에 함께 보존합니다. 원본 팀 저장소나 다른 팀원의 작업 브랜치는 이 공개 정리 작업의 대상이 아닙니다.
