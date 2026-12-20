"""task·세션 모니터 API E2E — 가짜 기록 묶음(fake_monitor.build) + 실제 uvicorn. 가짜는 agents 목록·요약 모델뿐.

부정 케이스: 같은 요청 2회 · 빈 폴더 · 깨진 줄·모르는 type · 덜 쓴 줄 · 파일 잘림 · task 파일 추가/삭제 · agents 실패 ·
재시작 · 화면 없을 때 요약 안 함 · 노드당 간격 · 시간당 상한 · 요약기 꺼짐/없음/실패 · 보안(Host·Origin·Content-Type).
"""
from __future__ import annotations

import json
import time

import httpx
import pytest

from session_dashboard import create_app
from session_dashboard.fake_monitor import Replayer, build, fake_agents, sid_of
from session_dashboard.summarizer import FakeSummarizer
from conftest import Events, serve


@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


def make(data_dir, bundle, *, agents=None, summ=None, gap=0.0):
    summ = summ or {"haiku": FakeSummarizer("haiku"), "local": FakeSummarizer("local", ok=False)}
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=agents or fake_agents(bundle), summarizers=summ, monitor_poll=0.1, summary_gap=gap, replay=0)
    app.state.summary.every = 0.1
    app.state.monitor.agents_every = 0.05
    app.state.monitor.tasks_every = 0.1
    return app, summ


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


def test_overview_tree_events(data_dir, bundle):
    app, _ = make(data_dir, bundle)
    with serve(app) as base:
        allrows = httpx.get(base + "/api/tasks").json()
        rows = [r for r in allrows if r["source"] == "file"]     # 터미널 묶음(보기만)은 test_terminal_sessions 가 본다
        assert sorted(r["name"] for r in allrows if r["source"] == "terminal") == sorted(
            f"terminal-{sid_of(n)[:8]}-1" for n in ("바자르 드래곤 템포덱 승률", "롱폼 다음 주제 고르기"))
        assert [r["name"] for r in rows] == ["panel", "youtube", "bazaar", *[f"panel{k}" for k in range(9, 1, -1)], "old-trial"], \
            "최근 것 먼저 (panel-ui 1분 반 전 > yt-stt 2분 전 > bz 계열 3분 전 > 끝난 panel 은 각자 끝난 순)"
        assert allrows == httpx.get(base + "/api/tasks").json(), "같은 요청 2회 → 같은 답"
        bz = rows[2]
        assert (bz["coordinator"], bz["sessions_total"], bz["sessions_live"], bz["blocked"]) == ("바자르 계산기 교정과 덱 페이지 조율", 4, 3, 1)
        assert rows[-1]["sessions_live"] == 0
        t = tree(base, "bazaar")
        assert list(t) == ["바자르 계산기 교정과 덱 페이지 조율", "bazaar-sim", "bazaar-datasync", "bazaar-page", "어긋난 판 분류", "4차 교정 후보 비교"]
        assert t["바자르 계산기 교정과 덱 페이지 조율"]["kind"] == "coordinator" and t["bazaar-sim"]["parent_key"] == t["바자르 계산기 교정과 덱 페이지 조율"]["key"]
        assert t["bazaar-datasync"]["state"] == "blocked" and t["bazaar-page"]["state"] == "gone" and t["bazaar-page"]["ended_at"]
        assert t["bazaar-sim"]["unknown_lines"] == 2 and t["bazaar-sim"]["cost_usd"] == 1.234
        assert t["bazaar-sim"]["title"] == "(가짜) 계산기 교정" and t["bazaar-sim"]["last_tool"]["name"] == "Agent"
        assert t["bazaar-sim"]["role"].startswith("계산기 교정"), "역할 표가 전체 이름(bazaar-sim)일 때 맡을 일"
        assert t["어긋난 판 분류"]["state"] == "done" and t["어긋난 판 분류"]["ended_at"]
        assert t["어긋난 판 분류"]["parent_key"] == t["bazaar-sim"]["key"] and t["4차 교정 후보 비교"]["state"] == "working"
        assert all(n["tool_times"] == sorted(n["tool_times"]) for n in t.values())
        assert t["bazaar-datasync"]["state_since"] and t["bazaar-sim"]["state_since"] <= t["bazaar-sim"]["last_at"]
        # task 밖 세션은 어디에도 없다
        allnames = {n["name"] for name in ("bazaar", "youtube", "old-trial") for n in tree(base, name).values()}
        assert "딴 일" not in allnames
        evs = httpx.get(base + "/api/tasks/bazaar").json()["events"]
        msg = [e for e in evs if e["kind"] == "message" and e["text"].startswith("[요청] 2차 교정")]
        assert len(msg) == 1, "보낸 쪽 SendMessage 와 받은 쪽 cross-session-message 가 한 사건"
        assert msg[0]["from"] == "바자르 계산기 교정과 덱 페이지 조율" and msg[0]["to"] == "bazaar-sim"
        assert [e["at"] for e in evs] == sorted(e["at"] for e in evs)
        kinds = {e["kind"] for e in evs}
        assert {"spawn", "cleanup", "message", "idle", "notice", "subagent_start", "subagent_end"} <= kinds
        assert not any("예전 백그라운드" in e["text"] for e in evs), "소통용의 task 창 이전 알림은 안 들어감"
        assert not any(e["text"] == "어긋난 판 분류 끝" for e in evs), "서브에이전트 끝 알림은 meta 의 끝 하나로"
        roles = httpx.get(base + "/api/tasks/bazaar").json()["task"]["roles"]
        assert [r["owns"] for r in roles] == ["sim/**", "data/**", "page/**"], "굵게(**) 빼기가 경로 glob 을 먹으면 안 됨"
        assert roles[0]["does"].startswith("계산기 교정(sim/engine.py")
        old = tree(base, "old-trial")
        assert {n["state"] for n in old.values()} == {"gone"} and old["ex-a"]["ended_at"]
        assert httpx.get(base + "/api/tasks/nope").status_code == 404
        h = httpx.get(base + "/api/monitor/health").json()
        assert h["agents_ok"] is True and h["unknown_lines_total"] == 2 and h["summarizer"]["kind"] == "haiku"


