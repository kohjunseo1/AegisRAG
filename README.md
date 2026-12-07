# AegisRAG

**Privacy-Preserving RAG for Korean Financial Documents**

한국어 금융 업무 문서를 대상으로 개인정보 보호, 인물 식별, 근거 검색 및 권한별 정보 공개를 결합한 RAG 시스템입니다.

[![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-EE4C2C?logo=pytorch&logoColor=white)](https://pytorch.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

[Architecture](#architecture) · [Key Features](#key-features) · [Benchmarks](#benchmarks) · [Reproduction](docs/V7_REPRODUCTION.md)

## Overview

금융 문서의 개인정보를 모두 동일한 값으로 마스킹하면 검색에 필요한 식별 정보까지 사라집니다. 반대로 이름이나 토큰의 일치만으로 인물을 연결하면 동명이인의 정보가 혼합될 수 있습니다.

AegisRAG는 이러한 문제를 해결하기 위해 **개인정보 보호 범위, 인물 간 관계, 답변의 근거, 정보 공개 권한**을 서로 독립적인 판단 단계로 구성합니다.

- **Privacy:** 개인정보 탐지 및 HMAC 기반 가명처리
- **Identity:** 문서 내 속성 소유 관계와 문서 간 인물 연결
- **Retrieval:** 식별 조건과 문맥을 결합한 검색 및 가변 문서 선별
- **Grounding:** 근거 검증과 권한에 따른 정보 복원

현재 버전은 합성 금융 문서 기반의 V7 로컬 통합 프로토타입입니다. 기존 적재 문서의 질의응답·권한별 복원 경로를 시연했으며, 신규 문서 증분 처리와 운영 환경 검증을 진행하고 있습니다. 팀 프로젝트를 기반으로 한 개인 개발·실험 저장소입니다.

## Architecture

```mermaid
flowchart TD
    subgraph INDEX["Document Ingestion"]
        D["Financial Documents"] --> N["PII Detection"]
        N --> P{"Privacy Gate"}
        P -->|READY| E["Relation Extraction / Entity Resolution"]
        E --> M["HMAC Pseudonymization"]
        P -->|REVIEW| R["Human Review"]
        P -->|BLOCKED| X["Stop"]
    end

    M --> DB[("RAG Index")]
    M --> V[("Vault")]
    E --> I[("Person Registry")]

    subgraph QUERY["Query Processing"]
        Q["User Query"] --> A["Access Control / Query Protection"]
        A --> H["Hybrid Retrieval / Adaptive Selection"]
        H --> G["Evidence Gate"]
        G --> L["HCX-007"]
        L --> C["Output Validation"]
        G --> F["Extractive Fallback / Clarification"]
        C --> F
        C --> O["Answer Restoration"]
        F --> O
        H --> W["Document Restoration"]
        O --> UI["Chat Interface"]
        W --> UI
    end

    DB --> H
    I --> H
    I --> G
    V --> O
    V --> W
```

문서와 질의의 탐지·임베딩·검색 및 복원은 로컬에서 처리합니다. 외부 LLM에는 보호 처리된 질의와 근거를 전달하도록 설계하고, 원문 매핑은 별도의 Vault에서 관리합니다. 관리자 검토 경로는 승인 이후의 증분 갱신과 통합하는 단계입니다.

## Key Features

### Privacy-aware detection

ModernBERT 단일 모델과 한국어 문맥·형식 후처리를 결합하여 이름, 전화번호, 이메일, 주소, 주민등록번호, 계좌번호, 카드번호를 탐지합니다. 유형·경계 판정과 실제 보호 구간을 분리하고 불확실한 구간은 보호 범위에 유지합니다.

라벨별 정규화 및 HMAC-SHA256 토큰을 사용해 원문을 노출하지 않고 동일 값의 검색을 지원합니다.

### Identity-aware retrieval

문서 내 인물과 개인정보의 소유 관계는 RE로 분석하고, 문서 간 인물 연결은 ER로 판단합니다. Gradient Boosting 기반 인물 쌍 점수에 그래프 충돌 제약을 적용하며, 충분한 근거가 없는 연결은 유보합니다. 이름 토큰의 일치를 동일인 확정으로 취급하지 않습니다.

가명 토큰·지역 조건, BGE-M3, Kiwi/BM25를 결합하고 RRF와 Cross-Encoder로 후보를 재정렬합니다. 질의 유형과 조건 일치에 따라 반환 문서 수를 조절합니다.

### Evidence-grounded generation

Evidence Gate에서 인물·속성 관계와 질의 조건을 확인하고, 문서 내 등장 위치에 대응하는 별칭을 사용해 HCX-007에 근거를 전달합니다. 출처·별칭 범위와 위험한 정보 결합을 검사하며, 근거가 불확실한 경우 문서 구절 발췌 또는 추가 확인으로 전환합니다.

### Policy-based disclosure

계정·팀·직책에 따라 검색 가능한 문서를 제한하고, 개인정보 유형마다 FULL / PARTIAL / NONE 정책을 적용합니다. 문서 열람 권한과 답변의 인물 귀속 검증을 분리하며 복원 행위를 감사 로그에 기록합니다.

| FULL | PARTIAL | NONE |
| :--- | :--- | :--- |
| 홍길동 | 홍\*동 | 인물 토큰 |
| 010-1234-5678 | 010-\*\*\*\*-5678 | 전화번호 토큰 |

<sub>설명용 합성 값. 주민등록번호·계좌번호·카드번호는 일부 복원까지만 허용합니다. 최신 복원 분리 코드의 전체 회귀 검증은 진행 중입니다.</sub>

## Benchmarks

**A187 · 합성 금융 문서 187건 / 검색 질의 88개**

| Task | Metric | Result |
| --- | --- | ---: |
| PII Detection | Strict F1 | **99.67%** |
| PII Protection | Mask Char Recall | 100.00% |
| Relation Extraction | F1 | 98.58% |
| Entity Resolution | Cross-document F1 | **99.64%** |
| Homonym Resolution | F1 | 82.24% → **95.86%** |
| Retrieval | Hit@1 / Hit@5 | **96.59% / 100%** |
| Retrieval | MRR | 0.9792 |

동명이인 음성 쌍 104개에 대한 오병합 건수는 **38 → 0쌍**으로 감소했습니다.

#### Adaptive document selection

| Policy | Precision | Micro Recall | Micro F1 | Avg. Documents |
| --- | ---: | ---: | ---: | ---: |
| Top-5 | 44.77% | 74.06% | 55.81% | 5.00 |
| Top-10 | 29.32% | 96.99% | 45.03% | 10.00 |
| **AegisRAG** | **72.88%** | **96.99%** | **83.23%** | **4.02** |

Top-10과 동일한 정답 회수 건수(258/266)를 유지하면서 반환 문서 수를 880건에서 354건으로 **59.77% 감소**시켰습니다.

<details>
<summary>추가 개인정보 탐지 평가</summary>

| Dataset | Documents | Strict F1 | Mask Char Recall |
| --- | ---: | ---: | ---: |
| A187 | 187 | 99.67% | 100.00% |
| B171 | 171 | 97.95% | 100.00% |
| Hard403 | 403 | 90.86% | 99.19% |

</details>

> 위 결과는 개발 과정에서 활용한 합성 데이터의 오프라인 평가입니다. 검색은 사용자별 ACL 적용 전 기준이며, 탐지 성능은 단일 모델과 후처리의 결합 결과입니다. 독립적인 블라인드 일반화 성능, 최종 생성 답변 정확도 또는 개인정보 유출 방지를 보장하지 않습니다.

[상세 평가 지표 · 실전 2 기준선 · Holdout 2 초기 평가](docs/V7_EVALUATION.md)

## Project History

**실전 1 — 개인정보 탐지**  
한국어 토큰 분류 모델과 규칙 기반 탐지 방식을 비교하고 보호 범위 중심으로 개선했습니다. 이후 종합 프로젝트에서 ModernBERT 단일 탐지 모델로 통합했습니다. [연구 계획](docs/stage1_research_plan.md)

**실전 2 — 가명처리 기반 RAG**  
HMAC 가명 토큰, 정규화, 주소 조건, 의미 검색과 HCX-007을 연결했습니다. [연구 계획](docs/stage2_research_plan.md) · [V6 코드 및 평가](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline)

**종합 — AegisRAG V7**  
RE/ER 인물 관계 분석, Hybrid Retrieval, Evidence Gate, 권한별 복원 및 기존 팀 UI·DB를 하나의 로컬 통합 경로로 구성했습니다.

## Technology

| Layer | Stack |
| --- | --- |
| Detection & Identity | ModernBERT, PyTorch, Transformers, Gradient Boosting |
| Retrieval | BGE-M3, Kiwi, BM25, RRF, BGE Cross-Encoder |
| Generation | HyperCLOVA X HCX-007 |
| Storage & Security | PostgreSQL, pgvector, HMAC-SHA256, ACL |
| Application | FastAPI, HTML/CSS/JavaScript |
| Infrastructure | Docker, Alembic |

## Repository & Documentation

```text
AegisRAG/
├── starter/        # AI pipeline, privacy, retrieval, authorization
├── models/         # Model revision manifest
├── web/            # Chat and business administration UI
├── server_admin/   # Server operations and data versions
├── migrations/     # Database schema migrations
├── tests/          # Tests
├── eval/           # Evaluation tools
├── docs/           # Research and technical documentation
└── server.py       # FastAPI entry point
```

| Documentation | Description |
| --- | --- |
| [Evaluation](docs/V7_EVALUATION.md) | 평가 기준, 상세 결과 및 한계 |
| [Reproduction](docs/V7_REPRODUCTION.md) | V7 모델·데이터·DB 준비 조건 및 실행 방법 |
| [Operations](docs/TEAM_OPERATIONS_BASELINE.md) | 기존 팀 서버 운영 및 관리 구조 |

<details>
<summary>Implementation entry points</summary>

- [Detection](starter/v7_context_validated.py) · [Pseudonymization](starter/s2_pseudonymizer.py)
- [Entity Resolution](starter/v7_er_final_policy.py) · [Hybrid Retrieval](starter/v7_retrieval_final_v3.py)
- [Evidence Gate](starter/v7_evidence_gate_lab.py) · [Grounded Response](starter/v7_grounded_response.py)
- [Live Runtime](starter/v7_final_live_smoke.py) · [UI Adapter](starter/v7_final_ui_preview.py)
- [Access Control](starter/business_admin.py) · [Restoration](starter/restore.py)
- [Document Ingestion](starter/v7_ingestion_stage.py) · [Review](starter/v7_document_review.py)

</details>

실행에는 별도로 준비된 합성 데이터, 모델 접근 권한, 격리 DB 및 인물 사전 스냅샷이 필요합니다. 구체적인 조건과 명령은 Reproduction 문서를 참고하세요. 실제 금융 데이터에 대한 운영 안전성은 검증되지 않았습니다.

[Development branch](https://github.com/kohjunseo1/AegisRAG/tree/feature/v7-rag-e2e) · [V7 rehearsal snapshot](https://github.com/kohjunseo1/AegisRAG/tree/archive/v7-rehearsal)
