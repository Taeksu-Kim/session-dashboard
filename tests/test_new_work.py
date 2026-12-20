"""'새 작업' E2E — task 없이 bg 소통용을 띄우고, 그 세션이 task 파일을 만들면 그 task 로 옮겨 붙는다 (tasks/askp6.md).

실제 uvicorn + 가짜 claude(`fake_term --bg`, 가짜 묶음의 agents 에 줄을 더함). 같은 data-dir·묶음으로 서버를 다시 띄워 재시작을 본다.
부정 케이스: 토큰 없음 / '-' 로 시작하는 첫 지시 / 모르는 모델·모드 / 이미 쓰는 이름(작업 세션·옛 소통용·시작 중) / 같은 요청 2회 /
이름이 바뀐 세션(지금 이름·띄운 이름 어느 쪽으로 적어도) / 재시작 / 빼기 / 빼기 2회 / 모양 틀린 id.
"""
from __future__ import annotations

import json
import time

import httpx
from websockets.sync.client import connect

from session_dashboard import create_app
from session_dashboard.fake_monitor import build, fake_agents
from session_dashboard.summarizer import FakeSummarizer
from session_dashboard.term import TermManager
from conftest import Events, serve
from test_term import read_until, token_of, ws_url


def make(data_dir, bundle, log=None):
    term = TermManager.fake(data_dir, bundle)
    if log:
        term.env_extra["ASKP_FAKE_LAUNCH_LOG"] = str(log)
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=fake_agents(bundle), summarizers={"haiku": FakeSummarizer("haiku")}, monitor_poll=0.1,
                     replay=0, term=term)
    app.state.monitor.agents_every = 0.05
    return app


def wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("기다린 상태가 안 옴")


def pend(base):
    return {p["id"]: p for p in httpx.get(base + "/api/pending").json()}


def write_task(bundle, name, coord):
    (bundle / "tasks" / f"{name}.md").write_text(
        f"# {name} — 새 작업 시험\n끝 조건: 파일 하나\n소통용: {coord}\n\n## 역할\n\n## 결정\n\n## 상태\n\n## 세션\n", encoding="utf-8")


