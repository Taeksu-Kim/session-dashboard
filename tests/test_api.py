"""제품 API E2E — 가짜 실행기(FakeBackend) 주입. task 파일 'E2E 꼭 넣을 것' 전부."""
from __future__ import annotations

import time

import httpx

from session_dashboard import Service, create_app
from session_dashboard.backends import FakeBackend
from conftest import Events, serve, wait_status


def fakes(**kw):
    return {"claude": FakeBackend("claude", **kw), "local": FakeBackend("local", **kw)}


def post(base, **body):
    return httpx.post(base + "/api/threads", json=body)


def test_three_at_once_done_in_finish_order(data_dir):
    b = fakes(delay=0.02)
    with serve(create_app(data_dir, backends=b, sessions=lambda: [])) as base:
        ev = Events(base)
        t0 = time.time()
        ids = [post(base, question=q).json()["id"] for q in ("느림 [n=240]", "중간 [n=140]", "빠름 [n=60]")]
        assert time.time() - t0 < 1.0, "질문을 던지는 데 막힘이 있으면 안 된다"
        ev.wait(lambda e: len(e.of("done")) == 3)
        assert [ids.index(d["thread_id"]) for d in ev.of("done")] == [2, 1, 0]
        # 세 답이 동시에 흘렀다: 첫 done 전에 셋 다 delta 가 있었다
        first_done = next(i for i, (n, _) in enumerate(ev.items) if n == "done")
        assert {d["thread_id"] for n, d in ev.items[:first_done] if n == "delta"} == set(ids)
        for tid in ids:
            t = httpx.get(f"{base}/api/threads/{tid}").json()
            assert t["thread"]["status"] == "idle"
            joined = "".join(d["text"] for d in ev.of("delta") if d["thread_id"] == tid)
            assert t["messages"][1]["text"] == joined and t["messages"][1]["status"] == "done"
        lst = httpx.get(base + "/api/threads").json()
        assert [x["id"] for x in lst] == ids, "최근에 끝난 것 먼저 (느림이 마지막에 끝남)"
        assert all(x["last"]["role"] == "assistant" and x["origin"] == "screen" for x in lst)
        ev.close()


def test_same_question_twice_two_threads(data_dir):
    with serve(create_app(data_dir, backends=fakes(delay=0.01), sessions=lambda: [])) as base:
        a = post(base, question="같은 질문 [n=20]").json()
        b = post(base, question="같은 질문 [n=20]").json()
        assert a["id"] != b["id"]
        for t in (a, b):
            wait_status(base, t["id"], {"idle"})
        assert len(httpx.get(base + "/api/threads").json()) == 2


def test_follow_up_conflict_then_history(data_dir):
    b = fakes(delay=0.02)
    with serve(create_app(data_dir, backends=b, sessions=lambda: [])) as base:
        t = post(base, question="첫 질문 [n=120]", origin="api").json()
        r = httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "이어서"})
        assert r.status_code == 409
        wait_status(base, t["id"], {"idle"})
        assert httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "  "}).status_code == 400
        r = httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "두 번째 [n=80]"})
        assert r.status_code == 202 and r.json()["message_id"]
        got = wait_status(base, t["id"], {"idle"})
        assert [m["role"] for m in got["messages"]] == ["user", "assistant", "user", "assistant"]
        assert got["messages"][3]["id"] == r.json()["message_id"]
        assert "앞 질문 1개 기억" in got["messages"][3]["text"]
        turn2 = b["claude"].turns[1]
        assert turn2.claude_session_id == got["thread"]["claude_session_id"] is not None   # 이어 묻기 = --resume
        assert got["thread"]["origin"] == "api"


def test_cancel(data_dir):
    with serve(create_app(data_dir, backends=fakes(delay=0.05), sessions=lambda: [])) as base:
        ev = Events(base)
        t = post(base, question="긴 답 [n=2000]").json()
        ev.wait(lambda e: len(e.of("delta")) >= 3)
        assert httpx.post(f"{base}/api/threads/{t['id']}/cancel", json={}).json() == {"ok": True}
        got = wait_status(base, t["id"], {"cancelled"})
        assert got["messages"][1]["status"] == "cancelled" and got["messages"][1]["text"]
        assert httpx.post(f"{base}/api/threads/{t['id']}/cancel", json={}).json() == {"ok": False}
        assert not ev.of("done")
        # 취소한 대화에도 이어 물을 수 있다
        assert httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "다시 [n=10]"}).status_code == 202
        wait_status(base, t["id"], {"idle"})
        ev.close()