def test_shared_coordinator_split_by_task(data_dir, bundle):
    """소통용 하나가 task 9개(panel, panel2~9)를 맡은 모양 — askp5 결함 1·2 (진짜 기록 12개 task 에서 같은 줄이 반복).
    소통용 줄·사건·서브에이전트는 그 task 이름이나 그 task 세션 이름을 언급한 것만, task-notification 은 어느 task 사건도 아님."""
    app, summ = make(data_dir, bundle, gap=0.0)
    rp = Replayer(bundle, 0)
    coord = "여러 세션 운영 방식과 질문 패널 조율"
    panels = ["panel"] + [f"panel{k}" for k in range(2, 10)]
    with serve(app) as base:
        rows = {r["name"]: r for r in httpx.get(base + "/api/tasks").json()}
        lasts = [rows[p]["last_event"]["text"] for p in panels]
        assert not any("Background command" in x for x in lasts), lasts
        trees = {p: tree(base, p) for p in panels}
        keys = {trees[p][coord]["key"] for p in panels}
        assert len(keys) == 9, "소통용 단은 task 마다 다른 보기"
        for p in panels[1:]:
            c = trees[p][coord]
            assert p in c["last_tool"]["brief"], c["last_tool"]
            assert c["last_text"] is None, "소통용의 task 밖 글(허용 목록 확인)이 끝난 task 에 안 붙음"
            assert c["cost_usd"] is None and c["title"] is None, "세션 전체 비용·제목은 보기에 안 실음"
            assert "허용 목록 점검" not in trees[p] and "panel 개요 화면 평가" not in trees[p], p
        assert "panel 개요 화면 평가" in trees["panel"] and "허용 목록 점검" not in trees["panel"]
        assert trees["panel"]["panel-api"]["role"] == "모니터 서버 고치기", "역할 표가 짧은 이름(api)이어도 맡을 일이 붙음"
        assert trees["panel"]["panel 개요 화면 평가"]["parent_key"] == trees["panel"][coord]["key"]
        assert all(trees["panel3"][coord][k] == trees["panel4"][coord][k] for k in ("state", "started_at", "attach"))
        for p in panels:
            evs = httpx.get(f"{base}/api/tasks/{p}").json()["events"]
            assert not any("Background command" in e["text"] or "바꾼" in e["text"] for e in evs), p
        # 실시간: 소통용의 task 밖 일(백그라운드 명령 + 끝 알림)과 panel 일 — panel3 보기는 그대로, panel 보기만 자람
        before3 = tree(base, "panel3")[coord]
        before_p = len(tree(base, "panel")[coord]["tool_times"])
        ev = Events(base)
        for _ in range(9):
            rp.step()
            time.sleep(0.12)
        wait(lambda: len(tree(base, "panel")[coord]["tool_times"]) > before_p)
        after3 = tree(base, "panel3")[coord]
        assert (after3["tool_times"], after3["last_tool"], after3["last_text"]) == \
               (before3["tool_times"], before3["last_tool"], before3["last_text"])
        assert not any("Background command" in d["text"] or "바꾼" in d["text"] for d in ev.of("event"))
        # started_at 은 가짜 agents 가 쓸 때마다 '지금-2시간'으로 다시 적어서 움직인다 (세션 하나의 사실 — 보기와 무관)
        moved = [m for d in ev.of("node") if d["task"] == "panel3" and d["node"]["name"] == coord
                 for m in [{k: v for k, v in d["node"].items() if k != "started_at" and before3.get(k) != v}] if m]
        assert not moved, f"panel3 소통용 단은 안 바뀜: {moved}"
        # 요약: 보기마다 따로, 입력은 그 task 언급뿐
        k = tree(base, "panel")[coord]["key"]
        n0 = len(summ["haiku"].calls)
        assert httpx.post(f"{base}/api/monitor/summarize/{k}", json={}).status_code == 200
        # 화면(SSE)이 열려 있어 자동 요약도 같이 돈다 — 소통용 보기의 입력만 본다 (실시간 활동이 있는 보기는 panel 하나)
        prompt = [c for c in summ["haiku"].calls[n0:] if f"세션: {coord}" in c][-1]
        leak = [ln for ln in prompt.splitlines() if any(w in ln for w in ("바꾼", "Background", "허용 목록"))]
        assert "panel" in prompt and not leak, leak
        assert tree(base, "panel")[coord]["summary"]["text"]
        assert tree(base, "panel3")[coord]["summary"] is None or tree(base, "panel3")[coord]["summary"] != tree(base, "panel")[coord]["summary"]
        ev.close()


