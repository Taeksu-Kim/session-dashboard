"""진짜 실행기(ClaudeBackend·LocalBackend)를 API 로 E2E — 모델만 가짜.

- claude: PATH 앞에 가짜 `claude` 실행 파일 (stream-json 을 내고 받은 인자를 기록, 자식 프로세스를 띄워 그룹 kill 확인)
- local: 가짜 vLLM 서버 (/v1/models·/tokenize·/v1/chat/completions 스트리밍)
"""
from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from session_dashboard import create_app
from session_dashboard.backends import ClaudeBackend, LocalBackend
from conftest import Events, serve, wait_status

FAKE_CLAUDE = textwrap.dedent(f"""\
    #!{sys.executable}
    import json, os, subprocess, sys, time, uuid
    a = sys.argv[1:]
    log = os.environ["ASKP_FAKE_CLAUDE_LOG"]
    if a[:2] == ["agents", "--json"]:
        print(json.dumps([{{"sessionId": "11111111-1111-4111-8111-111111111111", "name": "옆 세션", "cwd": "/tmp", "kind": "interactive"}},
                          {{"id": "x", "name": "세션 없음"}}]))
        sys.exit(0)
    prompt = a[a.index("-p") + 1]
    if "--fork-session" in a:
        sid = str(uuid.uuid4())
    elif "--resume" in a:
        sid = a[a.index("--resume") + 1]
    else:
        sid = a[a.index("--session-id") + 1]
    child = subprocess.Popen(["sleep", "60"]) if "[sleep]" in prompt else None
    with open(log, "a") as f:
        f.write(json.dumps({{"argv": a, "cwd": os.getcwd(), "stdin_tty": sys.stdin.isatty(), "no_memory": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
                            "child": child.pid if child else None}}) + "\\n")
    if "[crash]" in prompt:
        print("boom", file=sys.stderr); sys.exit(3)
    out = lambda d: (print(json.dumps(d, ensure_ascii=False)), sys.stdout.flush())
    out({{"type": "system", "subtype": "init", "session_id": sid}})
    if "[tool]" in prompt:   # 실제 CLI 순서 (2026-12-12 실측): 블록 시작(입력 없음) → assistant(전체 입력) → user tool_result
        out({{"type": "stream_event", "event": {{"type": "message_start"}}}})
        out({{"type": "stream_event", "event": {{"type": "content_block_start", "content_block": {{"type": "tool_use", "id": "toolu_1", "name": "Grep", "input": {{}}}}}}}})
        out({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "id": "toolu_1", "name": "Grep", "input": {{"pattern": "def parse_stream", "path": "."}}}}]}}}})
        time.sleep(1.0)
        out({{"type": "user", "message": {{"content": [{{"type": "tool_result", "tool_use_id": "toolu_1", "content": "x.py:83:def parse_stream"}}]}}}})
    out({{"type": "stream_event", "event": {{"type": "message_start"}}}})
    out({{"type": "stream_event", "event": {{"type": "content_block_start", "content_block": {{"type": "text"}}}}}})
    answer = "답: " + prompt
    for i in range(0, len(answer), 3):
        out({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": answer[i:i+3]}}}}}})
        time.sleep(5 if "[sleep]" in prompt else 0.01)
    out({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": answer}}]}}}})
    # 도구를 쓴 뒤 두 번째 글 블록 (조각 없이 assistant 로만 옴 → 통째로)
    out({{"type": "stream_event", "event": {{"type": "message_start"}}}})
    out({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "끝."}}]}}}})
    if "[fail]" in prompt:
        out({{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "모델 오류"}})
    else:
        out({{"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.0123, "session_id": sid}})
""")


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(FAKE_CLAUDE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "claude_calls.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ASKP_FAKE_CLAUDE_LOG", str(log))
    return lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    with open(f"/proc/{pid}/stat") as f:      # 좀비는 끝난 것으로
        return f.read().split()[2] != "Z"