def test_restart_marks_error_and_resume_works(data_dir):
    # 1) 프로세스가 죽은 것처럼: 서비스만 열어 실행을 걸고 정리 없이 버린다 (종료 처리 안 거침)
    b1 = fakes(delay=5)
    svc = Service(data_dir, b1)
    t = svc.create_thread("재시작 중에 끊길 질문 [n=400]")
    end = time.time() + 5   # session 이벤트(가짜는 즉시)가 기록될 때까지 — 고정 0.3초는 부하가 걸리면 모자람
    while not svc.get_thread(t["id"])["thread"]["claude_session_id"] and time.time() < end:
        time.sleep(0.02)
    sid = svc.get_thread(t["id"])["thread"]["claude_session_id"]
    assert sid
    b2 = fakes(delay=0.01)
    with serve(create_app(data_dir, backends=b2, sessions=lambda: [])) as base:
        got = httpx.get(f"{base}/api/threads/{t['id']}").json()
        assert got["thread"]["status"] == "idle"
        assert got["messages"][1]["status"] == "error" and got["messages"][1]["error"] == "서버 재시작으로 중단"
        assert got["messages"][1]["ended_at"], "끊긴 답도 끝 시각이 있어야 화면 시간축에 끝이 그려진다"
        r = httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "이어서 [n=30]"})
        assert r.status_code == 202
        wait_status(base, t["id"], {"idle"})
        assert b2["claude"].turns[0].claude_session_id == sid
        assert b2["claude"].turns[0].history == []    # 답이 끊긴 질문은 기록에서 뺀다
        # 2) 서버를 정상 종료해도 실행 중이던 답은 같은 표시
        t2 = post(base, question="종료 중에 끊길 질문 [n=4000]").json()
        time.sleep(0.2)
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        got = httpx.get(f"{base}/api/threads/{t2['id']}").json()
        assert got["thread"]["status"] == "idle"
        assert got["messages"][1]["error"] == "서버 재시작으로 중단" and got["messages"][1]["text"]


def test_backends_off_server_up(data_dir):
    b = {"claude": FakeBackend("claude", ok=False, reason="claude 명령이 없습니다 — 설치·로그인"),
         "local": FakeBackend("local", ok=False, reason="로컬 LLM 이 꺼져 있습니다 — 켜는 법")}
    with serve(create_app(data_dir, backends=b, sessions=lambda: [])) as base:
        h = httpx.get(base + "/api/health").json()["backends"]
        assert h["claude"] == {"ok": False, "reason": "claude 명령이 없습니다 — 설치·로그인"}
        assert not h["local"]["ok"] and "켜는 법" in h["local"]["reason"]
        r = post(base, question="되나?")
        assert r.status_code == 409 and "claude" in r.json()["detail"]
        r = post(base, question="되나?", backend="local")
        assert r.status_code == 409 and "켜는 법" in r.json()["detail"]
        assert httpx.get(base + "/api/threads").json() == []


def test_late_sse_gets_snapshot(data_dir):
    with serve(create_app(data_dir, backends=fakes(delay=0.05), sessions=lambda: [])) as base:
        t = post(base, question="늦게 붙기 [n=400]").json()
        time.sleep(0.6)
        ev = Events(base)
        ev.wait(lambda e: bool(e.of("snapshot")) and len(e.of("delta")) >= 2)
        snap = ev.of("snapshot")[0]
        assert snap["thread_id"] == t["id"] and len(snap["text"]) > 10
        ev.wait(lambda e: bool(e.of("done")), timeout=15)
        final = httpx.get(f"{base}/api/threads/{t['id']}").json()["messages"][1]["text"]
        after = "".join(d["text"] for d in ev.of("delta") if d["thread_id"] == t["id"])
        assert snap["text"] + after == final, "snapshot 과 이후 delta 가 겹치거나 빠지면 안 된다"
        ev.close()


