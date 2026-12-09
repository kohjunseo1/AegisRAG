# AegisRAG

**한국어 금융 문서를 위한 개인정보 보호형 RAG**

한국어 금융 업무 문서를 대상으로 개인정보 보호, 인물 식별, 근거 검색 및 권한별 정보 공개를 결합한 RAG 시스템입니다.

[![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-EE4C2C?logo=pytorch&logoColor=white)](https://pytorch.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

[아키텍처](#아키텍처) · [핵심 기능](#핵심-기능) · [평가 결과](#평가-결과) · [실행 방법](#실행-방법)

## 프로젝트 개요

금융 문서의 개인정보를 모두 동일한 값으로 마스킹하면 검색에 필요한 식별 정보까지 사라집니다. 반대로 이름이나 토큰의 일치만으로 인물을 연결하면 동명이인의 정보가 혼합될 수 있습니다.

AegisRAG는 이러한 문제를 해결하기 위해 **개인정보 보호 범위, 인물 간 관계, 답변의 근거, 정보 공개 권한**을 서로 독립적인 판단 단계로 구성합니다.

- **개인정보 보호:** 개인정보 탐지 및 HMAC 기반 가명처리
- **인물 식별:** 문서 내 속성 소유 관계와 문서 간 인물 연결
- **검색:** 식별 조건과 문맥을 결합한 검색 및 가변 문서 선별
- **근거 검증:** 근거 검증과 권한에 따른 정보 복원

## 아키텍처

```mermaid
flowchart TD
    subgraph INDEX["문서 적재"]
        D["금융 업무 문서"] --> N["개인정보 탐지"]
        N --> P{"Privacy Gate"}
        P -->|READY| E["관계 추출 및 인물 식별"]
        E --> M["HMAC 가명처리"]
        P -->|REVIEW| R["관리자 검토"]
        P -->|BLOCKED| X["적재 차단"]
    end

    M --> DB[("검색 인덱스")]
    M --> V[("Vault")]
    E --> I[("인물 사전")]

    subgraph QUERY["질의 처리"]
        Q["사용자 질의"] --> A["접근 권한 및 질의 보호"]
        A --> H["하이브리드 검색 및 가변 문서 선별"]
        H --> G["Evidence Gate"]
        G --> L["HCX-007"]
        L --> C["출력 검증"]
        G --> F["근거 발췌 또는 추가 확인"]
        C --> F
        C --> O["답변 복원"]
        F --> O
        H --> W["문서 복원"]
        O --> UI["챗봇 화면"]
        W --> UI
    end

    DB --> H
    I --> H
    I --> G
    V --> O
    V --> W
```

문서와 질의의 탐지·임베딩·검색 및 복원은 로컬에서 처리합니다. 외부 LLM에는 보호 처리된 질의와 근거를 전달하도록 설계하고, 원문 매핑은 별도의 Vault에서 관리합니다. 관리자 검토 이후에는 검증을 거쳐 문서, 관계 정보 및 임베딩을 증분 적재합니다. 개인정보 보호 및 접근 권한 검사는 적재와 검색 단계에서 각각 수행합니다.

## 핵심 기능

### 개인정보 탐지 및 보호

ModernBERT 단일 모델과 한국어 문맥·형식 후처리를 결합하여 이름, 전화번호, 이메일, 주소, 주민등록번호, 계좌번호, 카드번호를 탐지합니다. 유형·경계 판정과 실제 보호 구간을 분리하고 불확실한 구간은 보호 범위에 유지합니다.

라벨별 정규화 및 HMAC-SHA256 토큰을 사용해 원문을 노출하지 않고 동일 값의 검색을 지원합니다.

### 인물 식별 기반 검색

문서 내 인물과 개인정보의 소유 관계는 RE로 분석하고, 문서 간 인물 연결은 ER로 판단합니다. Gradient Boosting 기반 인물 쌍 점수에 그래프 충돌 제약을 적용하며, 충분한 근거가 없는 연결은 유보합니다. 이름 토큰의 일치를 동일인 확정으로 취급하지 않습니다.

가명 토큰·지역 조건, BGE-M3, Kiwi/BM25를 결합하고 RRF와 Cross-Encoder로 후보를 재정렬합니다. 질의 유형과 조건 일치에 따라 반환 문서 수를 조절합니다.

### 근거 기반 답변 생성

Evidence Gate에서 인물·속성 관계와 질의 조건을 확인하고, 문서 내 등장 위치에 대응하는 별칭을 사용해 HCX-007에 근거를 전달합니다. 출처·별칭 범위와 위험한 정보 결합을 검사하며, 근거가 불확실한 경우 문서 구절 발췌 또는 추가 확인으로 전환합니다.

### 권한별 정보 공개

계정·팀·직책에 따라 검색 가능한 문서를 제한하고, 개인정보 유형마다 FULL / PARTIAL / NONE 정책을 적용합니다. 문서 열람 권한과 답변의 인물 귀속 검증을 분리하며 복원 행위를 감사 로그에 기록합니다.

| FULL | PARTIAL | NONE |
| :--- | :--- | :--- |
| 홍길동 | 홍\*동 | 인물 토큰 |
| 010-1234-5678 | 010-\*\*\*\*-5678 | 전화번호 토큰 |

<sub>설명용 합성 값. 주민등록번호·계좌번호·카드번호는 일부 복원까지만 허용합니다. 일반 업무 계정의 복원 정책 기준이며, 격리된 합성 데이터 시연의 관리자 전체 복원은 별도의 검증용 설정입니다.</sub>

## 평가 결과

**A187 · 합성 금융 문서 187건 / 검색 질의 88개**

| 평가 항목 | 지표 | 결과 |
| --- | --- | ---: |
| PII Detection | Strict F1 | **99.67%** |
| PII Protection | Mask Char Recall | 100.00% |
| Relation Extraction | F1 | 98.58% |
| Entity Resolution | Cross-document F1 | **99.64%** |
| Homonym Resolution | F1 | 82.24% → **95.86%** |
| Retrieval | Hit@1 / Hit@5 | **96.59% / 100%** |
| Retrieval | MRR | 0.9792 |

동명이인 음성 쌍 104개에 대한 오병합 건수는 **38 → 0쌍**으로 감소했습니다.

#### 가변 문서 선별

| 선별 방식 | Precision | Micro Recall | Micro F1 | 평균 문서 수 |
| --- | ---: | ---: | ---: | ---: |
| Top-5 | 44.77% | 74.06% | 55.81% | 5.00 |
| Top-10 | 29.32% | 96.99% | 45.03% | 10.00 |
| **AegisRAG** | **72.88%** | **96.99%** | **83.23%** | **4.02** |

Top-10과 동일한 정답 회수 건수(258/266)를 유지하면서 반환 문서 수를 880건에서 354건으로 **59.77% 감소**시켰습니다.

<details>
<summary>추가 개인정보 탐지 평가</summary>

| 데이터셋 | 문서 수 | Strict F1 | Mask Char Recall |
| --- | ---: | ---: | ---: |
| A187 | 187 | 99.67% | 100.00% |
| B171 | 171 | 97.95% | 100.00% |
| Hard403 | 403 | 90.86% | 99.19% |

</details>

> 위 결과는 개발 과정에서 활용한 합성 데이터의 오프라인 평가입니다. 검색은 사용자별 ACL 적용 전 기준이며, 탐지 성능은 단일 모델과 후처리의 결합 결과입니다. 독립적인 블라인드 일반화 성능, 최종 생성 답변 정확도 또는 개인정보 유출 방지를 보장하지 않습니다.

[상세 평가 지표 및 실전 2 기준선 (이전 평가 기록)](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/docs/V7_EVALUATION.md)

### Holdout2 검색 평가

| 평가 항목 | 결과 |
| --- | ---: |
| 전체 검색 질의 | 155개 |
| Hit@1 | 136/155 (87.74%) |
| Hit@5 | 142/155 (91.61%) |
| Hit@10 | 145/155 (93.55%) |
| MRR | 0.8991 |
| 평균 오프라인 검색 시간 | 1.9277초 |

위 검색 결과는 Holdout2를 활용해 개선한 V8 검색 후보의 측정값이며, 최초 블라인드 평가가 아닙니다. 측정 당시 741개 문서가 READY 상태였습니다. [상세 결과](deliverables/holdout2_v8_final_candidate.md)

### 최종 합성 데이터 시연 검증

| 검증 항목 | 결과 |
| --- | ---: |
| Holdout2 전체 문서 | 756건 |
| 검증 시점 문서 상태 | READY 743 / REVIEW_REQUIRED 11 / BLOCKED 2 |
| 선정 시연 대화 구조 검사 | 54/54 |
| 접근 권한 검사 | 23/23 |
| 외부 모델 호출 | 32/32 성공 |
| 평균 / 중앙 응답 시간 | 4.396 / 4.394초 |

선정된 시연 사례의 구조·권한 검증 결과입니다. 전체 답변의 사실 정확도, 7개 개인정보 유형의 완전한 E2E 검증, 운영 안전성을 보장하지 않습니다. 주민등록번호 복원 E2E, 장문 관계 추론, 일반 질의 강건성 및 H1/H2 통합 평가는 별도 검증 대상입니다.

[평가 결과 모음](deliverables/README.md) · [검증 범위 및 한계](docs/V7_RELEASE_STATUS.md)

## 프로젝트 개발 과정

**실전 1 — 개인정보 탐지**  
한국어 토큰 분류 모델과 규칙 기반 탐지 방식을 비교하고 보호 범위 중심으로 개선했습니다. 이후 종합 프로젝트에서 ModernBERT 단일 탐지 모델로 통합했습니다. [연구 계획](docs/stage1_research_plan.md)

**실전 2 — 가명처리 기반 RAG**  
HMAC 가명 토큰, 정규화, 주소 조건, 의미 검색과 HCX-007을 연결했습니다. [연구 계획](docs/stage2_research_plan.md) · [V6 코드 및 평가](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline)

**종합 — AegisRAG V7**  
RE/ER 인물 관계 분석, Hybrid Retrieval, Evidence Gate, 권한별 복원 및 기존 팀 UI·DB를 하나의 로컬 통합 경로로 구성했습니다.

## 기술 스택

| 영역 | 기술 |
| --- | --- |
| 탐지 및 인물 식별 | ModernBERT, PyTorch, Transformers, Gradient Boosting |
| 검색 | BGE-M3, Kiwi, BM25, RRF, BGE Cross-Encoder |
| 답변 생성 | HyperCLOVA X HCX-007 |
| 저장 및 보안 | PostgreSQL, pgvector, HMAC-SHA256, ACL |
| 애플리케이션 | FastAPI, HTML/CSS/JavaScript |
| 인프라 | Docker, Alembic |

## 저장소 구조 및 문서

```text
AegisRAG/
├── starter/        # AI 파이프라인, 개인정보 보호, 검색, 권한 제어
├── models/         # 모델 버전 및 무결성 명세
├── web/            # 챗봇 및 업무 관리자 화면
├── server_admin/   # 서버 운영 및 데이터 버전 관리
├── migrations/     # DB 스키마 마이그레이션
├── vendor/         # 검증된 관계 추론 소스
├── scripts/        # 개인 재현·검증·실행 명령
├── tests/          # 회귀 테스트
├── eval/           # 평가 도구
├── deliverables/   # 평가 결과 요약
├── docs/           # 연구 및 기술 문서
└── server.py       # FastAPI 진입점
```

| 문서 | 설명 |
| --- | --- |
| [평가 결과](deliverables/README.md) | Holdout2 평가 요약 |
| [재현 및 실행 안내](PORTFOLIO_GUIDE.md) | 기존 검증 환경, 필수 아티팩트 및 실행 명령 |
| [검증 현황](docs/V7_RELEASE_STATUS.md) | 검증 범위 및 남은 과제 |
| [기존 팀 운영 구조](https://github.com/kohjunseo1/AegisRAG/blob/c8a9b20a0413a680fc1e6a667667d46f8e0083fb/docs/TEAM_OPERATIONS_BASELINE.md) | 이전 팀 서버 운영 참고 자료 |

<details>
<summary>주요 구현 파일</summary>

- [Detection](starter/v7_context_validated.py) · [Pseudonymization](starter/s2_pseudonymizer.py)
- [Entity Resolution](starter/v7_er_final_policy.py) · [Hybrid Retrieval](starter/v7_retrieval_final_v3.py)
- [Evidence Gate](starter/v7_evidence_gate_lab.py) · [Grounded Response](starter/v7_grounded_response.py)
- [Live Runtime](starter/v7_final_live_smoke.py) · [UI Adapter](starter/v7_final_ui_preview.py)
- [Access Control](starter/business_admin.py) · [Restoration](starter/restore.py)
- [Document Ingestion](starter/v7_ingestion_stage.py) · [Review](starter/v7_document_review.py)

</details>

## 실행 방법

개인 main은 합성 데이터 기반 포트폴리오 및 재현용입니다. 팀 운영 서버에 바로 배포하는 버전이 아닙니다. 현재 검증된 기존 로컬 환경에서 실행합니다.

```bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh check
bash scripts/portfolio.sh serve
```

[로그인 화면](http://127.0.0.1:8080/login)에서 접속합니다. 기존 환경의 보호된 관리자 인증 설정 경로가 필요한 경우 실행 전 `SERVER_ADMIN_STATE_DIR`를 해당 절대 경로로 지정합니다.

선정 시연 사례 재현은 서버가 실행 중인 별도 터미널에서 진행합니다.

```bash
cd ~/projects/aegis-v7-next/privacy-rag-e2e
conda activate aegisrag-retrieval
bash scripts/portfolio.sh replay
```

재현 스크립트는 격리된 임시 권한 검증 계정과 감사 기록을 사용합니다. 기존 DB를 초기화하지 마세요. 모델·데이터·인물 사전·서명된 아티팩트의 준비 조건은 [재현 및 실행 안내](PORTFOLIO_GUIDE.md)를 참고하세요. 새로운 PC에서의 설치 및 운영 배포는 아직 검증되지 않았습니다.

## 데이터 및 보안

- 개인정보 원문, 복원 매핑, Gold 데이터, 비공개 평가 결과, 모델 체크포인트, 비밀번호 및 API 키는 Git에 포함하지 않습니다.
- 합성 데이터 전용 관리자 미리보기 및 외부 모델 호출 설정은 실제 운영 환경의 기본값으로 사용하지 않습니다.
- 기준 엔진은 [1db8944](https://github.com/kohjunseo1/AegisRAG/commit/1db8944217b55547d1a357d0bc8d286965072d41)이며, 이후 관계 추론 소스 패키징 및 로그인·대화 UI 수정이 반영되었습니다.
- 실험용 이름(`lab`, `preview`, `smoke`, `final_v3` 등)의 모듈도 실제 실행 의존성일 수 있으므로 파일명만 보고 삭제하지 않습니다.

[Development branch](https://github.com/kohjunseo1/AegisRAG/tree/feature/v7-rag-e2e) · [V7 rehearsal snapshot](https://github.com/kohjunseo1/AegisRAG/tree/archive/v7-rehearsal)