def test_claude_turns_resume_fork_memo(data_dir, fake_claude, tmp_path):
    from session_dashboard.backends import list_claude_sessions
    from session_dashboard.session_files import SessionFiles
    cwd = tmp_path / "proj"
    cwd.mkdir()
    # 세션 폴더가 없음 → 파일 방식을 못 씀 → 가짜 `claude agents --json` 으로 넘어감 (파일 방식은 test_session_files)
    app = create_app(data_dir, backends={"claude": ClaudeBackend(), "local": LocalBackend("http://127.0.0.1:9")},
                     sessions=lambda: list_claude_sessions(SessionFiles(tmp_path / "세션 없음")))
    with serve(app) as base:
        assert httpx.get(base + "/api/health").json()["backends"]["claude"] == {"ok": True, "reason": ""}
        assert httpx.get(base + "/api/sessions").json() == [
            {"session_id": "11111111-1111-4111-8111-111111111111", "name": "옆 세션", "cwd": "/tmp", "kind": "interactive"}]
        httpx.put(base + "/api/memo", json={"text": "메모 한 줄"})
        ev = Events(base)
        t = httpx.post(base + "/api/threads", json={"question": "첫 질문", "cwd": str(cwd)}).json()
        got = wait_status(base, t["id"], {"idle"})
        a = got["messages"][1]
        assert a["text"] == "답: 첫 질문\n\n끝." and a["cost_usd"] == 0.0123 and a["status"] == "done"
        assert "".join(d["text"] for d in ev.of("delta")) == a["text"]
        c1 = fake_claude()[0]
        sid = c1["argv"][c1["argv"].index("--session-id") + 1]
        assert got["thread"]["claude_session_id"] == sid
        assert c1["cwd"] == str(cwd) and not c1["stdin_tty"]
        assert f"Read({cwd}/**)" in c1["argv"] and "Read" not in c1["argv"] and "Grep" not in c1["argv"]
        assert "--include-partial-messages" in c1["argv"] and "--strict-mcp-config" in c1["argv"]
        assert c1["argv"][c1["argv"].index("--tools") + 1] == "Read,Grep,Glob,WebSearch,WebFetch"
        assert c1["no_memory"] == "1", "질문 세션이 사용자 자동 메모리에 쓰면 안 된다"
        a1 = c1["argv"]
        assert a1[a1.index("--setting-sources") + 1] == "project,local", "사용자 설정(훅)을 안 물려받음"
        assert a1[a1.index("--model") + 1] == "opus" and a1[a1.index("--effort") + 1] == "low", "물려받던 값은 명시로 고정"
        assert a1[a1.index("--disallowedTools") + 1:] == ["Read(~/.config/**)", "Grep(~/.config/**)", "Glob(~/.config/**)"]
        for c in fake_claude():
            assert c["argv"][c["argv"].index("--setting-sources") + 1] == "project,local"
        assert "메모 한 줄" in c1["argv"][c1["argv"].index("--append-system-prompt") + 1]
        # 이어 묻기 → --resume 같은 세션
        httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "둘째"})
        wait_status(base, t["id"], {"idle"})
        c2 = fake_claude()[1]
        assert c2["argv"][c2["argv"].index("--resume") + 1] == sid and "--session-id" not in c2["argv"]
        # 전체 맥락 → 첫 턴은 fork, 다음 턴은 fork 된 새 세션으로
        f = httpx.post(base + "/api/threads", json={"question": "가지", "context": "full",
                                                     "fork_from": "11111111-1111-4111-8111-111111111111"}).json()
        g = wait_status(base, f["id"], {"idle"})
        c3 = fake_claude()[2]
        assert c3["argv"][c3["argv"].index("--resume") + 1] == "11111111-1111-4111-8111-111111111111"
        assert "--fork-session" in c3["argv"] and "--append-system-prompt" not in c3["argv"]
        forked = g["thread"]["claude_session_id"]
        assert forked and forked != "11111111-1111-4111-8111-111111111111"
        httpx.post(f"{base}/api/threads/{f['id']}/messages", json={"text": "가지 둘째"})
        wait_status(base, f["id"], {"idle"})
        c4 = fake_claude()[3]
        assert c4["argv"][c4["argv"].index("--resume") + 1] == forked and "--fork-session" not in c4["argv"]
        ev.close()