def test_bad_requests(data_dir):
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        assert post(base, question="").status_code == 400
        assert post(base, question="   ").status_code == 400
        assert post(base).status_code == 400
        assert httpx.post(base + "/api/threads", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 400
        assert httpx.post(base + "/api/threads", json=["x"]).status_code == 400
        assert post(base, question="q", backend="gpt").status_code == 400
        assert post(base, question="q", context="all").status_code == 400
        r = post(base, question="q", context="full")
        assert r.status_code == 400 and "fork_from" in r.json()["detail"]
        r = post(base, question="q", backend="local", context="full", fork_from="x")
        assert r.status_code == 400 and "로컬은 전체 맥락 없음" in r.json()["detail"]
        assert post(base, question="q", cwd="/없는/폴더").status_code == 400
        assert httpx.get(base + "/api/threads/nope").status_code == 404
        assert httpx.post(base + "/api/threads/nope/messages", json={"text": "x"}).status_code == 404
        assert httpx.post(base + "/api/threads/nope/cancel", json={}).status_code == 404
        assert httpx.get(base + "/api/threads").json() == []


def test_context_levels_memo_and_fork(data_dir):
    b = fakes(delay=0.005)
    sess = [{"session_id": "s-1", "name": "n", "cwd": "/tmp", "kind": "interactive"}]
    with serve(create_app(data_dir, backends=b, sessions=lambda: sess)) as base:
        assert httpx.get(base + "/api/memo").json() == {"text": "", "updated_at": None}
        m = httpx.put(base + "/api/memo", json={"text": "나는 파이썬을 쓴다"}).json()
        assert m["text"] == "나는 파이썬을 쓴다" and m["updated_at"]
        assert httpx.get(base + "/api/sessions").json() == sess
        ids = [post(base, question="메모 [n=10]").json()["id"],
               post(base, question="없음 [n=10]", context="none").json()["id"],
               post(base, question="전체 [n=10]", context="full", fork_from="s-1").json()["id"],
               post(base, question="로컬 메모 [n=10]", backend="local").json()["id"]]
        for tid in ids:
            wait_status(base, tid, {"idle"})
        by_q = {t.text: t for t in b["claude"].turns + b["local"].turns}
        assert by_q["메모 [n=10]"].memo == "나는 파이썬을 쓴다"
        assert by_q["없음 [n=10]"].memo is None
        assert by_q["전체 [n=10]"].fork_from == "s-1" and by_q["전체 [n=10]"].memo is None
        assert by_q["로컬 메모 [n=10]"].memo == "나는 파이썬을 쓴다"
        th = httpx.get(f"{base}/api/threads/{ids[2]}").json()["thread"]
        assert th["context"] == "full" and th["fork_from"] == "s-1" and th["backend"] == "claude"


def test_error_event(data_dir):
    with serve(create_app(data_dir, backends=fakes(delay=0.01), sessions=lambda: [])) as base:
        ev = Events(base)
        t = post(base, question="실패해 [error] [n=60]").json()
        ev.wait(lambda e: bool(e.of("error")))
        got = wait_status(base, t["id"], {"error"})
        assert got["messages"][1]["status"] == "error" and "가짜" in got["messages"][1]["error"]
        assert ev.of("error")[0]["message_id"] == got["messages"][1]["id"]
        # 실패한 대화도 이어 물을 수 있다
        assert httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "다시 [n=10]"}).status_code == 202
        ev.close()


def test_index_served(data_dir):
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        r = httpx.get(base + "/")
        assert r.status_code in (200, 503)


def test_serve_ctrl_c_with_open_sse(tmp_path):
    """`python -m session_dashboard serve` 는 SSE 가 열려 있어도 SIGINT 로 곧 내려가고, 답하던 것은 재시작 표시로 남는다."""
    import os
    import signal
    import subprocess
    import sys

    from conftest import free_port
    port = free_port()
    env = dict(os.environ, ASKP_FAKE="1")
    p = subprocess.Popen([sys.executable, "-m", "session_dashboard", "serve", "--data-dir", str(tmp_path / "d"), "--port", str(port)],
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                httpx.get(base + "/api/health", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        ev = Events(base)
        t = post(base, question="종료 중 [n=4000]").json()
        ev.wait(lambda e: bool(e.of("delta")))
        t0 = time.time()
        p.send_signal(signal.SIGINT)
        out, _ = p.communicate(timeout=10)
        assert time.time() - t0 < 4, "열린 SSE 때문에 종료를 기다리면 안 된다"
        assert "Traceback" not in out and "CancelledError" not in out, out
    finally:
        if p.poll() is None:
            p.kill()
    svc = Service(tmp_path / "d", {})
    m = svc.get_thread(t["id"])["messages"][1]
    assert m["status"] == "error" and m["error"] == "서버 재시작으로 중단"


def test_index_read_once_unless_live(data_dir, tmp_path, monkeypatch):
    """진짜 서버는 화면 파일을 켤 때 한 번 읽는다 — 화면 파일 저장이 곧 배포가 되지 않게 (12-19 밤 반쪽 화면). 개발용 ASKP_STATIC_LIVE=1 은 요청마다."""
    import session_dashboard.app as appmod
    monkeypatch.delenv("ASKP_FAKE", raising=False)
    (tmp_path / "index.html").write_text("<p>v1</p>", encoding="utf-8")
    monkeypatch.setattr(appmod, "STATIC", tmp_path)
    monkeypatch.delenv("ASKP_STATIC_LIVE", raising=False)
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        assert "v1" in httpx.get(base + "/").text
        (tmp_path / "index.html").write_text("<p>v2</p>", encoding="utf-8")
        assert "v1" in httpx.get(base + "/").text and "v1" in httpx.get(base + "/").text, "켜 둔 서버는 옛 화면 그대로"
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        assert "v2" in httpx.get(base + "/").text, "다시 켜면 새 화면"
    monkeypatch.setenv("ASKP_STATIC_LIVE", "1")
    with serve(create_app(data_dir, backends=fakes(), sessions=lambda: [])) as base:
        (tmp_path / "index.html").write_text("<p>v3</p>", encoding="utf-8")
        assert "v3" in httpx.get(base + "/").text, "개발용은 요청마다"