class _EnglishSummarizer(FakeSummarizer):
    def ask(self, prompt):
        self.calls.append(prompt)
        return json.dumps({k: "Fixing the overview screen" for k, _, _ in self.items(prompt)}), 0.01


def test_summary_must_be_korean(data_dir, bundle):
    """askp5 결함 3: 요약은 한국어만 — 영어가 오면 저장하지 않고 502, 비용은 상한 계산에 남는다."""
    eng = _EnglishSummarizer("haiku")
    app, _ = make(data_dir, bundle, summ={"haiku": eng, "local": FakeSummarizer("local", ok=False)})
    with serve(app) as base:
        key = tree(base, "youtube")["yt-stt"]["key"]
        r = httpx.post(f"{base}/api/monitor/summarize/{key}", json={})
        assert r.status_code == 502 and "한국어" in r.text
        assert tree(base, "youtube")["yt-stt"]["summary"] is None
        st = httpx.get(base + "/api/monitor/health").json()["summarizer"]
        assert st["spent_hour_usd"] >= 0.01 and "한국어" in st["reason"]
        assert "한국어로" in eng.calls[0]


def test_live_events_over_sse(data_dir, bundle):
    app, _ = make(data_dir, bundle)
    rp = Replayer(bundle, 0)
    with serve(app) as base:
        ev = Events(base)
        before = len(tree(base, "bazaar")["bazaar-sim"]["tool_times"])
        for _ in range(9):
            rp.step()
            time.sleep(0.15)
        ev.wait(lambda e: any(d["kind"] == "idle" for d in e.of("event")))
        # 상태 바뀜은 agents 를 다시 읽은 tick 에 나온다 — idle 사건과 같은 tick 이라는 보장이 없어 그 사건 자체를 기다린다
        # (12-13: 터미널 묶음이 붙어 tick 이 조금 길어지자 idle 직후에 읽으면 'working → blocked' 가 아직 없었다)
        ev.wait(lambda e: sum(1 for d in e.of("event") if d["kind"] == "state" and d["from"] == "bazaar-datasync") >= 2)
        got = ev.of("event")
        done_msg = [d for d in got if d["kind"] == "message" and d["text"].startswith("[완료] 4차 교정")]
        assert len(done_msg) == 1 and done_msg[0]["from"] == "bazaar-sim" and done_msg[0]["task"] == "bazaar"
        assert any(d["kind"] == "subagent_start" and d["task"] == "youtube" for d in got)
        assert any(d["kind"] == "subagent_end" and d["task"] == "youtube" for d in got)
        states = [d["text"] for d in got if d["kind"] == "state" and d["from"] == "bazaar-datasync"]
        assert states == ["blocked → working", "working → blocked"]
        nodes = [d for d in ev.of("node") if d["node"]["name"] == "bazaar-sim"]
        assert nodes and len(nodes[-1]["node"]["tool_times"]) > before, "도구 호출 시각이 자란다"
        assert any(d["task"]["name"] == "bazaar" for d in ev.of("task"))
        assert not any(d.get("task") == "old-trial" for d in got)
        t = tree(base, "bazaar")
        assert t["bazaar-datasync"]["state"] == "blocked" and time.time() - t["bazaar-datasync"]["state_since"] < 10
        ev.close()