def test_claude_tool_progress(data_dir, fake_claude):
    """도구를 쓰는 동안 글이 없어도 '찾는 중'을 알 수 있어야 한다 (2026-12-12 실측: 첫 글자까지 67.8초, 그중 Grep 52초)."""
    app = create_app(data_dir, backends={"claude": ClaudeBackend()}, sessions=lambda: [])
    with serve(app) as base:
        ev = Events(base)
        t = httpx.post(base + "/api/threads", json={"question": "찾아 줘 [tool]"}).json()
        ev.wait(lambda e: any(d["tool"]["brief"] for d in e.of("tool")))
        # 도구를 쓰는 중: 늦게 붙은 화면은 snapshot 으로, 메인 세션은 GET 으로 지금 도구를 본다
        late = Events(base)
        late.wait(lambda e: bool(e.of("snapshot")))
        snap = late.of("snapshot")[0]
        assert snap["text"] == "" and snap["first_at"] is None
        assert [(x["name"], x["brief"], x["end"]) for x in snap["tools"]] == [("Grep", "def parse_stream", None)]
        mid = httpx.get(f"{base}/api/threads/{t['id']}").json()["messages"][1]
        assert mid["status"] == "streaming" and mid["tools"][0]["end"] is None and mid["text"] == ""
        got = wait_status(base, t["id"], {"idle"})
        a = got["messages"][1]
        assert len(a["tools"]) == 1 and a["tools"][0]["end"] >= a["tools"][0]["at"] + 0.5 and a["tools"][0]["error"] is False
        assert a["first_at"] and a["first_at"] >= a["tools"][0]["end"], "첫 글자는 도구가 끝난 뒤"
        assert a["ended_at"] and a["ended_at"] >= a["first_at"] and mid["ended_at"] is None
        sent = [d["tool"] for d in ev.of("tool")]
        assert [(x["brief"], x["end"] is None) for x in sent] == [("", True), ("def parse_stream", True), ("def parse_stream", False)]
        assert all(d["thread_id"] == t["id"] and d["message_id"] == a["id"] for d in ev.of("tool"))
        # 도구를 안 쓴 답은 빈 목록 (null 아님)
        t2 = httpx.post(base + "/api/threads", json={"question": "그냥"}).json()
        assert wait_status(base, t2["id"], {"idle"})["messages"][1]["tools"] == []
        ev.close(); late.close()


def test_old_db_gets_tool_columns(data_dir):
    """도구 열이 없던 DB(이전 판)도 그대로 열리고, 옛 메시지는 tools=[]·first_at=None."""
    import sqlite3
    data_dir.mkdir(parents=True)
    db = sqlite3.connect(data_dir / "session_dashboard.sqlite")
    db.executescript("""
        create table thread (id text primary key, title text not null, backend text not null, context text not null,
          fork_from text, cwd text not null, claude_session_id text, status text not null, origin text not null,
          created_at real not null, updated_at real not null);
        create table message (id text primary key, thread_id text not null references thread(id), role text not null, text text not null,
          status text not null, cost_usd real, error text, note text, created_at real not null);
        insert into thread values ('t1', '옛 질문', 'claude', 'memo', null, '/tmp', null, 'idle', 'screen', 1, 2);
        insert into message values ('m1', 't1', 'user', '옛 질문', 'done', null, null, null, 1);
        insert into message values ('m2', 't1', 'assistant', '옛 답', 'done', 0.01, null, null, 1.5);""")
    db.commit(); db.close()
    from session_dashboard.backends import FakeBackend
    app = create_app(data_dir, backends={"claude": FakeBackend("claude"), "local": FakeBackend("local")}, sessions=lambda: [])
    with serve(app) as base:
        old = httpx.get(base + "/api/threads/t1").json()["messages"]
        assert [(m["text"], m["tools"], m["first_at"], m["ended_at"]) for m in old] == [("옛 질문", [], None, None), ("옛 답", [], None, None)]
        httpx.post(base + "/api/threads/t1/messages", json={"text": "이어서 [tool=Grep:0.2]"})
        a = wait_status(base, "t1", {"idle"})["messages"][-1]
        assert a["status"] == "done" and [x["name"] for x in a["tools"]] == ["Grep"] and a["first_at"] and a["ended_at"]


