"""클라우드 구성(서버 3대) 제어: 관리자 프로그램은 loadbalancer 에서 돌고, 챗봇 서버는 SSH 로 제어합니다.

- 챗봇 서버: 각 서버의 systemd 서비스(rag-chat)를 `ssh <사용자>@<내부 IP> sudo systemctl ...` 으로 시작·중지·재시작
- 상태 확인: 내부 IP 의 챗봇 포트로 직접 HTTP 요청 (/api/info, /__node/active)
- 분산기: 이 서버의 Nginx. 트래픽 제외·가중치는 설정 파일을 새로 만들어 `nginx -t` 통과 후 reload
- 요청 기록: Nginx 가 남기는 JSON 줄 기록(ACCESS_LOG)을 모니터링 화면이 읽음
- 키 교체: 챗봇 서버의 .env 중 DATA_VERSION·HMAC_KEY 두 줄만 원격으로 바꿈. 키는 명령줄이 아니라 표준 입력으로 보냄

원격에서 실행하는 명령은 모두 이 파일에 고정된 문자열이고, 사용자 입력은 검증한 내부 주소·사용자 이름뿐입니다.
"""
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

SERVICE = "rag-chat"
NGINX_CONF = "/etc/nginx/sites-available/rag"
NGINX_LINK = "/etc/nginx/sites-enabled/rag"
ACCESS_LOG = "/var/log/nginx/rag_requests.log"
REMOTE_REPO = "privacy-rag-chatbot"          # 챗봇 서버의 홈 폴더 아래 소스 위치
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
ORIGIN_NAME = "http://rag.internal"          # 챗봇 .env 의 BUSINESS_ALLOWED_ORIGINS 와 같은 값


class CloudError(RuntimeError):
    """화면에 그대로 보여 줄 수 있는 오류 (키·비밀번호를 담지 않음)."""


def validate(config, node_ids):
    if config.get("load_balancer") != "nginx":
        raise CloudError("클라우드 구성의 분산기는 nginx 여야 합니다.")
    user = config.get("ssh_user")
    if not isinstance(user, str) or not USER_RE.match(user):
        raise CloudError("SSH 사용자 이름을 확인하세요.")
    nodes = config.get("nodes", {})
    if set(nodes) != set(node_ids):
        raise CloudError("등록된 서버 구성이 올바르지 않습니다.")
    for value in nodes.values():
        if not isinstance(value.get("host"), str) or not HOST_RE.match(value["host"]):
            raise CloudError("챗봇 서버 주소를 확인하세요.")
        if type(value.get("port")) is not int or not 1024 <= value["port"] <= 65535:
            raise CloudError("챗봇 서버 포트를 확인하세요.")
        if type(value.get("enabled")) is not bool or type(value.get("weight")) is not int or not 0 <= value["weight"] <= 100:
            raise CloudError("서버 가중치 설정을 확인하세요.")
    return config


def _run(args, *, input_text=None, timeout=30):
    try:
        return subprocess.run(args, input=input_text, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CloudError("원격 명령이 제한 시간 안에 끝나지 않았습니다.") from None
    except OSError:
        raise CloudError("명령을 실행하지 못했습니다 (ssh·sudo 설치와 권한을 확인하세요).") from None


def ssh(config, node, remote, *, input_text=None, timeout=30):
    cfg = config["nodes"][node]
    return _run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new",
                 f"{config['ssh_user']}@{cfg['host']}", *remote], input_text=input_text, timeout=timeout)


def service(config, node, action):
    if action not in ("start", "stop", "restart"):
        raise CloudError("허용되지 않은 작업입니다.")
    done = ssh(config, node, ["sudo", "-n", "systemctl", action, SERVICE], timeout=60)
    if done.returncode:
        raise CloudError(f"{node} 서비스 {action} 명령이 실패했습니다: " + _last(done))


def check_node(config, node):
    """SSH 접속과 서비스 등록 여부를 확인합니다 (설정할 때 한 번)."""
    done = ssh(config, node, ["systemctl", "is-enabled", SERVICE], timeout=20)
    if done.returncode:
        raise CloudError(f"{node}({config['nodes'][node]['host']}) 에 SSH 로 접속하지 못했거나 {SERVICE} 서비스가 없습니다: " + _last(done))


def base_url(config, node):
    cfg = config["nodes"][node]
    return f"http://{cfg['host']}:{cfg['port']}"


def _last(done):
    lines = [l for l in (done.stderr or done.stdout or "").splitlines() if l.strip()]
    return lines[-1][:200] if lines else f"종료 코드 {done.returncode}"