def test_partial_line_truncation_and_task_files(data_dir, bundle):
    app, _ = make(data_dir, bundle)
    path = bundle / "projects" / "-home-fake-side-projects" / f"{sid_of('yt-stt')}.jsonl"
    with serve(app) as base:
        ev = Events(base)
        line = json.dumps({"type": "assistant", "timestamp": "2099-01-01T00:00:00.000Z",
                           "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                                    "input": {"description": "반쪽 줄 시험"}}]}}, ensure_ascii=False)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line[:30])
        time.sleep(0.4)
        assert tree(base, "youtube")["yt-stt"]["unknown_lines"] == 0, "덜 쓴 줄은 기다린다"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line[30:] + "\n")
        wait(lambda: tree(base, "youtube")["yt-stt"]["last_tool"]["brief"] == "반쪽 줄 시험")
        # 파일이 잘리면 처음부터 다시 읽는다 (죽지 않음)
        path.write_text(line + "\n", encoding="utf-8")
        time.sleep(0.4)
        assert httpx.get(base + "/api/tasks/youtube").status_code == 200
        # task 파일 추가 → task 줄 / 삭제 → removed
        (bundle / "tasks" / "new.md").write_text("# new — 새 task\n끝 조건: 없음\n소통용: 유튜브 소통\n", encoding="utf-8")
        ev.wait(lambda e: any(d["task"]["name"] == "new" for d in e.of("task")))
        assert "new" in [r["name"] for r in httpx.get(base + "/api/tasks").json()]
        (bundle / "tasks" / "new.md").unlink()
        ev.wait(lambda e: any(d["task"] == {"name": "new", "removed": True} for d in e.of("task")))
        assert httpx.get(base + "/api/tasks/new").status_code == 404
        ev.close()


def test_empty_and_missing_dirs(data_dir, tmp_path):
    calls = []
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tmp_path / "없음", projects_dir=tmp_path / "없음2",
                     agents=lambda: calls.append(1) or [], summarizers={}, replay=0)
    with serve(app) as base:
        assert httpx.get(base + "/api/tasks").json() == []
        h = httpx.get(base + "/api/monitor/health").json()
        assert h["summarizer"]["ok"] is False
        time.sleep(0.3)
        assert calls == [], "task 가 없으면 agents 도 안 부른다"


def test_agents_failure_keeps_serving(data_dir, bundle):
    good = fake_agents(bundle)
    state = {"fail": False}

    def agents():
        if state["fail"]:
            raise RuntimeError("가짜 실패")
        return good()

    app, _ = make(data_dir, bundle, agents=agents)
    app.state.monitor._agents_at = 0
    with serve(app) as base:
        assert tree(base, "bazaar")["bazaar-sim"]["state"] == "working"
        state["fail"] = True
        app.state.monitor._agents_at = 0
        wait(lambda: httpx.get(base + "/api/monitor/health").json()["agents_ok"] is False)
        h = httpx.get(base + "/api/monitor/health").json()
        assert "가짜 실패" in h["agents_error"]
        assert tree(base, "bazaar")["bazaar-sim"]["state"] == "working", "목록을 못 읽으면 상태는 그대로"


