"""터미널 묶음 E2E — 터미널에서 연 세션이 multi-session 스킬을 부른 뒤 띄운 서브에이전트·bg 세션이 보기만으로 보인다
(tasks/askpanel-terminal-sessions.md). 가짜 묶음 + 실제 uvicorn, 가짜는 agents·요약기뿐.

부정 케이스: skill-craft args 에 낱말만 있음 · 소통용(task 파일)이 부른 호출 · bg 세션(sessionKind=bg)의 호출 · agents 가 background 인 세션 ·
호출 전 서브에이전트 · 같은 요청 2회 · task 파일을 쓰면 그쪽으로 옮겨 감(두 번 안 나옴)·지우면 돌아옴 · 덜 쓴 줄 · 파일 잘림 · 새 호출(묶음 둘로) ·
늘어난 끝만 읽음 · 새 세션·붙기 거부 · 재시작.
"""
from __future__ import annotations

import json
import time

import httpx
import pytest

from session_dashboard import create_app
from session_dashboard.fake_monitor import CWD, FOLDER, TERM, TERM_OLD, TERM_SUBS, Writer, build, fake_agents, sid_of, write_agents
from session_dashboard.summarizer import FakeSummarizer
from conftest import Events, serve
from test_term import token_of

T1 = f"terminal-{sid_of(TERM)[:8]}-1"
T_OLD = f"terminal-{sid_of(TERM_OLD)[:8]}-1"


@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


def make(data_dir, bundle, agents=None):
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=agents or fake_agents(bundle),
                     summarizers={"haiku": FakeSummarizer("haiku"), "local": FakeSummarizer("local", ok=False)},
                     monitor_poll=0.1, summary_gap=0.0, replay=0)
    app.state.summary.every = 0.1
    app.state.monitor.agents_every = 0.05
    app.state.monitor.scan_every = 0.1
    return app


def rows(base) -> dict[str, dict]:
    return {r["name"]: r for r in httpx.get(base + "/api/tasks").json()}


def terms(base) -> dict[str, dict]:
    return {k: v for k, v in rows(base).items() if v["source"] == "terminal"}


def tree(base, name):
    return {n["name"]: n for n in httpx.get(f"{base}/api/tasks/{name}").json()["tree"]}


def wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("조건이 안 맞음")


def test_terminal_groups(data_dir, bundle):
    app = make(data_dir, bundle)
    with serve(app) as base:
        wait(lambda: len(terms(base)) == 2)
        ts = terms(base)
        assert set(ts) == {T1, T_OLD}, "skill-craft 낱말·소통용의 호출·bg 세션의 호출은 묶음이 안 됨"
        assert ts == terms(base), "같은 요청 2회"
        t = ts[T1]
        assert t["readonly"] is True and t["coordinator"] is None and t["title"].startswith("바자르: 지금까지 만든 자산")
        assert (t["subagents_total"], t["subagents_working"], t["subagents_done"], t["subagents_quiet"]) == (6, 2, 3, 1)
        assert (t["bg_total"], t["bg_live"], t["workers_live"]) == (1, 1, 3) and t["fresh"] is False
        old = ts[T_OLD]
        assert old["title"].startswith("롱폼 다음 주제를 담당자"), "args 가 비면 대화의 첫 사람 말"
        assert (old["workers_live"], old["subagents_done"], old["sessions_live"]) == (0, 3, 0)
        tr = tree(base, T1)
        assert "예전 일: 계산기 시험" not in tr, "스킬 호출 전에 띄운 서브에이전트는 안 나옴"
        assert set(tr) == {TERM, "bz10-helper", *(d for d, *_ in TERM_SUBS)}
        root = tr[TERM]
        assert root["kind"] == "terminal" and root["state"] == "working" and root["attach"] == {"ok": False, "id": None, "why": "interactive"}
        assert tr["bz10-helper"]["attach"]["why"] == "readonly", "그 세션이 띄운 bg 세션도 여기서는 안 붙는다"
        sp = tr["담당: 전략가"]
        assert (sp["model"], sp["effort"], sp["state"]) == ("sonnet", "high", "done") and sp["report"].startswith("ISSUES 근거")
        assert tr["담당: 경로·PvE"]["state"] == "working" and tr["담당: 경로·PvE"]["report"] is None
        assert tr["통합전략: 전략가"]["effort"] == "xhigh"
        assert all(n["parent_key"] == root["key"] for k, n in tr.items() if k != TERM)
        evs = httpx.get(f"{base}/api/tasks/{T1}").json()["events"]
        assert [e for e in evs if e["kind"] == "subagent_start"] and not [e for e in evs if "예전 일" in (e["to"] + e["text"])]
        assert all(e["at"] >= t["called_at"] - 1 for e in evs), "터미널 세션 자기 사건도 호출 뒤 것만"
        # 보기만: 새 세션 줄을 쓸 task 파일이 없다 / 붙기 대상도 아님
        tok = token_of(base)
        r = httpx.post(base + "/api/term/new", json={"name": "x-new", "task": T1}, headers={"x-askp-term-token": tok})
        assert r.status_code == 404
        assert not app.state.monitor.attachable(sid_of("bz10-helper")[:8])
        assert not list((bundle / "projects" / FOLDER).glob("*.md")), "기록 폴더에 아무것도 안 씀"
        # 기존 task 는 그대로
        assert rows(base)["bazaar"]["source"] == "file" and rows(base)["bazaar"]["readonly"] is False