def test_claude_cancel_kills_process_group(data_dir, fake_claude):
    app = create_app(data_dir, backends={"claude": ClaudeBackend()}, sessions=lambda: [])
    with serve(app) as base:
        ev = Events(base)
        t = httpx.post(base + "/api/threads", json={"question": "오래 [sleep]"}).json()
        ev.wait(lambda e: bool(e.of("delta")))
        child = fake_claude()[0]["child"]
        assert _alive(child)
        assert httpx.post(f"{base}/api/threads/{t['id']}/cancel", json={}).json() == {"ok": True}
        got = wait_status(base, t["id"], {"cancelled"})
        assert got["messages"][1]["status"] == "cancelled" and got["messages"][1]["error"] is None
        end = time.time() + 5
        while _alive(child) and time.time() < end:
            time.sleep(0.05)
        assert not _alive(child), "claude 가 띄운 자식 프로세스까지 끝나야 한다"
        assert not ev.of("error")
        ev.close()


def test_claude_failures(data_dir, fake_claude):
    app = create_app(data_dir, backends={"claude": ClaudeBackend()}, sessions=lambda: [])
    with serve(app) as base:
        t = httpx.post(base + "/api/threads", json={"question": "죽어 [crash]"}).json()
        got = wait_status(base, t["id"], {"error"})
        assert "종료 코드 3" in got["messages"][1]["error"] and "boom" in got["messages"][1]["error"]
        assert got["thread"]["claude_session_id"] is None     # init 전에 죽음 → 다음 턴은 새 세션
        httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "다시"})
        wait_status(base, t["id"], {"idle"})
        assert "--session-id" in fake_claude()[1]["argv"]
        t = httpx.post(base + "/api/threads", json={"question": "실패 [fail]"}).json()
        got = wait_status(base, t["id"], {"error"})
        assert got["messages"][1]["error"] == "모델 오류"