def test_restart_keeps_summary_and_coordinator(data_dir, bundle):
    app, summ = make(data_dir, bundle)
    with serve(app) as base:
        key = tree(base, "bazaar")["bazaar-sim"]["key"]
        r = httpx.post(f"{base}/api/monitor/summarize/{key}", json={})
        assert r.status_code == 200 and r.json()["summary"]["model"] == "fake-haiku"
    # 소통용이 agents 목록에서 사라져도 이름 → 세션 기억(SQLite)으로 기록을 찾는다
    rows = [r for r in fake_agents(bundle)() if r["name"] != "바자르 계산기 교정과 덱 페이지 조율"]
    app2, _ = make(data_dir, bundle, agents=lambda: rows)
    with serve(app2) as base:
        t = tree(base, "bazaar")
        assert t["bazaar-sim"]["summary"]["text"] == r.json()["summary"]["text"]
        assert t["바자르 계산기 교정과 덱 페이지 조율"]["state"] == "gone" and t["바자르 계산기 교정과 덱 페이지 조율"]["session_id"] == sid_of("바자르 계산기 교정과 덱 페이지 조율")
        assert t["바자르 계산기 교정과 덱 페이지 조율"]["last_tool"] is not None


def test_summarizer_schedule_cap_and_errors(data_dir, bundle):
    # 이름표(task 마다 한 번, 화면이 열리면 요약보다 먼저)는 이 시험에서 0원 — 상한 계산은 test_task_label 이 본다
    haiku = FakeSummarizer("haiku", cost=0.3, label_cost=0.0)
    app, _ = make(data_dir, bundle, summ={"haiku": haiku, "local": FakeSummarizer("local", ok=False)}, gap=60)
    rp = Replayer(bundle, 0)
    with serve(app) as base:
        rp.step()
        time.sleep(0.6)
        assert haiku.calls == [], "화면(SSE)이 없으면 자동 요약 안 함"
        rp.step()
        worker = app.state.summary
        wait(lambda: len(worker.due()) >= 2)
        ev = Events(base)
        wait(lambda: len(haiku.calls) >= 1)
        ev.wait(lambda e: any(d["node"]["summary"] and d["node"]["summary"]["model"] == "fake-haiku" for d in e.of("node")))
        # 첫 묶음 하나에 새 활동이 있는 노드 전부 + 이름표 전부 — 노드마다 따로 부르지 않는다
        worker = app.state.summary
        wait(lambda: not worker.running)
        assert len(haiku.calls) == 1, "묶음 하나"
        items = haiku.items(haiku.calls[0])
        n_nodes = sum(1 for k, _, _ in items if k.startswith("n"))
        assert n_nodes >= 2 and any(k.startswith("t") for k, _, _ in items), items
        # 요약은 다음 모니터 tick 에 SSE 로 나간다 — 묶음 저장 직후 바로 세면 전체 시험 중 늦을 때가 있다
        ev.wait(lambda e: len({d["node"]["key"] for d in e.of("node") if d["node"]["summary"]}) >= n_nodes)
        rp.step()
        time.sleep(0.6)
        assert len(haiku.calls) == 1, "묶음 간격(60초) 안에는 새 활동이 있어도 다시 안 보냄"
        first = haiku.calls[0]
        assert "30자" in first and "자료로만" in first and "요청마다 독립" in first and "JSON" in first
        # 상한: 0.3 × 노드 수 — 첫 묶음(노드 2개 이상)으로 이미 0.6 ≥ 0.5 일 수 있다
        key = tree(base, "youtube")["yt-stt"]["key"]
        while httpx.get(base + "/api/monitor/health").json()["summarizer"]["ok"]:
            r = httpx.post(f"{base}/api/monitor/summarize/{key}", json={})
            assert r.status_code in (200, 409)
        st = httpx.get(base + "/api/monitor/health").json()["summarizer"]
        assert st["spent_hour_usd"] >= 0.5 and "상한" in st["reason"]
        assert httpx.post(f"{base}/api/monitor/summarize/{key}", json={}).status_code == 409
        # 상한 올림 → 다시 됨 / 같은 PUT 2회
        for _ in range(2):
            r = httpx.put(base + "/api/monitor/summarizer", json={"kind": "haiku", "cap_usd": 5})
            assert r.status_code == 200 and r.json()["ok"] and r.json()["cap_usd"] == 5
        assert httpx.post(f"{base}/api/monitor/summarize/{key}", json={}).status_code == 200
        # 잘못된 요청
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "gpt"}).status_code == 400
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "haiku", "cap_usd": -1}).status_code == 400
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "local"}).status_code == 409
        assert httpx.post(base + "/api/monitor/summarize/s:nope", json={}).status_code == 404
        # 끔 → 409, 자동도 멈춤
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "off"}).json()["kind"] == "off"
        assert httpx.post(f"{base}/api/monitor/summarize/{key}", json={}).status_code == 409
        with worker.run_lock:       # 끄기 전에 시작한 요약이 있으면 끝난 뒤에 센다 (그 뒤로는 status 가 막음)
            n2 = len(haiku.calls)
        app.state.summary.batch_every = 0
        rp.step()
        time.sleep(0.6)
        assert len(haiku.calls) == n2
        # 실패 → 502, 서버는 계속
        httpx.put(base + "/api/monitor/summarizer", json={"kind": "haiku"})
        haiku.fail = True
        assert httpx.post(f"{base}/api/monitor/summarize/{key}", json={}).status_code == 502
        assert httpx.get(base + "/api/tasks").status_code == 200
        ev.close()
    # 고른 요약기·상한은 재시작 뒤에도
    app2, _ = make(data_dir, bundle)
    assert app2.state.summary.kind == "haiku" and app2.state.summary.cap == 5


