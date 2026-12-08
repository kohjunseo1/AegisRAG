"""챗봇 서버에서 실행: 표준 입력의 JSON 으로 .env 의 DATA_VERSION·HMAC_KEY 만 바꿉니다 (서버 관리자의 키 교체용).

- 키는 명령줄 인자로 받지 않아 프로세스 목록·셸 기록에 남지 않습니다.
- 바꾸기 전 .env 를 비공개 폴더(env_backups)에 보관합니다.
"""
import json
import re
import shutil
import sys
from datetime import datetime

from .security import REPO, prepare_private_dir, state_dir

PATTERNS = {"DATA_VERSION": re.compile(r"^v[1-9][0-9]{0,2}$"), "HMAC_KEY": re.compile(r"^[A-Za-z0-9._~+/=-]{32,200}$")}


def main():
    try:
        updates = json.loads(sys.stdin.read(4096))
    except ValueError:
        raise SystemExit("입력 형식이 올바르지 않습니다.")
    if not isinstance(updates, dict) or not updates or set(updates) - set(PATTERNS):
        raise SystemExit("바꿀 수 있는 항목은 DATA_VERSION·HMAC_KEY 뿐입니다.")
    for name, value in updates.items():
        if not isinstance(value, str) or not PATTERNS[name].match(value):
            raise SystemExit(f"{name} 값 형식이 올바르지 않습니다.")
    from .data_versions import rewrite_env
    path = REPO / ".env"
    prepare_private_dir()
    backup = state_dir() / "env_backups"
    backup.mkdir(exist_ok=True)
    shutil.copy2(path, backup / f".env.{datetime.now():%Y%m%d_%H%M%S}")
    rewrite_env(path, updates)
    path.chmod(0o600)
    print("OK")


if __name__ == "__main__":
    main()