def rename(bundle, bg_id, new):
    p = bundle / "extra_agents.json"
    rows = json.loads(p.read_text(encoding="utf-8"))
    for r in rows:
        if r["id"] == bg_id:
            r["name"] = new
    p.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def test_new_work_pending_claim_restart(data_dir, tmp_path):
    bundle = build(tmp_path / "bundle")
    log = tmp_path / "launch.jsonl"
    app = make(data_dir, bundle, log)
    with serve(app) as base:
        port = int(base.rsplit(":", 1)[1])
        tok = token_of(base)
        h = {"x-askp-term-token": tok}
        url = base + "/api/term/new"
        ev = Events(base)
        # 거부
        assert httpx.post(url, json={}).status_code == 403
        assert httpx.post(url, json={"prompt": "-model opus", "bundle": "시험 묶음"}, headers=h).status_code == 400
        assert httpx.post(url, json={"prompt": "  --dangerously-skip-permissions", "bundle": "시험 묶음"}, headers=h).status_code == 400
        assert httpx.post(url, json={"model": "gpt-5", "bundle": "시험 묶음"}, headers=h).status_code == 400
        assert httpx.post(url, json={"mode": "bypassPermissions", "bundle": "시험 묶음"}, headers=h).status_code == 400
        assert httpx.post(url, json={"name": "a b", "bundle": "시험 묶음"}, headers=h).status_code == 400
        assert httpx.post(url, json={"prompt": "x" * 4001, "bundle": "시험 묶음"}, headers=h).status_code == 400
        # 묶음 없음·빈칸·41자·줄바꿈 → 400 (묶음은 필수 — 12-19 묶음 재정의)
        for bad in ({}, {"bundle": "   "}, {"bundle": "가" * 41}, {"bundle": "a\nb"}, {"bundle": 3}):
            r = httpx.post(url, json=bad, headers=h)
            assert r.status_code == 400 and "묶음" in r.json()["detail"], (bad, r.text)
        assert httpx.post(url, json={"name": "bazaar-sim"}, headers=h).status_code == 409        # 작업 세션 이름
        coord = app.state.monitor.get_task("bazaar")["task"]["coordinator"]
        assert httpx.post(url, json={"name": coord}, headers=h).status_code == 409               # 옛 소통용 이름
        assert not log.exists(), "거부한 요청이 claude 를 불렀음"
        assert pend(base) == {}

        # 띄움: 이름 없음 → 자동 이름 / 이름·첫 지시·모델·모드
        r1 = httpx.post(url, json={"bundle": "시험 묶음"}, headers=h, timeout=30)
        assert r1.status_code == 201, r1.text
        auto = r1.json()
        assert auto["name"].startswith("work-") and auto["task"] is None and auto["bundle"] == "시험 묶음"
        r2 = httpx.post(url, json={"name": "kick", "prompt": "  작은 일 하나 — 파일 쓰고 끝  ", "model": "haiku", "mode": "auto", "bundle": "  킥   묶음 "},
                        headers=h, timeout=30)
        assert r2.status_code == 201, r2.text
        kid = r2.json()["id"]
        assert httpx.post(url, json={"name": "kick", "bundle": "시험 묶음"}, headers=h).status_code == 409             # 같은 요청 2회
        argv = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        assert argv[0] == ["--bg", "-n", auto["name"]]
        assert argv[1] == ["--bg", "-n", "kick", "--model", "haiku", "--permission-mode", "auto", "작은 일 하나 — 파일 쓰고 끝"]
        p = wait(lambda: (lambda d: d if kid in d and d[kid]["attach"]["ok"] else None)(pend(base)))
        assert set(p) == {auto["id"], kid}
        assert p[kid]["prompt"] == "작은 일 하나 — 파일 쓰고 끝" and p[kid]["model"] == "haiku" and p[kid]["state"] == "idle"
        assert p[kid]["bundle"] == "킥 묶음"                                                       # 빈칸은 하나로
        assert list(p)[0] == kid                                                                   # 새것이 위
        assert any(n == "pending" for n, _ in ev.items)
        # task 가 없어도 붙는다
        with connect(ws_url(base, tok, kid), origin=f"http://127.0.0.1:{port}") as ws:
            read_until(ws, f"가짜 claude attach {kid}")

        # 이름이 바뀐 뒤 지금 이름으로 task 를 적음 → 그 task 소통용으로 옮김, 단에 붙을 수 있음
        rename(bundle, kid, "kick 제목")
        write_task(bundle, "newt", "kick 제목")
        wait(lambda: kid not in pend(base))
        tr = httpx.get(base + "/api/tasks/newt").json()["tree"]
        c = next(n for n in tr if n["kind"] == "coordinator")
        assert c["attach"] == {"ok": True, "id": kid, "why": None} and c["name"] == "kick 제목"
        assert auto["id"] in pend(base)                                                           # 다른 것은 그대로
        # 묶음: 줄이 없는 task 는 띄울 때 고른 묶음에 든다
        hb = httpx.get(base + "/api/hub").json()
        tn = next(b for b in hb["bundles"] if b["key"] == "t:newt")
        assert tn["parent"] == "b:킥 묶음", tn["parent"]
        assert {"킥 묶음", "시험 묶음"} <= set(hb["bundle_names"])

        # 띄운 이름으로 적었는데 agents 이름은 바뀐 경우도 id 로 이어짐
        rename(bundle, auto["id"], "자동 제목")
        write_task(bundle, "newt2", auto["name"])
        wait(lambda: auto["id"] not in pend(base))
        c2 = next(n for n in httpx.get(base + "/api/tasks/newt2").json()["tree"] if n["kind"] == "coordinator")
        assert c2["attach"]["id"] == auto["id"]

        r3 = httpx.post(url, json={"name": "later", "bundle": "시험 묶음"}, headers=h, timeout=30)
        lid = r3.json()["id"]
        wait(lambda: lid in pend(base))

    # 재시작: 시작 중 세션은 남고, 옮겨 간 것은 다시 안 나타난다
    app2 = make(data_dir, bundle)
    with serve(app2) as base:
        p = wait(lambda: (lambda d: d if lid in d and d[lid]["attach"]["ok"] else None)(pend(base)))
        assert set(p) == {lid}
        h = {"x-askp-term-token": token_of(base)}
        port = int(base.rsplit(":", 1)[1])
        with connect(ws_url(base, h["x-askp-term-token"], lid), origin=f"http://127.0.0.1:{port}") as ws:   # 재시작 뒤에도 붙음
            read_until(ws, f"가짜 claude attach {lid}")
        assert httpx.post(f"{base}/api/pending/{lid}/dismiss", json={}).status_code == 403
        assert httpx.post(f"{base}/api/pending/zz/dismiss", json={}, headers=h).status_code == 404
        assert httpx.post(f"{base}/api/pending/{lid}/dismiss", json={}, headers=h).status_code == 200
        assert httpx.post(f"{base}/api/pending/{lid}/dismiss", json={}, headers=h).status_code == 404   # 2회
        assert pend(base) == {}
        assert httpx.post(f"{base}/api/pending/{kid}/dismiss", json={}, headers=h).status_code == 404   # 옮겨 간 것은 못 뺌

    app3 = make(data_dir, bundle)
    with serve(app3) as base:
        time.sleep(0.5)
        assert pend(base) == {}                                                                    # 뺀 것은 재시작 뒤에도 빠짐