# 띄워 둔 haiku 프로세스(stream-json)의 명령·다시 띄우기·잠금은 tests/test_summary_batch.py


def test_guard(data_dir, bundle):
    app, _ = make(data_dir, bundle)
    with serve(app) as base:
        port = base.rsplit(":", 1)[1]

        def code(method="GET", path="/api/tasks", **kw):
            return httpx.request(method, base + path, **kw).status_code

        assert code(headers={"Host": "evil.example"}) == 403, "DNS 재바인딩"
        assert code(headers={"Host": f"evil.example:{port}"}) == 403
        assert code(headers={"Host": "127.0.0.1:1"}) == 403
        assert code(headers={"Origin": "https://evil.example"}) == 403
        assert code(headers={"Origin": "null"}) == 403
        assert code(headers={"Origin": f"http://127.0.0.1:{int(port) + 1}"}) == 403
        assert code(headers={"Sec-Fetch-Site": "cross-site"}) == 403
        assert code("POST", "/api/threads", content=b'{"question":"x"}', headers={"Content-Type": "text/plain"}) == 415
        assert code("POST", "/api/threads", content=b"question=x",
                    headers={"Content-Type": "application/x-www-form-urlencoded"}) == 415
        assert code("PUT", "/api/memo", content=b'{"text":"x"}', headers={"Content-Type": "text/plain"}) == 415
        assert code("POST", "/api/threads", json={"question": "x"}, headers={"Origin": "https://evil.example"}) == 403
        with httpx.stream("GET", base + "/api/events", headers={"Origin": "https://evil.example"}) as r:
            assert r.status_code == 403, "SSE 도 같은 검사"
        assert code("GET", "/") in (200, 503) and code(headers={"Host": "evil.example"}, path="/") == 403
        # 허용: Origin 없는 클라이언트 · 같은 출처 브라우저 · localhost
        assert code() == 200
        assert code(headers={"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}) == 200
        assert code(headers={"Origin": f"http://localhost:{port}"}) == 200
        assert httpx.get(f"http://localhost:{port}/api/tasks").status_code == 200
        assert code("PUT", "/api/memo", json={"text": "메모"}, headers={"Origin": f"http://127.0.0.1:{port}"}) == 200


N_THREADS, N_EACH = 4, 25


def test_concurrent_requests_share_one_db(data_dir, bundle):
    """DB 연결 하나를 API·실행 스레드·모니터·요약기가 함께 쓴다 — lock 밖 execute 가 있으면 500·방금 만든 대화 404 (askp2-ui 재현)."""
    import threading
    from session_dashboard.backends import FakeBackend
    app = create_app(data_dir, backends={"claude": FakeBackend("claude", delay=0.005), "local": FakeBackend("local")},
                     sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=fake_agents(bundle), summarizers={"haiku": FakeSummarizer("haiku", cost=0.0)},
                     monitor_poll=0.05, summary_gap=0, replay=0.2)
    app.state.summary.every = 0.05
    app.state.monitor.agents_every = 0.05
    errs: list[str] = []
    with serve(app) as base:
        ev = Events(base)                    # 화면이 있어야 요약기도 돈다 (DB 를 같이 씀)

        def worker(k):
            with httpx.Client() as c:
                for i in range(N_EACH):
                    r = c.post(base + "/api/threads", json={"question": f"동시 {k}-{i} [n=24]", "context": "none"})
                    if r.status_code != 201:
                        errs.append(f"POST {r.status_code}")
                        continue
                    for path in (f"/api/threads/{r.json()['id']}", "/api/memo", "/api/tasks/bazaar"):
                        g = c.get(base + path)
                        if g.status_code != 200:
                            errs.append(f"{path} {g.status_code}")

        ts = [threading.Thread(target=worker, args=(k,)) for k in range(N_THREADS)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        ev.close()
    assert errs == []


LOCK_EXEMPT = {"__init__", "_start"}       # __init__: 스레드가 생기기 전 / _start: 부르는 곳(create_thread·add_message)이 lock 을 쥠


def db_calls_outside_lock(source: str) -> list[tuple[int, str]]:
    import ast
    bad = []

    def walk(node, locked, fn):
        for ch in ast.iter_child_nodes(node):
            lk, name = locked, fn
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lk, name = False, ch.name
            if isinstance(ch, ast.With) and any("lock" in ast.unparse(i.context_expr) for i in ch.items):
                lk = True
            if (isinstance(ch, ast.Call) and isinstance(ch.func, ast.Attribute) and ch.func.attr in ("execute", "executescript")
                    and "db" in ast.unparse(ch.func.value) and not lk and name not in LOCK_EXEMPT):
                bad.append((ch.lineno, name))
            walk(ch, lk, name)

    walk(ast.parse(source), False, None)
    return bad


def test_db_calls_hold_lock():
    """동시 요청 E2E 는 확률이라 고치기 전 모양을 늘 잡지 못한다 (12-12 실측: 8스레드×40 에서도 통과) → 정책을 구문으로 본다."""
    from pathlib import Path
    import session_dashboard
    for f in sorted(Path(session_dashboard.__file__).parent.glob("*.py")):
        assert db_calls_outside_lock(f.read_text(encoding="utf-8")) == [], f.name
    before = 'class S:\n    def get_memo(self):\n        return self.db.execute("select 1").fetchone()\n'
    assert db_calls_outside_lock(before) == [(3, "get_memo")], "고치기 전 모양은 걸려야 한다"
    _start_called_under_lock()


def _start_called_under_lock():
    import ast, inspect
    from session_dashboard import service
    tree = ast.parse(inspect.getsource(service))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name != "_start":
            for w in ast.walk(fn):
                if isinstance(w, ast.Call) and ast.unparse(w.func) == "self._start":
                    withs = [n for n in ast.walk(fn) if isinstance(n, ast.With) and "lock" in ast.unparse(n.items[0].context_expr)
                             and any(c is w for c in ast.walk(n))]
                    assert withs, f"{fn.name} 가 lock 밖에서 _start 를 부름"


def test_fresh_bg_session_is_not_blocked():
    """막 띄워 첫 입력을 기다리는 bg 세션(state=blocked, status=idle)은 막힘이 아니다 — 승인 대기만 막힘 (2026-12-12 실측 모양)."""
    from session_dashboard.monitor import agent_state
    assert agent_state({"state": "blocked", "status": "idle"}) == "idle"
    assert agent_state({"state": "blocked", "status": "waiting", "waitingFor": "permission prompt"}) == "blocked"
    assert agent_state({"state": "working", "status": "busy"}) == "working"
