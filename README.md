<h1 align="center">AegisRAG</h1>

<p align="center">
  <b>Privacy-Preserving RAG for Korean Financial Documents</b><br/>
  개인정보 보호와 정확한 업무 정보 검색을 위한 금융 사내 문서 RAG
</p>

<p align="center">
  <a href="#key-results">핵심 성과</a> ·
  <a href="#architecture">시스템 구조</a> ·
  <a href="#core-features">핵심 기술</a> ·
  <a href="docs/V7_EVALUATION.md">상세 평가</a> ·
  <a href="docs/V7_REPRODUCTION.md">실행 가이드</a>
</p>

---

## Overview

금융 사내 문서는 고객의 이름, 연락처, 계좌 정보 등 민감한 개인정보를 포함합니다. 단순 마스킹은 개인정보를 보호할 수 있지만, 동일 인물의 업무 기록을 검색하거나 서로 다른 인물의 정보를 구분하기 어렵습니다.

**AegisRAG**는 개인정보의 탐지·가명처리부터 인물 관계 분석, 근거 검색, 답변 생성, 권한별 복원까지 연결한 개인정보 보호형 RAG 시스템입니다.

> **누구의 정보인지 · 어떤 근거로 답할지 · 누구에게 공개할지**를 독립적으로 판단합니다.

현재 **V7 통합 프로토타입**으로 개발 중이며, 기존 합성 문서에 대한 로컬 질의응답 E2E를 시연했습니다. 신규 문서의 증분 적재 및 운영 환경 검증은 진행 중입니다. 이 저장소는 팀 프로젝트 기반의 개인 개발 및 실험 기록을 포함합니다.

## Key Results

| 개인정보 탐지 F1 | 문서 간 ER F1 | 검색 Hit@1 | 검색 Hit@5 |
| :---: | :---: | :---: | :---: |
| **99.67%** | **99.64%** | **96.59%** | **100%** |

| 동명이인 오병합 인물 쌍 | Top-10 대비 반환 문서 감소 | 정답 문서 회수 |
| :---: | :---: | :---: |
| **38 → 0** | **59.77%** | **258 / 266** (동일 회수 건수 유지) |

<sub>A187 합성 데이터 기반 개발 평가. 검색 88개 질의, 사용자별 접근 권한 적용 전 평가. 탐지 F1은 단일 모델과 후처리 결합 결과이며, 독립 블라인드 성능이나 답변 정확도·유출 방지 보장을 의미하지 않습니다.</sub>

## Project Stages

| 단계 | 목표 | 주요 결과 |
| --- | --- | --- |
| **실전 1** · PII Detection | 한국어 개인정보 탐지 | 모델·규칙 비교 및 ModernBERT 단일 모델 개선 |
| **실전 2** · Private RAG | 가명처리 후 검색 및 답변 | HMAC 토큰, Privacy Gate, 지역 조건, HCX-007 연동 |
| **종합** · AegisRAG V7 | 인물·근거·권한을 고려한 통합 RAG | RE/ER, Hybrid Retrieval, 가변 문서 선별, Evidence Gate, 권한별 복원 |

[실전 1 연구 계획](docs/stage1_research_plan.md) · [실전 2 연구 계획](docs/stage2_research_plan.md) · [V6 기준선 및 개발 이력](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline)

## Architecture

### 1. Document Ingestion

```mermaid
flowchart LR
    A["금융 문서"] --> B["PII 탐지"]
    B --> C{"Privacy Gate"}
    C -->|READY| D["RE / ER"]
    D --> E["HMAC 가명처리"]
    E --> F[("RAG DB")]
    E --> G[("Vault")]
    D --> H[("인물 사전")]
    C -->|REVIEW| I["관리자 검토"]
    I -. "증분 연동 개발 중" .-> D
    C -->|BLOCKED| J["처리 중단"]
```

### 2. Retrieval & Generation

```mermaid
flowchart TD
    Q["사용자 질의"] --> A["인증 · 문서 접근 제어"]
    A --> B["질의 탐지 · 가명처리"]
    B --> C["Hybrid Retrieval"]
    C --> D["재정렬 · 가변 문서 선별"]
    D --> E["Evidence Gate"]
    E --> F["HCX-007 · 구조화 답변"]
    F --> G["출처 · 별칭 · 결합 위험 검사"]
    E --> H["근거 발췌 / 추가 확인"]
    G --> H
    G --> I["답변 복원"]
    H --> I
    D --> J["관련 문서 복원"]
    I --> K["챗봇 UI"]
    J --> K
```