def test_new_work_manage(data_dir, tmp_path):
    """'관리 세션으로 시작' (12-19 "대시보드에서 프로젝트 추가하면 관리자 세션이 인터뷰하고 … 알아서 정하면서 진행") — 고정 지시를
    --append-system-prompt 로 붙인다: manage.md 경로, task 파일 `관리: <이름>`·`묶음: <프로젝트>`, 묻는 길. 첫 지시가 비면 목표부터 묻게.
    manage 가 없거나 true 가 아니면(문자열 "true" 포함) 붙이지 않는다 — API 는 opt-in. 그 세션이 `관리:` 로 task 를 쓰면 그 프로젝트로 옮겨 붙는다."""
    bundle = build(tmp_path / "bundle")
    log = tmp_path / "launch.jsonl"
    app = make(data_dir, bundle, log)
    with serve(app) as base:
        h = {"x-askp-term-token": token_of(base)}
        url = base + "/api/term/new"
        r = httpx.post(url, json={"name": "mg1", "bundle": "관리 시험", "manage": True, "prompt": "계산기 고치기"}, headers=h, timeout=30)
        assert r.status_code == 201, r.text
        r = httpx.post(url, json={"name": "mg2", "bundle": "관리 시험", "manage": True}, headers=h, timeout=30)
        assert r.status_code == 201, r.text
        r = httpx.post(url, json={"name": "mg3", "bundle": "관리 시험", "manage": "true", "prompt": "그냥"}, headers=h, timeout=30)
        assert r.status_code == 201, r.text
        argv = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        a1, a2, a3 = argv
        i = a1.index("--append-system-prompt"); sysp = a1[i + 1]
        assert a1[-1] == "계산기 고치기"
        for want in ("관리: mg1", "묶음: 관리 시험", "manage.md", str(bundle / "tasks"), "[정할 것]"):
            assert want in sysp, want
        assert "--append-system-prompt" in a2 and "핵심 목표" in a2[-1]                 # 첫 지시가 비면 목표부터 묻게
        assert "--append-system-prompt" not in a3                                          # opt-in: true 만
        assert a1[a1.index("--model") + 1] == "opus" and a1[a1.index("--effort") + 1] == "xhigh"     # 관리 세션 기본 opus xhigh
        assert "--effort" not in a3 and "--model" not in a3
        assert httpx.post(url, json={"bundle": "관리 시험", "effort": "max"}, headers=h).status_code == 400
        # 그 세션이 `관리:` 로 task 를 쓰면 그 task 로 옮겨 가고, 프로젝트는 '관리 시험'
        (bundle / "tasks" / "mgtask.md").write_text("# mgtask — 시험\n끝 조건: 인터뷰 중\n관리: mg1\n묶음: 관리 시험\n\n## 정책\n\n## 결정\n\n## 상태\n",
                                                   encoding="utf-8")
        hb = wait(lambda: (lambda x: x if any(b["key"] == "t:mgtask" and b.get("parent") == "b:관리 시험" for b in x["bundles"]) else None)(
            httpx.get(base + "/api/hub").json()), 15)
        assert hb
        wait(lambda: not any(v["name"] == "mg1" for v in pend(base).values()), 15)        # 옮겨 간 세션은 '시작 중'에서 빠짐
