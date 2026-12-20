"""터미널 칸 E2E — 실제 uvicorn + 실제 PTY. claude 만 가짜(`session_dashboard.fake_term`: attach = raw 에코, --bg = id 찍기).

보안 (tasks/askp4.md): 토큰 없음 / 틀린 토큰 / 외부 Origin / Origin 없음 / 바꾼 Host / 0.0.0.0 Host / 다른 인터페이스 → 전부 거부, 정상 1건 통과.
"""
from __future__ import annotations

import json
import os
import re
import socket
import time

import httpx
import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from session_dashboard import create_app
from session_dashboard.term import TermManager, parse_launch, valid_id, valid_name
from conftest import serve


@pytest.fixture
def fake_env(monkeypatch):
    monkeypatch.setenv("ASKP_FAKE", "1")


def make(data_dir, **kw):
    return create_app(data_dir, replay=0, **kw)


def token_of(base: str) -> str:
    m = re.search(r'name="askp-term-token" content="([^"]+)"', httpx.get(base + "/").text)
    assert m, "화면에 토큰 자리가 없음"
    return m.group(1)


def attachable(base: str, task: str = "bazaar") -> list[dict]:
    tree = httpx.get(f"{base}/api/tasks/{task}").json()["tree"]
    return [n for n in tree if n["attach"]["ok"]]