탐지·임베딩·검색·복원은 로컬에서 수행하며, 외부 LLM에는 보호 처리된 질의와 근거를 전달하도록 설계했습니다. 원문 매핑은 Vault에서 별도로 관리합니다.

## Core Features

### 01. PII Detection & Pseudonymization

- **ModernBERT** 기반 개인정보 7종 탐지와 한국어 경계·형식 후처리.
- 정확한 유형/경계 판정과 실제 보호 범위를 분리하고, 불확실한 문서는 검토 경로로 전환.
- 라벨별 정규화와 **HMAC-SHA256** 기반 가명 토큰으로 문서·질의의 동일 값 검색 지원.

### 02. Entity-Aware Retrieval

- **RE (Relation Extraction)**: 문서 내 인물과 연락처·주소 등 속성의 소유 관계 분석.
- **ER (Entity Resolution)**: Gradient Boosting, 그래프 충돌 제약, 직접적인 속성 근거를 결합하여 동명이인 오병합 제한.
- **Hybrid Retrieval**: 가명 토큰·지역 조건 + BGE-M3 + Kiwi/BM25를 결합하고, RRF와 로컬 Cross-Encoder로 재정렬.
- 고정 Top-K 대신 질의 조건에 따른 **가변 문서 선별**로 불필요한 후보 축소.

### 03. Evidence-Grounded Generation

- 검색된 문서와 실제 답변 근거를 구분하는 **Evidence Gate**.
- 문서 내 개인정보 등장 위치를 요청별 별칭으로 관리하여 잘못된 인물 귀속을 제한.
- HCX-007 출력의 출처·별칭 범위 및 위험한 정보 결합을 검사하고, 불확실한 경우 근거 발췌 또는 추가 확인으로 전환.

### 04. Access Control & Restoration

- 계정·팀·직책별 문서 접근 권한을 검색 이전에 적용.
- 개인정보 유형별 **FULL / PARTIAL / NONE** 복원 정책 및 복원 감사 로그.
- 답변의 인물 귀속 검증과 관련 문서의 복원 경로를 분리한 설계.

| 복원 정책 | 이름 | 전화번호 |
| --- | --- | --- |
| FULL | 홍길동 | 010-1234-5678 |
| PARTIAL | 홍\*동 | 010-\*\*\*\*-5678 |
| NONE | 인물 토큰 | 전화번호 토큰 |

<sub>설명용 가상 값. 주민등록번호·계좌번호·카드번호는 일부 복원까지만 허용합니다. 최신 복원 분리 패치의 전체 계정 회귀 검증은 진행 중입니다.</sub>

## Evaluation

### PII Detection

| Dataset | Documents | Strict F1 | Mask Char Recall |
| --- | ---: | ---: | ---: |
| A187 | 187 | **99.67%** | 100.00% |
| B171 | 171 | 97.95% | 100.00% |
| Hard403 | 403 | 90.86% | 99.19% |

<sub>V7 one-pass + core postal join / semantic guard 개발 평가. Mask Char Recall은 정답 개인정보 문자에 대한 보호 범위 커버리지입니다.</sub>

### Entity Resolution & Relation Extraction

| 평가 항목 | Precision | Recall | F1 |
| --- | ---: | ---: | ---: |
| 속성 소유 관계 (RE) | 100.00% | 97.20% | 98.58% |
| 문서 간 인물 연결 (ER) | 100.00% | 99.28% | 99.64% |
| 동명이인 내 인물 연결 | 100.00% | 92.05% | **95.86%** |

동명이인 연결 F1 **82.24% → 95.86%**, 오병합 **38 → 0쌍**. A187 개발 평가에서 근거가 불충분한 연결을 유보하여 잘못된 병합을 줄였습니다.

### Retrieval

| 문서 선별 방식 | Precision | Micro Recall | Micro F1 | 평균 반환 문서 |
| --- | ---: | ---: | ---: | ---: |
| Top-5 | 44.77% | 74.06% | 55.81% | 5.00 |
| Top-10 | 29.32% | **96.99%** | 45.03% | 10.00 |
| **V7 가변 선별** | **72.88%** | **96.99%** | **83.23%** | **4.02** |