def test_terminal_moves_to_task_and_back(data_dir, bundle):
    """그 세션이 나중에 task 파일을 쓰면(`소통용:` = 그 세션) 그 task 쪽으로 옮겨 가 두 번 나오지 않는다. task 파일이 지워지면 돌아온다."""
    app = make(data_dir, bundle)
    with serve(app) as base:
        wait(lambda: T1 in terms(base))
        ev = Events(base)
        p = bundle / "tasks" / "bz10.md"
        p.write_text(f"# bz10 — 바자르 10승 흐름\n끝 조건: 흐름 점검\n소통용: {TERM}\n\n## 세션\n", encoding="utf-8")
        wait(lambda: T1 not in terms(base) and "bz10" in rows(base))
        ev.wait(lambda e: any(d["task"].get("name") == T1 and d["task"].get("removed") for d in e.of("task")))
        names = {n["name"] for n in httpx.get(base + "/api/tasks/bz10").json()["tree"]}
        assert TERM in names, "그 세션은 이제 task 의 소통용"
        p.unlink()
        wait(lambda: T1 in terms(base))
        ev.close()


def test_terminal_live_scan(data_dir, bundle):
    """새로 생긴 터미널 세션 · 덜 쓴 줄 · 두 번째 호출 · bg 로 바뀐 세션 · 파일 잘림 · 늘어난 끝만 읽기."""
    app = make(data_dir, bundle)
    mon = app.state.monitor
    w = Writer(bundle)
    new = "터미널 새 대화"
    sid = sid_of(new)
    name1, name2 = f"terminal-{sid[:8]}-1", f"terminal-{sid[:8]}-2"
    with serve(app) as base:
        wait(lambda: len(terms(base)) == 2)
        before = mon.scanner.scanned_bytes
        now = time.time()
        base_rows = json.loads((bundle / "agents.json").read_text(encoding="utf-8"))
        live = {"pid": 49999, "cwd": CWD, "kind": "interactive", "sessionId": sid, "name": new, "status": "busy",
                "startedAt": int((now - 60) * 1000)}
        write_agents(bundle, base_rows + [live])
        line = json.dumps(w.skill(new, now - 30, "multi-session", "새 대화 일 나누기"), ensure_ascii=False)
        path = w.path(new)
        with open(path, "w", encoding="utf-8") as f:
            f.write(line[:40])                          # 덜 쓴 줄 — 줄 끝이 오기 전엔 안 셈
        time.sleep(0.5)
        assert name1 not in terms(base)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line[40:] + "\n")
        wait(lambda: name1 in terms(base))
        assert terms(base)[name1]["fresh"] is True, "스킬을 막 부르고 아직 아무도 안 띄움 → 진행 중 '준비 중'"
        grown = mon.scanner.scanned_bytes - before
        assert grown == path.stat().st_size, f"늘어난 끝만 읽음 (읽은 {grown}, 새 파일 {path.stat().st_size})"
        # 서브에이전트 하나 → 실행 1, 두 번째 호출 → 묶음 둘 (서브에이전트는 시각으로 나뉨)
        w.append(path, [w.tool(new, now - 20, "Agent", {"description": "첫 일"}, tid="toolu_t_new_1")])
        w.subagent(new, now - 19, "aterm_new_000000001", "첫 일", "haiku", False, "toolu_t_new_1",
                   [("Read", {"file_path": f"{CWD}/a.py"})], effort="low", gap=1)
        wait(lambda: terms(base).get(name1, {}).get("workers_live") == 1)
        w.append(path, [w.skill(new, now - 5, "multi-session", "둘째 일")])
        wait(lambda: name2 in terms(base))
        assert "첫 일" in tree(base, name1)
        assert "첫 일" not in tree(base, name2), "둘째 호출 묶음엔 그 뒤에 띄운 것만"
        assert terms(base)[name1]["until"] == pytest.approx(now - 5, abs=1)
        # 둘째 호출 뒤에 그 세션이 더 말해도 앞 묶음의 시각은 다음 호출까지만 (진짜 기록: 00:19 에 끝난 묶음이 07:45 로 맨 위에)
        w.append(path, [w.text(new, now, "둘째 일 뒤에 한 말")])
        wait(lambda: terms(base).get(name2, {}).get("updated_at", 0) >= now - 0.5)
        t1 = terms(base)[name1]
        assert t1["updated_at"] <= t1["until"] + 0.01, (t1["updated_at"], t1["until"])
        # agents 가 이 세션을 background 로 보이면 터미널 세션이 아님
        write_agents(bundle, base_rows + [{**live, "id": sid[:8], "kind": "background", "state": "working"}])
        wait(lambda: name1 not in terms(base) and name2 not in terms(base))
        write_agents(bundle, base_rows + [live])
        wait(lambda: name1 in terms(base))
        # 파일이 잘림(다른 내용으로 바뀜) → 처음부터 다시 — 호출이 없어졌으니 묶음도 없어짐
        path.write_text(json.dumps(w.text(new, now, "다른 글"), ensure_ascii=False) + "\n", encoding="utf-8")
        wait(lambda: name1 not in terms(base) and name2 not in terms(base))
        assert mon.scan_error == "" and httpx.get(base + "/api/tasks").status_code == 200


def test_terminal_restart_and_empty(data_dir, bundle, tmp_path):
    app = make(data_dir, bundle)
    with serve(app) as base:
        wait(lambda: len(terms(base)) == 2)
        first = terms(base)
    app = make(data_dir, bundle)
    with serve(app) as base:
        wait(lambda: len(terms(base)) == 2)
        again = terms(base)
        assert {k: (v["title"], v["subagents_total"]) for k, v in again.items()} == {k: (v["title"], v["subagents_total"]) for k, v in first.items()}
    empty = tmp_path / "empty"
    (empty / "tasks").mkdir(parents=True)
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=empty / "tasks", projects_dir=empty / "nope", agents=lambda: [],
                     summarizers={"haiku": FakeSummarizer("haiku"), "local": FakeSummarizer("local", ok=False)}, monitor_poll=0.1, replay=0)
    with serve(app) as base:
        time.sleep(0.5)
        assert httpx.get(base + "/api/tasks").json() == [] and app.state.monitor.scan_error == ""