def raw_upgrade(port: int, path: str, headers: dict[str, str], host_ip: str = "127.0.0.1") -> int:
    """손으로 쓴 업그레이드 요청 → 응답 상태 코드 (101 = 붙음)."""
    lines = [f"GET {path} HTTP/1.1", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version: 13"]
    lines += [f"{k}: {v}" for k, v in headers.items()]
    with socket.create_connection((host_ip, port), timeout=5) as s:
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = s.recv(4096).decode("latin-1")
    return int(head.split(" ", 2)[1])


def read_until(ws, needle: str, timeout: float = 8.0) -> str:
    buf, end = "", time.time() + timeout
    while time.time() < end:
        try:
            m = ws.recv(timeout=max(0.05, end - time.time()))
        except TimeoutError:
            break
        buf += m.decode("utf-8", "replace") if isinstance(m, bytes) else "\n" + m + "\n"
        if needle in buf:
            return buf
    raise AssertionError(f"'{needle}' 가 안 옴: {buf[-400:]!r}")


def ws_url(base: str, tok: str, bg_id: str, cols=100, rows=30) -> str:
    return f"{base.replace('http', 'ws')}/api/term/ws?t={tok}&id={bg_id}&cols={cols}&rows={rows}"


def other_interface_ip() -> str | None:
    """루프백이 아닌 이 기계 주소 (패킷은 안 보냄 — UDP connect 는 경로만 고른다)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        except OSError:
            return None
    return None if ip.startswith("127.") else ip


def test_validators():
    assert valid_id("0d725a17") and not valid_id("0D725A17") and not valid_id("0d725a1") and not valid_id("0d725a17;ls")
    assert valid_name("askp4-term") and valid_name("바자르_2") and valid_name("a.b")
    for bad in ("", "a b", "-x", "--model", "$(rm -rf ~)", "a`b`", "x" * 41, "a\nb", None, 3):
        assert not valid_name(bad), bad
    real = "backgrounded · 7ebfdd64 · askp4-probe (idle — send a prompt to start)\n  claude attach 7ebfdd64    open in this terminal"
    assert parse_launch(real) == "7ebfdd64" and parse_launch("Workspace not trusted.") is None


def test_ws_security(data_dir, fake_env):
    app = make(data_dir)
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        tok = token_of(base)
        # 토큰은 화면 HTML 에만 — 다른 API 응답에 안 나간다
        for p in ("/api/health", "/api/monitor/health", "/api/term", "/api/tasks", "/api/tasks/bazaar", "/api/threads", "/api/sessions"):
            assert tok not in httpx.get(base + p).text, p
        bg = attachable(base)[0]["attach"]["id"]
        good = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}
        path = f"/api/term/ws?t={tok}&id={bg}"
        cases = {
            "토큰 없음": (f"/api/term/ws?id={bg}", good),
            "틀린 토큰": (f"/api/term/ws?t={'x' * len(tok)}&id={bg}", good),
            "토큰 한 글자 다름": (f"/api/term/ws?t={tok[:-1]}{'A' if tok[-1] != 'A' else 'B'}&id={bg}", good),
            "외부 Origin": (path, {**good, "Origin": "https://evil.example"}),
            "Origin null": (path, {**good, "Origin": "null"}),
            "다른 포트 Origin": (path, {**good, "Origin": f"http://127.0.0.1:{port + 1}"}),
            "Origin 없음": (path, {"Host": good["Host"]}),
            "바꾼 Host": (path, {**good, "Host": f"evil.example:{port}"}),
            "0.0.0.0 Host": (path, {**good, "Host": f"0.0.0.0:{port}"}),
            "다른 포트 Host": (path, {**good, "Host": f"127.0.0.1:{port + 1}"}),
            "id 모양 틀림": (f"/api/term/ws?t={tok}&id=../../x", good),
            "id 에 명령": (f"/api/term/ws?t={tok}&id=0d725a17%20--help", good),
        }
        for name, (p, h) in cases.items():
            assert raw_upgrade(port, p, h) == 403, name
        assert app.state.term.status()["live"] == 0, "거부된 요청이 PTY 를 열었다"
        assert raw_upgrade(port, path, good) == 101                 # 정상 1건
        # 다른 인터페이스: 127.0.0.1 에만 묶여 있어 연결 자체가 안 된다
        ip = other_interface_ip()
        if ip:
            with pytest.raises(OSError):
                raw_upgrade(port, path, good, host_ip=ip)
        with pytest.raises(OSError):
            socket.create_connection(("::1", port), timeout=2)          # IPv6 루프백에도 안 열림
        # 0.0.0.0 으로 접속 (리눅스는 로컬로 보냄 — '0.0.0.0 day'): 브라우저가 싣는 Host·Origin 이 0.0.0.0 이라 거부
        try:
            st = raw_upgrade(port, path, {"Host": f"0.0.0.0:{port}", "Origin": f"http://0.0.0.0:{port}"}, host_ip="0.0.0.0")
        except OSError:
            st = "refused"
        assert st in (403, "refused"), st
        # 새 세션 POST: 토큰 헤더 없음·틀림 403, 다른 출처 403, json 아님 415
        url = base + "/api/term/new"
        body = {"task": "bazaar", "name": "bz-new"}
        assert httpx.post(url, json=body).status_code == 403
        assert httpx.post(url, json=body, headers={"x-askp-term-token": "nope"}).status_code == 403
        assert httpx.post(url, json=body, headers={"x-askp-term-token": tok, "Origin": "https://evil.example"}).status_code == 403
        assert httpx.post(url, content=json.dumps(body), headers={"x-askp-term-token": tok, "Content-Type": "text/plain"}).status_code == 415
        assert "bz-new" not in (app.state.monitor.task_path("bazaar").read_text(encoding="utf-8"))


def test_attach_io_resize_limit_and_cleanup(data_dir, fake_env):
    app = make(data_dir)
    term = app.state.term
    pids = []
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        origin = f"http://127.0.0.1:{port}"
        tok = token_of(base)
        nodes = attachable(base)
        assert {n["name"] for n in nodes} >= {"bazaar-sim", "bazaar-datasync"}
        tree = httpx.get(f"{base}/api/tasks/bazaar").json()["tree"]
        locked = {n["kind"]: n["attach"]["why"] for n in tree if not n["attach"]["ok"]}
        assert locked.get("coordinator") == "interactive" and locked.get("subagent") == "subagent"
        bg = nodes[0]["attach"]["id"]
        with connect(ws_url(base, tok, bg), origin=origin) as ws:
            assert "창 100×30" in read_until(ws, "/exit 끝")          # 처음 창 크기가 PTY 에 들어감
            ws.send(json.dumps({"t": "in", "d": "안녕 hello\r"}))
            read_until(ws, "받음: 안녕 hello")
            ws.send("한글 조합 끝\r".encode())                      # 바이너리 입력도 같은 길
            read_until(ws, "받음: 한글 조합 끝")
            ws.send(json.dumps({"t": "resize", "cols": 132, "rows": 41}))
            read_until(ws, "[크기 132×41]")
            ws.send(json.dumps({"t": "resize", "cols": 99999, "rows": -5}))   # 범위 밖은 잘라서
            read_until(ws, "[크기 500×2]")
            ws.send("not json {")                                        # 깨진 제어 글은 무시
            pids += [p.proc.pid for p in term.live]
            ws.send(json.dumps({"t": "in", "d": "/exit\r"}))
            out = read_until(ws, '"t": "exit"')
            assert '"code": 0' in out
        # 같은 세션에 두 번 / 상한 4
        conns = [connect(ws_url(base, tok, bg), origin=origin) for _ in range(4)]
        for c in conns:
            read_until(c, "가짜 claude attach")
        pids += [p.proc.pid for p in term.live]
        assert term.status()["live"] == 4
        with connect(ws_url(base, tok, bg), origin=origin) as fifth:
            assert '"status": 429' in read_until(fifth, "429")
        # 탭 닫기 = 소켓 끊기 → attach 프로세스만 정리
        for c in conns:
            c.close()
        end = time.time() + 6
        while term.status()["live"] and time.time() < end:
            time.sleep(0.05)
        assert term.status()["live"] == 0
        # 총보에 있지만 붙을 수 없는 id / 총보에 없는 id
        with connect(ws_url(base, tok, "deadbeef"), origin=origin) as ws:
            assert '"status": 403' in read_until(ws, "403")
        # 서버 종료 때 열린 터미널도 정리된다
        live = connect(ws_url(base, tok, bg), origin=origin)
        read_until(live, "가짜 claude attach")
        pids += [p.proc.pid for p in term.live]
    time.sleep(0.3)
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)                     # 좀비도 남지 않는다 (wait 로 거둠)


def test_new_session_shows_in_score(data_dir, fake_env):
    app = make(data_dir)
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        tok = token_of(base)
        h = {"x-askp-term-token": tok}
        url = base + "/api/term/new"
        assert httpx.post(url, json={"task": "bazaar", "name": "a b"}, headers=h).status_code == 400
        assert httpx.post(url, json={"task": "bazaar", "name": "--model"}, headers=h).status_code == 400
        assert httpx.post(url, json={"task": "없는-task", "name": "bz-x"}, headers=h).status_code == 404
        assert httpx.post(url, json={"task": "../bazaar", "name": "bz-x"}, headers=h).status_code == 404
        assert httpx.post(url, json={"task": "bazaar", "name": "bazaar-sim"}, headers=h).status_code == 409
        r = httpx.post(url, json={"task": "bazaar", "name": "bz-term"}, headers=h, timeout=30)
        assert r.status_code == 201, r.text
        new_id = r.json()["id"]
        assert valid_id(new_id)
        text = app.state.monitor.task_path("bazaar").read_text(encoding="utf-8")
        assert f"띄움 `bz-term` (id {new_id}) — 터미널" in text
        assert text.index("## 세션") < text.index("bz-term")
        end = time.time() + 8
        node = None
        while time.time() < end and not node:
            node = next((n for n in httpx.get(f"{base}/api/tasks/bazaar").json()["tree"] if n["name"] == "bz-term"), None)
            time.sleep(0.1)
        assert node and node["attach"] == {"ok": True, "id": new_id, "why": None}
        assert httpx.post(url, json={"task": "bazaar", "name": "bz-term"}, headers=h).status_code == 409   # 같은 요청 2회
        with connect(ws_url(base, tok, new_id), origin=f"http://127.0.0.1:{port}") as ws:
            read_until(ws, f"가짜 claude attach {new_id}")


def test_claude_missing_locks_terminal(data_dir, fake_env):
    term = TermManager(None, data_dir, reason="claude 명령이 없습니다 — 설치하세요")
    app = make(data_dir, term=term)
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        st = httpx.get(base + "/api/term").json()
        assert st["ok"] is False and "설치" in st["reason"]
        assert httpx.get(base + "/api/monitor/health").json()["term"]["ok"] is False
        bg = attachable(base)[0]["attach"]["id"]
        with connect(ws_url(base, token_of(base), bg), origin=f"http://127.0.0.1:{port}") as ws:
            assert '"status": 503' in read_until(ws, "503")
        r = httpx.post(base + "/api/term/new", json={"task": "bazaar", "name": "bz-y"}, headers={"x-askp-term-token": token_of(base)})
        assert r.status_code == 503


def test_deliver_while_terminal_attached(data_dir, fake_env):
    """화면 터미널 칸이 붙어 있어도 카드 답이 그 연결로 들어간다 (12-20: 예전엔 거절 → 같은 질문이 다시 뜸)."""
    app = make(data_dir)
    term = app.state.term
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        tok = token_of(base)
        bg = attachable(base)[0]["attach"]["id"]
        with connect(ws_url(base, tok, bg), origin=f"http://127.0.0.1:{port}") as ws:
            read_until(ws, "/exit 끝")
            assert term.attached(bg)
            r = term.deliver(bg, ["카드 답 hello".encode(), b"\r"])
            assert r["ok"], r
            read_until(ws, "받음: 카드 답 hello")
            assert len(term.live) == 1                      # 새 연결을 열지 않았다
            ws.send(json.dumps({"t": "in", "d": "/exit\r"}))