**Top-10과 동일한 정답 회수 건수(258/266)를 유지하면서 반환 문서를 880 → 354건으로 감소시켰습니다.**

<sub>A187 · 88질의 · MRR 0.9792. 문서 회수 건수 기준이며 실제 LLM 비용 절감률은 아닙니다.</sub>

[상세 평가 조건, TP/FP/FN, V6 기준선 및 Holdout 2 초기 결과 →](docs/V7_EVALUATION.md)

## Tech Stack

| 영역 | 기술 |
| --- | --- |
| PII Detection / RE / ER | Python, PyTorch, Transformers, ModernBERT, Gradient Boosting |
| Retrieval | BGE-M3, Kiwi, BM25, RRF, BGE Cross-Encoder |
| Generation | HyperCLOVA X HCX-007 |
| Database / Security | PostgreSQL, pgvector, HMAC-SHA256, ACL |
| Backend / Frontend | FastAPI, HTML, CSS, JavaScript |
| Infrastructure | Docker, Alembic |

## Repository

```text
AegisRAG/
├── starter/        # 탐지 · 가명처리 · RE/ER · 검색 · 답변 · 복원
├── models/         # 탐지 모델 버전 및 무결성 manifest
├── web/            # 챗봇 및 업무 관리자 UI
├── server_admin/   # 서버 운영 및 데이터 버전 관리
├── migrations/     # DB 스키마 및 마이그레이션
├── tests/          # 테스트
├── eval/           # 평가 도구
├── docs/           # 연구 계획 · 평가 · 재현 가이드
└── server.py       # FastAPI 서비스
```

<details>
<summary>핵심 구현 코드</summary>

| 영역 | 코드 |
| --- | --- |
| 탐지 및 가명처리 | [Detection](starter/v7_context_validated.py) · [Pseudonymizer](starter/s2_pseudonymizer.py) |
| 인물 사전 | [ER Policy](starter/v7_er_final_policy.py) |
| 검색 | [Hybrid Retrieval V3](starter/v7_retrieval_final_v3.py) |
| 답변 검증 | [Evidence Gate](starter/v7_evidence_gate_lab.py) · [Grounded Response](starter/v7_grounded_response.py) |
| 통합 런타임 | [Live Runtime](starter/v7_final_live_smoke.py) · [UI Adapter](starter/v7_final_ui_preview.py) |
| 권한 및 복원 | [Access Control](starter/business_admin.py) · [Restore](starter/restore.py) |
| 문서 적재 및 검토 | [Ingestion](starter/v7_ingestion_stage.py) · [Review](starter/v7_document_review.py) |

</details>

## Development Status

- [x] 개인정보 탐지 · 가명처리 · 인물 사전 초기 구축
- [x] Hybrid Retrieval · 가변 문서 선별 · Evidence Gate
- [x] 기존 합성 문서 기반 로컬 질의응답 및 권한별 복원 시연
- [ ] 관리자 승인 및 인물 사전·검색 인덱스 증분 갱신
- [ ] 멀티턴 조건 누적 및 반복 검색 · 개인정보 우회 조회 검증
- [ ] 신규 데이터 통합 평가 · 전체 권한 회귀 · 팀 서버 통합

현재 실행에는 별도로 준비된 합성 데이터, 모델 접근 권한, 격리 DB 및 인물 사전 스냅샷이 필요합니다. 새 clone만으로 실행되는 범용 설치 환경은 개발 중입니다. 실제 금융 데이터의 운영 안전성을 보증하지 않습니다.

**Documentation** · [실행 및 재현](docs/V7_REPRODUCTION.md) · [상세 평가](docs/V7_EVALUATION.md) · [기존 팀 운영 가이드](docs/TEAM_OPERATIONS_BASELINE.md)

**Versions** · [V7 개발 브랜치](https://github.com/kohjunseo1/AegisRAG/tree/feature/v7-rag-e2e) · [V7 리허설](https://github.com/kohjunseo1/AegisRAG/tree/archive/v7-rehearsal) · [V6 기준선](https://github.com/kohjunseo1/AegisRAG/tree/archive/v6-baseline)

<sub>2026-12-07 · V7 Development Snapshot</sub>
