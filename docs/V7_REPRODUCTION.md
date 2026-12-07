# V7 실행 및 재현 가이드

**현재 공개 버전은 로컬 합성 A187 통합 프로토타입입니다.** 범용 신규 설치 및 운영 배포 가이드가 아닙니다. 기존 팀 설치/운영 설명은 [SETUP.md](../SETUP.md)와 [팀 운영 원본](TEAM_OPERATIONS_BASELINE.md)에 있습니다. 그 문서의 구버전 명령과 아래 V7 실행 모드를 혼용하지 마세요.

## 요구 조건

- 기존 격리 개발 폴더 이름 `privacy-rag-e2e` (현재 런타임 guard에 의해 요구됨).
- 기존 V7 Python 환경과 설치된 PyTorch, Transformers, Kiwi, FastAPI, PostgreSQL client 등. 팀의 requirements.txt와 SETUP.md는 기존 설치 자료이며 새 clone에서 V7까지 자동 설치되는 것을 확인하지 않았습니다.
- 격리 PostgreSQL/pgvector DB: 127.0.0.1:5545, DB `aegisrag_v7_e2e`, 데이터 버전 v1, 임베딩 차원 1024, migration 0008. 현재 로컬 데이터 버전은 BUILDING입니다.
- 기존 READY 185문서와 일치하는 해시·청크·Vault 매핑 및 인물 사전 스냅샷.
- `models/v7_model_release.json`의 모델 revision 및 SHA256 검증. 접근 권한이 있는 환경에서 모델을 준비해야 합니다.
- 원본 합성 문서, 평가 파일, private audit 스냅샷, 모델 가중치, 비밀 설정은 별도 준비합니다. 새로 clone한 사용자에게 해당 파일과 모델 접근이 자동 제공되지 않습니다.

현재 코드가 사용하는 데이터 경로 (기존 개발 환경):
```text
~/AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl
~/aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json
~/aegis_private_audit/e2e_runtime/embedding_cache/
~/aegis_private_audit/business-admin-v7/
```

위 데이터와 DB를 다른 경로/다른 코퍼스로 대체하는 범용화는 후속 개발 항목입니다. 원본 파일을 추정하거나 임의로 변경하여 guard를 우회하지 않습니다. `AEGIS_V7_FINAL_SEND_SYNTHETIC`은 합성 근거의 실제 외부 HCX 호출을 켜는 옵션입니다. 실제 고객 정보에 대한 외부 전송 승인으로 간주할 수 없습니다.

## 기존 준비된 환경에서의 점검

```bash
cd ~/projects/privacy-rag-e2e
conda activate aegisrag-retrieval

export SERVER_ADMIN_STATE_DIR="$HOME/aegis_private_audit/business-admin-v7"

python -m starter.v7_final_ui_preview --self-test
python -m starter.v7_final_live_smoke --self-test
```

이는 제한적인 회귀 테스트 명령이며 전체 E2E가 통과했다는 의미가 아닙니다. 기존 DB와 스냅샷이 준비된 경우에만 다음 실행을 진행합니다.

## 로컬 챗봇 실행

```bash
AEGIS_V7_SYNTHETIC_UI=1 \
AEGIS_V7_FINAL_UI=1 \
AEGIS_V7_ADMIN_PREVIEW=1 \
AEGIS_V7_FINAL_SEND_SYNTHETIC=1 \
AEGIS_V7_SYNTHETIC_RESTORE=1 \
AEGIS_V7_AUTO_REVIEW=0 \
AEGIS_V7_THREADS=4 \
python -m uvicorn server:app --host 127.0.0.1 --port 8000
```

HCX 호출은 설정된 API 접근 권한과 모델을 요구합니다. 외부 호출 없이 검사할 때는 `AEGIS_V7_FINAL_SEND_SYNTHETIC=0`을 사용합니다. 관리자 전체 접근은 합성 테스트 전용 플래그입니다. 기존 로컬 계정으로 /login에 로그인합니다. 임의의 기본 비밀번호를 공개하지 않습니다.

`tools/run_v7_e2e.sh`는 이전 프리뷰용 스크립트이므로 현재 최종 UI 실행 명령 대신 사용하지 않습니다. 현재 코드에서는 FINAL_UI 승인 쓰기를 제한하며, READY 집합/스냅샷이 변하면 런타임이 중단됩니다.

## 검증 대상

- 접근 권한: OWN/TEAM/NONE, 직접 API 요청, 타 계정/타 문서 접근 차단.
- 복원 정책: FULL/PARTIAL/NONE 및 민감 번호 유형 상한, 답변/문서 독립 표시, 권한 변경 후 기록 접근.
- 문서 적재: 승인 이전 검색 제외, 중복·충돌·실패 롤백, 승인 이후 인물 사전 및 검색 갱신.
- 멀티턴: 현재의 제한적 이름 보완·후속 질의와 향후 반복 검색을 구분.
- 데이터 버전 전환: 키·인덱스·매핑 버전 일치, 서버 재기동/복구 및 세션 일관성.

## 보안 및 공개 범위

데이터와 모델 및 비밀 파일을 새로 커밋하지 않습니다. Gitignore는 기존에 추적된 파일을 자동 제거하지 않습니다. 공개 전 전체 이력의 비밀 스캔·라이선스 점검은 별도 수행해야 합니다. V7은 현재 실제 금융 데이터의 안전성이나 운영 준비 완료를 보증하지 않습니다.

## 개발 이력

기존 V6와 V7 리허설은 각각 archive 브랜치에 보존됩니다. main은 V7 현재 스냅샷을 공개하는 브랜치이며 실험·개선은 feature/v7-rag-e2e에서 계속합니다. 원본 팀 저장소에 대한 배포·병합은 별도 검증 및 팀 합의 대상입니다.