# ------------------------------------------------------------------ Nginx
def render_nginx(config):
    servers = []
    for node, cfg in sorted(config["nodes"].items()):
        on = cfg["enabled"] and cfg["weight"] > 0
        servers.append(f"    server {cfg['host']}:{cfg['port']} weight={max(cfg['weight'], 1)}{'' if on else ' down'};  # {node}")
    return f"""# 서버 관리자가 만든 파일입니다. 직접 고치지 말고 관리자 화면(트래픽 제외·가중치)에서 바꾸세요.
log_format rag_json escape=json '{{"t":$msec,"up":"$upstream_addr","version":"$upstream_http_x_rag_data_version","uri":"$uri","method":"$request_method","status":$status,"rt":$request_time}}';

upstream rag_chat {{
{chr(10).join(servers)}
}}

server {{
    listen 80 default_server;
    server_name _;
    client_max_body_size 20m;
    access_log {ACCESS_LOG} rag_json;

    location /__node/ {{
        return 404;
    }}

    location / {{
        set $rag_origin $http_origin;
        if ($http_origin = "http://$http_host") {{
            set $rag_origin "{ORIGIN_NAME}";
        }}
        proxy_pass http://rag_chat;
        add_header X-Upstream $upstream_addr always;
        proxy_set_header Origin $rag_origin;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
        proxy_next_upstream error timeout http_502 http_503;
    }}
}}
"""


def apply_nginx(config):
    """새 설정을 쓰고 문법 검사 후 reload. 검사에 실패하면 이전 파일로 되돌립니다."""
    if all(not (c["enabled"] and c["weight"] > 0) for c in config["nodes"].values()):
        raise CloudError("모든 서버를 제외하는 설정은 적용하지 않았습니다.")
    text = render_nginx(config)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".conf", delete=False) as handle:
        handle.write(text)
        new = handle.name
    old = Path(tempfile.gettempdir()) / "rag-nginx-previous.conf"
    try:
        had_old = _run(["sudo", "-n", "cp", NGINX_CONF, str(old)]).returncode == 0
        for args in (["sudo", "-n", "install", "-m", "644", new, NGINX_CONF],
                     ["sudo", "-n", "ln", "-sf", NGINX_CONF, NGINX_LINK],
                     ["sudo", "-n", "rm", "-f", "/etc/nginx/sites-enabled/default"]):
            done = _run(args)
            if done.returncode:
                raise CloudError("Nginx 설정 파일을 쓰지 못했습니다: " + _last(done))
        test = _run(["sudo", "-n", "nginx", "-t"])
        if test.returncode:
            if had_old:
                _run(["sudo", "-n", "install", "-m", "644", str(old), NGINX_CONF])
            raise CloudError("새 Nginx 설정이 검사를 통과하지 못해 이전 설정으로 되돌렸습니다: " + _last(test))
        done = _run(["sudo", "-n", "systemctl", "reload", "nginx"])
        if done.returncode:
            raise CloudError("Nginx 를 다시 읽지 못했습니다: " + _last(done))
    finally:
        Path(new).unlink(missing_ok=True)


def nginx_running():
    return _run(["systemctl", "is-active", "--quiet", "nginx"], timeout=5).returncode == 0


def nginx(action):
    if action not in ("start", "stop", "restart", "reload"):
        raise CloudError("허용되지 않은 작업입니다.")
    done = _run(["sudo", "-n", "systemctl", action, "nginx"], timeout=30)
    if done.returncode:
        raise CloudError(f"Nginx {action} 명령이 실패했습니다: " + _last(done))


# ------------------------------------------------------------------ 요청 기록
def records(config, since, path=ACCESS_LOG):
    """Nginx JSON 기록을 분산기 기록(proxy.record)과 같은 모양으로 바꿉니다."""
    from .proxy import kind_of
    by_addr = {f"{c['host']}:{c['port']}": n for n, c in config["nodes"].items()}
    out = []
    for name in (path + ".1", path):
        p = Path(name)
        if not p.exists():
            continue
        try:
            handle = p.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                try:
                    item = json.loads(line)
                    t = float(item["t"])
                except (ValueError, KeyError, TypeError):
                    continue
                if t < since:
                    continue
                last = (item.get("up") or "").split(",")[-1].strip()
                out.append({"t": round(t, 3), "node": by_addr.get(last), "version": item.get("version") or None,
                            "kind": kind_of((item.get("uri") or "/").lstrip("/")), "method": item.get("method"),
                            "status": int(item.get("status") or 0), "ms": round(float(item.get("rt") or 0) * 1000)})
    return out


# ------------------------------------------------------------------ 챗봇 서버 .env (키 교체)
ENV_KEYS = ("DATA_VERSION", "HMAC_KEY")


def set_remote_env(config, node, updates):
    """챗봇 서버 .env 의 DATA_VERSION·HMAC_KEY 만 바꿉니다. 값은 표준 입력(JSON)으로만 보냅니다."""
    if not updates or set(updates) - set(ENV_KEYS):
        raise CloudError("바꿀 수 있는 항목은 DATA_VERSION·HMAC_KEY 뿐입니다.")
    done = ssh(config, node, ["cd", REMOTE_REPO, "&&", ".venv/bin/python", "-B", "-m", "server_admin.remote_env"],
               input_text=json.dumps(updates), timeout=30)
    if done.returncode or "OK" not in done.stdout:
        raise CloudError(f"{node} 의 설정 파일을 바꾸지 못했습니다: " + _last(done))


def wait(predicate, seconds, step=1.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False