def test_claude_missing(data_dir, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    app = create_app(data_dir, backends={"claude": ClaudeBackend(), "local": LocalBackend("http://127.0.0.1:9")},
                     sessions=lambda: [])
    with serve(app) as base:
        h = httpx.get(base + "/api/health").json()["backends"]
        assert not h["claude"]["ok"] and "로그인" in h["claude"]["reason"]
        assert not h["local"]["ok"] and "켜는 법" in h["local"]["reason"]
        assert httpx.post(base + "/api/threads", json={"question": "q"}).status_code == 409


# ── 로컬 (가짜 vLLM) ───────────────────────────────────────

def fake_vllm(calls: list, *, tokens_per_msg: int = 10, reject_long: bool = False):
    app = FastAPI()
    state = {"rejected": False}

    @app.get("/v1/models")
    def models():
        return {"data": [{"id": "qwen3.8-27b-redhat-int4"}]}

    @app.post("/tokenize")
    async def tokenize(req: Request):
        b = await req.json()
        return {"count": sum(len(m["content"]) // 2 + tokens_per_msg for m in b["messages"])}

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        b = await req.json()
        calls.append(b)
        if reject_long and len(b["messages"]) > 3 and not state["rejected"]:
            state["rejected"] = True
            return StreamingResponse(iter([b'{"error": "This model\'s maximum context length is 8192 tokens"}']),
                                     status_code=400)
        answer = f"로컬 답({len(b['messages'])}개 메시지)"

        def gen():
            for ch in answer:
                yield f"data: {json.dumps({'choices': [{'delta': {'content': ch}}]}, ensure_ascii=False)}\n\n"
                time.sleep(0.005)
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    return app


def test_local_turns_history_memo(data_dir):
    calls: list = []
    with serve(fake_vllm(calls)) as llm:
        app = create_app(data_dir, backends={"local": LocalBackend(llm + "/v1")}, sessions=lambda: [])
        with serve(app) as base:
            assert httpx.get(base + "/api/health").json()["backends"]["local"]["ok"]
            httpx.put(base + "/api/memo", json={"text": "로컬 메모"})
            t = httpx.post(base + "/api/threads", json={"question": "하나", "backend": "local"}).json()
            got = wait_status(base, t["id"], {"idle"})
            assert got["messages"][1]["text"] == "로컬 답(2개 메시지)" and got["messages"][1]["cost_usd"] is None
            assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False} and calls[0]["stream"] is True
            assert "로컬 메모" in calls[0]["messages"][0]["content"] and calls[0]["messages"][0]["role"] == "system"
            httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "둘"})
            got = wait_status(base, t["id"], {"idle"})
            assert [m["content"] for m in calls[1]["messages"][1:]] == ["하나", "로컬 답(2개 메시지)", "둘"]
            assert got["messages"][3]["note"] is None
            assert got["thread"]["claude_session_id"] is None


def test_local_trims_long_history(data_dir):
    calls: list = []
    with serve(fake_vllm(calls, tokens_per_msg=1400)) as llm:   # 메시지당 1,400 토큰 → 6,144 예산에 4개까지
        app = create_app(data_dir, backends={"local": LocalBackend(llm + "/v1")}, sessions=lambda: [])
        with serve(app) as base:
            t = httpx.post(base + "/api/threads", json={"question": "q1", "backend": "local", "context": "none"}).json()
            wait_status(base, t["id"], {"idle"})
            for q in ("q2", "q3"):
                httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": q})
                got = wait_status(base, t["id"], {"idle"})
            sent = calls[-1]["messages"]
            assert [m["content"] for m in sent[1:]][-1] == "q3" and len(sent) <= 4
            assert "앞 대화 2개를 빼고" in got["messages"][-1]["note"]


def test_local_context_overflow_retry(data_dir):
    calls: list = []
    with serve(fake_vllm(calls, reject_long=True)) as llm:      # 추정은 통과했지만 vLLM 이 400 → 앞을 줄여 다시
        app = create_app(data_dir, backends={"local": LocalBackend(llm + "/v1")}, sessions=lambda: [])
        with serve(app) as base:
            t = httpx.post(base + "/api/threads", json={"question": "q1", "backend": "local"}).json()
            wait_status(base, t["id"], {"idle"})
            httpx.post(f"{base}/api/threads/{t['id']}/messages", json={"text": "q2"})
            got = wait_status(base, t["id"], {"idle", "error"})
            assert got["messages"][-1]["status"] == "done" and "앞 대화 2개" in got["messages"][-1]["note"]
            assert len(calls[-1]["messages"]) == 2 and calls[-1]["messages"][-1]["content"] == "q2"


def test_local_dies_mid_answer(data_dir):
    calls: list = []
    srv = serve(fake_vllm(calls))
    llm = srv.__enter__()
    app = create_app(data_dir, backends={"local": LocalBackend(llm + "/v1")}, sessions=lambda: [])
    with serve(app) as base:
        srv.__exit__(None, None, None)                           # vLLM 꺼짐
        h = httpx.get(base + "/api/health").json()["backends"]["local"]
        assert not h["ok"] and "꺼져" in h["reason"]
        assert httpx.post(base + "/api/threads", json={"question": "q", "backend": "local"}).status_code == 409
