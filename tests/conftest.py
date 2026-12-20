"""E2E 도구: 실제 uvicorn 을 임의 포트로 띄우고 HTTP·SSE 로 부른다. 모델(claude·vLLM)만 가짜."""
from __future__ import annotations

import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def serve(app):
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        th.join(5)


class Events:
    """SSE 를 백그라운드로 읽어 모은다."""

    def __init__(self, base: str) -> None:
        self.items: list[tuple[str, dict]] = []
        self._stop = False
        self._ready = threading.Event()
        self.th = threading.Thread(target=self._run, args=(base,), daemon=True)
        self.th.start()
        assert self._ready.wait(5), "SSE 연결 안 됨"

    def _run(self, base: str) -> None:
        with httpx.stream("GET", base + "/api/events", timeout=None) as r:
            name = None
            for line in r.iter_lines():
                if line.startswith(": connected"):
                    self._ready.set()
                if self._stop:
                    return
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    self.items.append((name, json.loads(line[5:])))

    def of(self, name: str) -> list[dict]:
        return [d for n, d in list(self.items) if n == name]

    def wait(self, pred, timeout: float = 10.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if pred(self):
                return
            time.sleep(0.02)
        raise AssertionError(f"기다린 이벤트가 안 옴: {[n for n, _ in self.items][-20:]}")

    def close(self) -> None:
        self._stop = True


def wait_status(base: str, tid: str, statuses: set[str], timeout: float = 10.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        t = httpx.get(f"{base}/api/threads/{tid}").json()
        if t["thread"]["status"] in statuses:
            return t
        time.sleep(0.03)
    raise AssertionError(f"상태가 {statuses} 가 안 됨: {t['thread']['status']}")


STUB_CALLS: list[str] = []     # 막이 `claude` 가 받은 인자 (시험 전체) — 끝에 요약으로 찍는다


@pytest.fixture(autouse=True)
def no_real_claude(tmp_path, monkeypatch):
    """진짜 `claude` 를 실행하지 않게 PATH 맨 앞에 막이를 둔다. 진짜 claude 는 실행마다 /mnt/c 의 reg.exe 를 띄워
    C: 끊김을 부를 수 있다 (12-13). 가짜 모드가 아닌 create_app 은 켤 때 `claude --version`(cli_version)을 부르므로 이게 없으면
    시험마다 진짜 claude 가 돌았다. 자기 가짜 claude 를 쓰는 시험(fake_claude 등)은 그 뒤에 PATH 앞에 다시 끼우니 그쪽이 이긴다."""
    import os
    import stat
    import sys
    d = tmp_path / "_stub_bin"
    d.mkdir()
    log = tmp_path / "_stub_claude.log"
    exe = d / "claude"
    exe.write_text(f"#!{sys.executable}\nimport sys\nopen({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                   "a = sys.argv[1:]\n"
                   "if a == ['--version']: print('0.0.0 (시험 막이)'); sys.exit(0)\n"
                   "if a[:2] == ['agents', '--json']: print('[]'); sys.exit(0)\n"
                   "sys.exit(1)\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    yield
    if log.exists():
        STUB_CALLS.extend(log.read_text().splitlines())


def pytest_terminal_summary(terminalreporter):
    from collections import Counter
    terminalreporter.write_line(f"시험 막이 claude 호출: {len(STUB_CALLS)}회 {dict(Counter(STUB_CALLS))} (진짜 claude 0회)")


@pytest.fixture(autouse=True)
def no_real_records(tmp_path, monkeypatch):
    """모니터가 진짜 task·세션 기록을 읽지 않게 (빈 폴더). 모니터 시험은 create_app 에 직접 넘긴다."""
    (tmp_path / "_tasks").mkdir()
    (tmp_path / "_projects").mkdir()
    monkeypatch.setenv("ASKP_TASKS_DIR", str(tmp_path / "_tasks"))
    monkeypatch.setenv("ASKP_PROJECTS_DIR", str(tmp_path / "_projects"))


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"
