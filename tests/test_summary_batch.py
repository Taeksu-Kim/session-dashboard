"""요약기 = 띄워 둔 claude 하나 + 묶어 보내기 (tasks/askpanel-summary-batch.md).

띄워 둔 프로세스는 stream-json 을 말하는 가짜 claude (PATH 앞). 부정 케이스: 같은 프로세스에 여러 요청 · RESPAWN_EVERY 뒤 새로 ·
못 띄움/바로 끝남 → 30초·2분 미룸 → 3번째에 잠금 · 잠금 중엔 시간이 지나도 안 띄움 · 사람이 다시 고르면 풀림 · 시간 초과 ·
오류 답 · 묶음 하나에 노드 여럿 · 상한 15 · 열쇠 누락·영어 답은 그 노드만 · 묶음 통째 실패 → 다음 간격에 다시 · 2번 연속 실패 노드만 쉼 ·
요약기 바꿈·화면 없음 → 프로세스 내림.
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

from session_dashboard import create_app
from session_dashboard.fake_monitor import Replayer, build, fake_agents
from session_dashboard.summarizer import FakeSummarizer, HaikuSummarizer, SummaryError, build_batch, NodeInput
from conftest import Events, serve

# 가짜 claude: 띄울 때 한 줄 기록(argv·cwd·stdin_tty·no_memory), 요청마다 열쇠별 한국어 답 + 누적 비용.
# ASKP_FAKE_MODE: ok | die (바로 끝남) | hang (답 안 함) | error (오류 답)
STREAM_CLAUDE = textwrap.dedent(f"""\
    #!{sys.executable}
    import json, os, re, sys
    log = os.environ["ASKP_FAKE_CLAUDE_LOG"]
    mode = open(os.environ["ASKP_FAKE_MODE_FILE"]).read().strip()
    with open(log, "a") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin_tty": sys.stdin.isatty(),
                            "no_memory": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")}}) + "\\n")
    if mode == "die":
        print("Unable to read managed policy settings", file=sys.stderr); sys.exit(1)
    total, ctx = 0.0, 0
    for line in sys.stdin:
        msg = json.loads(line)
        prompt = msg["message"]["content"]
        ctx += len(prompt)                  # 진짜처럼 앞 요청이 대화로 쌓인다 (토큰 = 글자 수로 셈)
        with open(log, "a") as f:
            f.write(json.dumps({{"request": len(prompt)}}) + "\\n")
        if mode == "hang":
            continue
        print(json.dumps({{"type": "system", "subtype": "init"}}), flush=True)
        total += 0.001
        if mode == "error":
            print(json.dumps({{"type": "result", "subtype": "success", "is_error": True, "result": "API Error: 529",
                              "total_cost_usd": total}}), flush=True)
            continue
        keys = re.findall(r"^=== \\[([nt]\\d+)\\]", prompt, re.M)
        ans = {{k: "(가짜) 시험을 돌리는 중" if k.startswith("n") else "가짜 이름표" for k in keys}}
        print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(ans, ensure_ascii=False),
                          "total_cost_usd": total, "usage": {{"input_tokens": 2, "cache_read_input_tokens": ctx}}}}), flush=True)
    """)


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(STREAM_CLAUDE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log, mode = tmp_path / "claude.log", tmp_path / "mode"
    mode.write_text("ok")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ASKP_FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("ASKP_FAKE_MODE_FILE", str(mode))

    class F:
        def set(self, m: str) -> None:
            mode.write_text(m)

        def spawns(self) -> list[dict]:
            return [r for r in self.rows() if "argv" in r]

        def requests(self) -> int:
            return sum(1 for r in self.rows() if "request" in r)

        def rows(self) -> list[dict]:
            return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return F()


def prompt_of(n: int) -> str:
    return build_batch([NodeInput(f"s:{i}", f"세션: s{i}", ["10:00 도구 Bash: 시험 돌리기"], "") for i in range(n)], [])[0]


def test_one_process_many_requests(tmp_path, fake_claude):
    h = HaikuSummarizer(str(tmp_path))
    assert h.available() == (True, "")
    costs = []
    for _ in range(3):
        raw, cost = h.ask(prompt_of(2))
        assert json.loads(raw) == {"n1": "(가짜) 시험을 돌리는 중", "n2": "(가짜) 시험을 돌리는 중"}
        costs.append(cost)
    assert len(fake_claude.spawns()) == 1 and fake_claude.requests() == 3, "띄우기 1번, 요청 3번"
    assert [round(c, 6) for c in costs] == [0.001, 0.001, 0.001], "누적 비용 → 요청마다 차"
    a = fake_claude.spawns()[0]["argv"]
    for flag, val in (("--input-format", "stream-json"), ("--output-format", "stream-json"), ("--model", "haiku"),
                      ("--setting-sources", ""), ("--tools", "")):
        assert a[a.index(flag) + 1] == val, flag
    for flag in ("-p", "--verbose", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in a
    rec = fake_claude.spawns()[0]
    assert rec["cwd"] == str(tmp_path) and rec["stdin_tty"] is False and rec["no_memory"] == "1"
    assert h.stats()["alive"] and h.stats()["spawns"] == 1
    h.close()
    assert not h.stats()["alive"]
    h.ask(prompt_of(1))
    assert len(fake_claude.spawns()) == 2, "내린 뒤 다시 필요하면 띄운다"
    h.close()


def test_respawn_every(tmp_path, fake_claude):
    h = HaikuSummarizer(str(tmp_path), respawn_every=2)
    for _ in range(5):
        h.ask(prompt_of(1))
    assert len(fake_claude.spawns()) == 3 and fake_claude.requests() == 5
    h.close()


def test_respawn_on_context(tmp_path, fake_claude):
    """앞 요청이 대화로 쌓여 입력이 상한을 넘으면 그 요청 뒤에 내린다 (요청 수 상한 전이라도)."""
    one = len(prompt_of(3))
    h = HaikuSummarizer(str(tmp_path), context_limit=one * 2)
    for _ in range(4):                       # 1번째 one, 2번째 2·one → 내림 / 3번째 one, 4번째 2·one → 내림
        h.ask(prompt_of(3))
    assert len(fake_claude.spawns()) == 2 and fake_claude.requests() == 4 and not h.stats()["alive"]
    from session_dashboard.summarizer import context_tokens
    assert context_tokens({"usage": {"input_tokens": 2, "cache_creation_input_tokens": 2113, "cache_read_input_tokens": 2438}}) == 4553
    assert context_tokens({}) == 0 and context_tokens({"usage": None}) == 0


def test_backoff_then_lock(tmp_path, fake_claude):
    clock = Clock()
    h = HaikuSummarizer(str(tmp_path), clock=clock)
    fake_claude.set("die")
    with pytest.raises(SummaryError, match="끝남"):
        h.ask(prompt_of(1))
    ok, why = h.available()
    assert not ok and "30초" in why and "managed policy" in why
    for _ in range(3):                                   # 미루는 동안은 몇 번을 불러도 안 띄운다
        with pytest.raises(SummaryError):
            h.ask(prompt_of(1))
    assert len(fake_claude.spawns()) == 1
    clock.t += 31
    with pytest.raises(SummaryError):
        h.ask(prompt_of(1))
    ok, why = h.available()
    assert not ok and len(fake_claude.spawns()) == 2 and ("120초" in why or "119초" in why or "121초" in why), why
    clock.t += 121
    with pytest.raises(SummaryError):
        h.ask(prompt_of(1))
    ok, why = h.available()
    assert not ok and "연속 3번" in why and h.stats()["locked"]
    clock.t += 100_000                                    # 잠금은 시간으로 안 풀린다 (C: 끊김 같은 상황)
    with pytest.raises(SummaryError, match="연속 3번"):
        h.ask(prompt_of(1))
    assert len(fake_claude.spawns()) == 3
    fake_claude.set("ok")
    h.reset()
    assert h.ask(prompt_of(1))[0] and len(fake_claude.spawns()) == 4
    assert h.stats()["fail_streak"] == 0
    h.close()


def test_success_resets_streak_and_errors_count(tmp_path, fake_claude):
    clock = Clock()
    h = HaikuSummarizer(str(tmp_path), clock=clock, timeout=0.5)
    fake_claude.set("hang")
    with pytest.raises(SummaryError, match="답이 없음"):
        h.ask(prompt_of(1))
    assert not h.stats()["alive"] and h.stats()["fail_streak"] == 1, "시간 초과 → 내리고 실패 하나"
    clock.t += 31
    fake_claude.set("error")
    with pytest.raises(SummaryError, match="529"):
        h.ask(prompt_of(1))
    assert h.stats()["fail_streak"] == 2
    clock.t += 121
    fake_claude.set("ok")
    h.ask(prompt_of(1))
    assert h.stats()["fail_streak"] == 0 and not h.stats()["locked"]
    h.close()


# ── 묶음 (API) ───────────────────────────────────────────
@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


class Odd(FakeSummarizer):
    """노드 이름에 따라 답을 빼거나 영어로. whole=True 면 묶음 통째 실패."""

    def __init__(self):
        super().__init__("haiku", cost=0.0)
        self.skip, self.english, self.whole, self.closes = set(), set(), False, 0

    def ask(self, prompt):
        if self.whole:
            self.calls.append(prompt)
            raise SummaryError("가짜 묶음 실패")
        raw, cost = super().ask(prompt)
        ans = json.loads(raw)
        for k, head, _ in self.items(prompt):
            if any(s in head for s in self.skip):
                ans.pop(k)
            if any(s in head for s in self.english):
                ans[k] = "Running the tests"
        return json.dumps(ans, ensure_ascii=False), cost

    def close(self):
        self.closes += 1


def make(data_dir, bundle, summ, gap):
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=fake_agents(bundle), summarizers=summ, monitor_poll=0.1, summary_gap=gap, replay=0)
    app.state.summary.every = 0.05
    app.state.monitor.agents_every = 0.05
    app.state.monitor.tasks_every = 0.1
    return app


def node_heads(h, i):
    return [head for k, head, _ in h.items(h.calls[i]) if k.startswith("n")]


def test_batch_drop_retry_rest(data_dir, bundle):
    odd = Odd()
    app = make(data_dir, bundle, {"haiku": odd, "local": FakeSummarizer("local", ok=False)}, gap=0.4)
    w = app.state.summary
    rp = Replayer(bundle, 0)
    with serve(app) as base:
        rp.step(); rp.step(); rp.step()         # bazaar-sim · yt-stt · bazaar 소통용 · panel-ui 에 실시간 활동
        wait(lambda: {"bazaar-sim", "yt-stt"} <= {n.name for n in w.due()} and len(w.due()) >= 3)
        odd.skip, odd.english = {"bazaar-sim"}, {"yt-stt"}
        ev = Events(base)
        wait(lambda: len(odd.calls) >= 1 and not w.running)
        heads = node_heads(odd, 0)
        assert len(heads) >= 2 and any("bazaar-sim" in h for h in heads) and any("yt-stt" in h for h in heads), heads
        nodes = {d["node"]["name"]: d["node"] for d in ev.of("node")}
        assert not (nodes.get("bazaar-sim") or {}).get("summary") and not (nodes.get("yt-stt") or {}).get("summary"), \
            "열쇠 누락·영어 답은 그 노드만 버림"
        others = [h.split(" · ")[0].split(": ", 1)[1] for h in heads if "bazaar-sim" not in h and "yt-stt" not in h]
        assert others and all((nodes.get(o) or {}).get("summary") for o in others if o in nodes), others
        dropped, err = rows(data_dir, "select dropped, error from summary_batch order by id limit 1")[0]
        assert dropped == 2 and "버림" in err, (dropped, err)
        # 다음 묶음: 버린 두 노드는 새 활동이 없어도 다시 (done_seq 가 안 올라감) → 두 번째도 버려지면 그 둘만 쉰다
        wait(lambda: len(odd.calls) >= 2 and not w.running)
        assert any("bazaar-sim" in h for h in node_heads(odd, 1))
        n = len(odd.calls)
        rp.step(); rp.step()
        time.sleep(1.2)
        later = [h for i in range(n, len(odd.calls)) for h in node_heads(odd, i)]
        assert not any("bazaar-sim" in h or "yt-stt" in h for h in later), "2번 연속 실패한 노드만 쉰다"
        # 묶음 통째 실패 → 다음 간격에 다시 (바로 다시 보내지 않음)
        w.batch_every = 1.5
        odd.skip, odd.english, odd.whole = set(), set(), True
        rp.step()
        wait(lambda: rows(data_dir, "select count(*) from summary_batch where ok=0")[0][0] == 1)
        k = len(odd.calls)
        time.sleep(0.6)
        assert len(odd.calls) == k, "간격(1.5초) 안에는 다시 안 보냄"
        odd.whole = False
        wait(lambda: rows(data_dir, "select ok from summary_batch order by id desc limit 1")[0][0] == 1)
        assert rows(data_dir, "select count(*) from summary_batch where ok=0")[0][0] == 1
        assert httpx.get(base + "/api/tasks").status_code == 200
        ev.close()


def rows(data_dir, q):
    import sqlite3
    db = sqlite3.connect(data_dir / "session_dashboard.sqlite")
    try:
        return db.execute(q).fetchall()
    finally:
        db.close()


def test_batch_cap_15_recent_first(data_dir, bundle):
    h = FakeSummarizer("haiku", cost=0.0)
    app = make(data_dir, bundle, {"haiku": h}, gap=0.2)
    w = app.state.summary
    w.batch_nodes = 2
    rp = Replayer(bundle, 0)
    with serve(app) as base:
        rp.step(); rp.step(); rp.step()         # 노드 4개(bazaar-sim·yt-stt·bazaar 소통용·panel-ui)에 실시간 활동
        wait(lambda: len(w.due()) >= 3)
        ev = Events(base)
        wait(lambda: len(h.calls) >= 1 and not w.running)
        first = node_heads(h, 0)
        assert len(first) == 2, first
        due = [n.name for n in w.due()]
        wait(lambda: len(h.calls) >= 2 and not w.running)
        assert node_heads(h, 1) and not set(node_heads(h, 1)) & set(first), "넘친 노드는 다음 묶음으로"
        assert due, "첫 묶음 뒤에도 남은 노드가 있었다"
        ev.close()


def test_process_closed_on_switch_and_idle(data_dir, bundle):
    odd = Odd()
    loc = FakeSummarizer("local")
    app = make(data_dir, bundle, {"haiku": odd, "local": loc}, gap=0.2)
    w = app.state.summary
    w.idle_close = 0.5
    with serve(app) as base:
        time.sleep(0.3)
        c0 = odd.closes
        wait(lambda: odd.closes > c0)       # 화면이 idle_close 동안 없으면 내린다 (전체 시험 중엔 고정 0.8초 안에 못 돌 때가 있었다)
        ev = Events(base)
        wait(lambda: len(odd.calls) >= 1)
        c1 = odd.closes
        time.sleep(0.4)
        assert odd.closes == c1, "화면이 있으면 안 내린다"
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "local"}).status_code == 200
        assert odd.closes > c1, "요약기를 바꾸면 haiku 프로세스를 내린다"
        ev.close()


def test_manual_is_immediate_and_single(data_dir, bundle):
    h = FakeSummarizer("haiku", cost=0.0)
    app = make(data_dir, bundle, {"haiku": h}, gap=3600)
    w = app.state.summary
    with serve(app) as base:
        ev = Events(base)
        wait(lambda: len(h.calls) >= 1 and not w.running)       # 첫 자동 묶음 (이름표)
        n = len(h.calls)
        key = next(nd["key"] for nd in httpx.get(base + "/api/tasks/youtube").json()["tree"] if nd["name"] == "yt-stt")
        r = httpx.post(f"{base}/api/monitor/summarize/{key}", json={})
        assert r.status_code == 200 and r.json()["summary"]["text"].startswith("(가짜)")
        assert len(h.calls) == n + 1 and len(node_heads(h, n)) == 1, "수동 = 묶음 기다리지 않고 그 노드 하나"
        ev.close()


def wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return
        time.sleep(0.03)
    raise AssertionError("조건이 안 맞음")
