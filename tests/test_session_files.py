"""세션 파일 직접 읽기 + `claude agents` 드문 보충 (tasks/askpanel-session-files.md).

- SessionFiles: 진짜 /proc 로 살아 있음을 본다 (이 시험 프로세스·자식 sleep 의 pid). 가짜는 없음.
- 호출 횟수: 가짜 agents 함수 + 모의 시계로 10분(600 tick)을 돌려 agents 를 몇 번 부르는지 센다.
  ✗ "보충"이 사실상 매 갱신마다 불림 → 화면 있고 + bg 있을 때 + 60초에 1번 이하인지 숫자로.
- API: 세션 파일 방식 서버가 화면 없이 agents 를 안 부름 / 형식이 깨지면 health 에 알림 한 줄.
부정 케이스: 죽은 pid 파일 · pid 재사용(procStart 다름) · 깨진 JSON(한 번은 봐줌, 두 번이면 문제) · 필수 칸 없음 · 옛 형식(이름·상태 없음) ·
같은 세션 id 두 파일 · 상태 파일 없는 bg · 다른 pid 공간 · 폴더 없음 · poke 를 계속 불러도 agents 안 늘어남.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import types
from pathlib import Path

import httpx
import pytest

from session_dashboard import create_app
from session_dashboard import monitor as monitor_mod
from session_dashboard.monitor import Monitor
from session_dashboard.session_files import SessionFiles, SessionScan, own_pid_space, proc_start
from conftest import Events, serve


def write_session(d: Path, pid: int, **kw) -> dict:
    row = {"pid": pid, "sessionId": kw.pop("sessionId", f"{pid:08d}-0000-4000-8000-000000000000"), "cwd": "/tmp",
           "startedAt": 1_797_000_000_000, "procStart": kw.pop("procStart", proc_start(pid)), "version": "2.1.346",
           "peerProtocol": 1, "kind": "interactive", "entrypoint": "cli", "status": "idle", "name": f"세션 {pid}", **kw}
    (d / f"{pid}.json").write_text(json.dumps(row, ensure_ascii=False))
    return row


@pytest.fixture
def child():
    p = subprocess.Popen(["sleep", "60"])
    yield p.pid
    p.kill()
    p.wait()


@pytest.fixture
def dirs(tmp_path):
    s, j = tmp_path / "sessions", tmp_path / "jobs"
    s.mkdir()
    j.mkdir()
    return s, j


def test_files_alive_dead_reuse_and_shape(dirs, child):
    s, j = dirs
    me = os.getpid()
    write_session(s, me, kind="bg", jobId="abcd1234", name="bg-일꾼", status="busy",
                  pidDomain=f"linux:x:{own_pid_space()}", waitingFor="permission prompt")
    (j / "abcd1234").mkdir()
    (j / "abcd1234" / "state.json").write_text(json.dumps({"state": "blocked", "providerEnv": {"X": "비밀"}}))
    write_session(s, os.getppid(), procStart="1")                         # pid 재사용: 시작 시각이 다름
    write_session(s, 4_194_000)                                           # 죽은 pid
    (s / "4194001.json").write_text("{깨짐")                               # 죽은 pid 의 깨진 파일은 무시
    old = {"pid": child, "sessionId": "old-0000", "cwd": "/x", "startedAt": 1, "procStart": proc_start(child),
           "version": "2.0.0", "peerProtocol": 1, "kind": "interactive", "entrypoint": "cli"}     # 옛 형식: 이름·상태 없음
    (s / f"{child}.json").write_text(json.dumps(old))
    (s / f"{me}.abc.key").write_text("{}")                                # .key 파일은 안 읽음
    scan = SessionFiles(s, j)()
    assert scan.ok and scan.problem == "" and scan.files == 5 and scan.bg_live == 1
    rows = {r["sessionId"]: r for r in scan.rows}
    assert set(rows) == {f"{me:08d}-0000-4000-8000-000000000000", "old-0000"}
    bg = rows[f"{me:08d}-0000-4000-8000-000000000000"]
    assert bg == {"pid": me, "cwd": "/tmp", "startedAt": 1_797_000_000_000, "name": "bg-일꾼", "status": "busy",
                  "waitingFor": "permission prompt", "sessionId": bg["sessionId"], "kind": "background",
                  "id": "abcd1234", "state": "blocked"}, "agents 모양 (kind bg→background, jobId→id, 상태 파일의 state만)"
    assert rows["old-0000"] == {"pid": child, "cwd": "/x", "startedAt": 1, "sessionId": "old-0000", "kind": "interactive"}
    assert SessionFiles(s, j)().rows == scan.rows, "같은 입력 2회"


def test_files_problems(dirs, child, tmp_path):
    s, j = dirs
    assert not SessionFiles(tmp_path / "없음", j)().ok
    p = s / f"{child}.json"
    f = SessionFiles(s, j)
    p.write_text('{"pid": ')                           # 쓰는 도중일 수 있다 → 한 번은 봐준다
    assert f().ok
    sc = f()
    assert not sc.ok and "JSON 아님" in sc.problem, "두 번 잇따라 깨지면 문제"
    write_session(s, child)
    assert f().ok, "고쳐지면 바로 돌아옴"
    row = json.loads(p.read_text())
    del row["procStart"]
    p.write_text(json.dumps(row))
    f()
    assert "procStart" in f().problem
    write_session(s, child, pidDomain="linux:y:pid:[1]")
    assert "다른 pid 공간" in f().problem
    write_session(s, child, kind="bg", jobId="nostate1")
    sc = f()
    assert sc.ok and sc.no_state == [f"세션 {child}"] and "state" not in sc.rows[0], "상태 파일 없는 bg — 보충이 채울 몫"
    write_session(s, os.getpid(), sessionId="same", startedAt=1)
    write_session(s, child, sessionId="same", startedAt=2)
    assert [r["pid"] for r in f().rows] == [child], "같은 세션 id(재개) 두 파일이 살아 있으면 늦게 시작한 쪽"


# ── 호출 횟수 (모의 시계 10분) ──────────────────────────────

TASK = """# t — 시험 task
소통용: 소통

## 세션
- 2026-12-13 08:00 띄움 `일꾼` (id abcdef12) — 시험
"""


def _rows(bg: bool) -> list[dict]:
    rows = [{"pid": 1, "sessionId": "c0000000-0000-4000-8000-000000000000", "name": "소통", "kind": "interactive", "status": "busy"}]
    if bg:
        rows.append({"pid": 2, "sessionId": "abcdef12-0000-4000-8000-000000000000", "name": "일꾼", "kind": "background",
                     "id": "abcdef12", "status": "busy", "state": "working"})
    return rows


def simulate(tmp_path, monkeypatch, *, bg=True, viewers=True, ok=True, poke=False, secs=600, viewers_from=0, no_state=True):
    """no_state=True: bg 상태 파일을 못 읽은 모양 (보충이 필요한 유일한 경우). False 면 상태 파일에서 읽음 → 보충 0."""
    clock = [1_800_000_000.0]
    monkeypatch.setattr(monitor_mod, "time", types.SimpleNamespace(time=lambda: clock[0], strftime=time.strftime,
                                                                   localtime=time.localtime))
    tasks = tmp_path / f"tasks-{bg}-{viewers}-{ok}-{poke}-{viewers_from}-{no_state}"
    tasks.mkdir()
    t0 = clock[0]
    # 기록 파일이 있어야 목록에 없는 세션도 같은 노드(s:<세션 id>)가 된다 — 없으면 n:<이름> 노드로 갈라져 가짜 상태 사건 시험이 헛통과했다
    rec = tmp_path / "projects" / "-x" / "abcdef12-0000-4000-8000-000000000000.jsonl"
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.touch()
    (tasks / "t.md").write_text(TASK, encoding="utf-8")
    calls = []

    def agents():
        calls.append(clock[0])
        return _rows(bg)

    def files():
        return SessionScan(_rows(bg), bg_live=int(bg), no_state=["일꾼"] if bg and no_state else []) if ok else \
            SessionScan([], ok=False, problem="1.json: 필수 칸 없음 pid")

    mon = Monitor(tasks, tmp_path / "projects", agents, lambda *_: None, scanner=False, sessions=files,
                  has_viewers=lambda: viewers and clock[0] - t0 >= viewers_from)
    for _ in range(secs):
        mon.poke() if poke else mon.tick()
        clock[0] += 1.0
    return mon, calls


def test_supplement_rate_10min(tmp_path, monkeypatch):
    mon, calls = simulate(tmp_path, monkeypatch)
    assert len(calls) == 10, f"화면 + bg: 60초에 1번 → 10분에 10번 (실제 {len(calls)})"
    assert all(b - a >= 60 for a, b in zip(calls, calls[1:]))
    assert mon.sessions_status()["agents_calls"] == 10 and mon.sessions_status()["source"] == "files"
    w = mon.nodes["s:abcdef12-0000-4000-8000-000000000000"]
    assert w.state == "working" and w.bg_id == "abcdef12", "위층은 그대로 — 파일 줄로 상태·붙기 id 를 정함"
    assert simulate(tmp_path, monkeypatch, poke=True)[1].__len__() == 10, "poke(새 세션 띄운 직후)를 매 초 불러도 그대로"
    assert simulate(tmp_path, monkeypatch, bg=False)[1] == [], "bg 세션이 없으면 0번"
    assert simulate(tmp_path, monkeypatch, viewers=False)[1] == [], "화면이 없으면 0번"
    mon, calls = simulate(tmp_path, monkeypatch, no_state=False)
    assert calls == [], "bg 상태를 상태 파일에서 읽었으면 화면 + bg 여도 0번 (진짜 claude 실행 0)"
    assert mon.nodes["s:abcdef12-0000-4000-8000-000000000000"].state == "working"


def test_task_folder_every_5s(tmp_path, monkeypatch):
    """task 폴더(/mnt/d) 읽기는 5초마다 — 10분 = 120번 (예전엔 매 tick 600번). poke(새 세션 줄을 쓴 직후)는 바로 읽는다."""
    # 인스턴스별로 센다 — 클래스를 바꾸므로 앞 시험에서 끈 서버의 감시 스레드가 아직 돌면 그 호출까지 섞였다 (12-19 전체 실행에서 1번 실패)
    n: dict[int, int] = {}
    orig = Monitor._scan_tasks

    def counted(self):
        n[id(self)] = n.get(id(self), 0) + 1
        return orig(self)
    monkeypatch.setattr(Monitor, "_scan_tasks", counted)
    mon, _ = simulate(tmp_path, monkeypatch, secs=600)
    assert n.get(id(mon)) == 120, n
    mon, _ = simulate(tmp_path, monkeypatch, secs=10, poke=True)
    assert n.get(id(mon)) == 10, "poke 는 간격을 건너뛰고 바로"


def test_bad_format_falls_back_rarely(tmp_path, monkeypatch):
    mon, calls = simulate(tmp_path, monkeypatch, ok=False)
    st = mon.sessions_status()
    assert len(calls) == 10 and st["source"] == "agents" and "필수 칸 없음" in st["note"], "형식이 다르면 agents 로 — 같은 간격, 알림 한 줄"
    assert mon.nodes["s:abcdef12-0000-4000-8000-000000000000"].state == "working"
    assert simulate(tmp_path, monkeypatch, ok=False, viewers=False)[1] == []
    # 켤 때 화면이 없어 목록을 아직 모름 → 화면이 열려 첫 호출 — 그 사이 '정리됨 → 일하는 중' 같은 가짜 상태 사건이 없어야 (12-13 캡처에서 발견)
    mon, calls = simulate(tmp_path, monkeypatch, ok=False, viewers_from=30, secs=40)
    assert len(calls) == 1
    w = mon.nodes["s:abcdef12-0000-4000-8000-000000000000"]
    assert w.state == "working" and [e for e in w.events if e["kind"] == "state"] == []


def test_supplement_fills_missing_bg_state(tmp_path, monkeypatch):
    """파일에서 bg 상태를 못 읽었을 때만 보충 값을 쓴다 (살아 있음·이름·status 는 파일 쪽)."""
    mon, _ = simulate(tmp_path, monkeypatch, secs=1)
    file_rows = [{**r, "name": "새 이름"} for r in _rows(True)]
    del file_rows[1]["state"]
    merged = mon._merge(file_rows, mon._supp_at + 1)
    assert merged[1]["state"] == "working" and merged[1]["name"] == "새 이름"
    assert mon._merge(file_rows, mon._supp_at + 1000)[1].get("state") is None, "오래된 보충은 안 씀"


def test_jobs_end_reason_and_intent(dirs, child, tmp_path, data_dir):
    """bg 상태 파일 → 끝난 까닭(failed·stopped 의 detail) · 맡은 일 칸이 비면 intent 첫 줄 · working detail 은 화면엔 안 싣고 요약 입력으로.
    목록에 없는(끝난) bg 도 상태 파일의 sessionId 로 찾는다. 깨진 상태 파일은 건너뜀."""
    s, j = dirs
    sid_w, sid_f = f"{child:08x}"[-8:] + "-0000-4000-8000-000000000000", "deadbeef-0000-4000-8000-000000000000"
    write_session(s, child, kind="bg", jobId="job00001", name="일꾼", status="busy", sessionId=sid_w)
    for job, sid, st, detail in (("job00001", sid_w, "working", "Reading UI summary rendering sections"),
                                 ("job00002", sid_f, "failed", "API Error: Unable to read managed policy settings, EIO /mnt/c/x " + "y" * 300),
                                 ("job00003", "", "stopped", "stopped")):
        (j / job).mkdir()
        (j / job / "state.json").write_text(json.dumps({"state": st, "detail": detail, "sessionId": sid,
                                                        "intent": "tasks/x.md 를 읽고 진행\n둘째 줄", "updatedAt": 1}))
    (j / "job00004").mkdir()
    (j / "job00004" / "state.json").write_text("{깨짐")
    files = SessionFiles(s, j)
    sc = files()
    assert sc.ok and sc.no_state == [] and sc.rows[0]["state"] == "working"
    assert set(sc.jobs) == {sid_w, sid_f} and sc.jobs[sid_f]["state"] == "failed"
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "t.md").write_text("# t — 시험\n소통용: 없는소통\n\n## 세션\n"
                                f"- 2026-12-13 08:00 띄움 `일꾼` (id {sid_w[:8]}) — \n"
                                f"- 2026-12-13 08:01 띄움 `실패한 일꾼` (id {sid_f[:8]}) — 계산\n", encoding="utf-8")
    for sid in (sid_w, sid_f):
        rec = tmp_path / "projects" / "-x" / f"{sid}.jsonl"
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.touch()
    calls = []
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tasks, projects_dir=tmp_path / "projects",
                     agents=lambda: calls.append(1) or [], session_files=files, summarizers={}, monitor_poll=0.05, replay=0)
    app.state.monitor.supplement_every = 0.2
    with serve(app) as base:
        ev = Events(base)
        time.sleep(0.6)
        tr = {n["name"]: n for n in httpx.get(base + "/api/tasks/t").json()["tree"]}
        w, f = tr["일꾼"], tr["실패한 일꾼"]
        assert w["state"] == "working" and w["job_state"] == "working" and w["end_reason"] is None
        assert w["role"] == "tasks/x.md 를 읽고 진행", "맡은 일 칸이 비어 intent 첫 줄"
        assert "Reading UI" not in json.dumps(w), "working detail(영어)은 화면 줄에 안 실음"
        node = app.state.monitor.nodes[w["key"]]
        assert node.job_detail.startswith("Reading UI")
        assert f["state"] == "gone" and f["job_state"] == "failed" and f["end_reason"].startswith("API Error: Unable to read managed")
        assert len(f["end_reason"]) <= 160 and f["role"] == "계산", "맡은 일이 있으면 intent 로 덮지 않음"
        assert calls == [], "상태 파일을 읽었으니 화면 + bg 여도 claude agents 0번"
        ev.close()
    from session_dashboard.summarizer import node_input
    assert any("상태 파일: Reading UI" in ln for ln in node_input(node).lines), "요약 입력엔 넣음"


# ── API (실제 uvicorn) ──────────────────────────────────────

def test_api_files_mode_no_agents_without_viewer(data_dir, tmp_path, dirs, child):
    s, j = dirs
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "t.md").write_text(TASK.replace("abcdef12", f"{child:08x}"[-8:]), encoding="utf-8")
    write_session(s, child, name="소통", status="busy")
    calls = []
    files = SessionFiles(s, j)
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tasks, projects_dir=tmp_path / "projects",
                     agents=lambda: calls.append(1) or [], session_files=files, summarizers={}, monitor_poll=0.05, replay=0)
    app.state.monitor.supplement_every = 0.3
    with serve(app) as base:
        h = httpx.get(base + "/api/monitor/health").json()
        assert h["sessions"]["source"] == "files" and h["sessions"]["note"] == "" and h["agents_ok"] is True
        tr = {n["name"]: n for n in httpx.get(base + "/api/tasks/t").json()["tree"]}
        assert tr["소통"]["state"] == "working", "세션 파일의 status=busy → 일하는 중"
        ev = Events(base)                                   # 화면이 열려도 bg 세션이 없으면 안 부름
        time.sleep(0.8)
        assert calls == []
        # 형식이 깨짐(두 번 잇따라) → agents 로 넘어감 + 화면용 알림
        (s / f"{child}.json").write_text("{깨짐")
        end = time.time() + 5
        while time.time() < end and not httpx.get(base + "/api/monitor/health").json()["sessions"]["note"]:
            time.sleep(0.05)
        h = httpx.get(base + "/api/monitor/health").json()
        assert h["sessions"]["source"] == "agents" and "JSON 아님" in h["sessions"]["note"]
        time.sleep(0.5)
        assert 1 <= len(calls) <= 3, f"화면이 있으니 부르되 간격(0.3초)을 지킴: {len(calls)}"
        ev.close()


def test_asleep_bg_stays_in_project(dirs, child, tmp_path, data_dir):
    """bg 감독이 내려가 프로세스가 없는 관리 세션 (12-20 "바자르랑 유튜브 쪽은 왜 사라졌지" — 실제: roster workers {}, state blocked + respawnFlags).
    끝나지 않았고 다시 띄울 정보가 있는 상태 파일만 '잠듦' 줄이 된다 — 끝난 것(stopped·done)·다시 띄울 정보 없는 것·살아 있는 세션과 겹치는 것은 아니다.
    잠든 관리 세션의 프로젝트는 '끝난 것'으로 접히지 않고, 세션이 남긴 [정할 것]도 카드로 남는다."""
    s, j = dirs
    sid_live = f"{child:08x}"[-8:] + "-0000-4000-8000-000000000000"
    write_session(s, child, kind="bg", jobId="job0live", name="산 것", status="idle", sessionId=sid_live)
    sid = lambda n: f"{n:08x}-0000-4000-8000-000000000000"      # noqa: E731
    for job, sd, st, name, rf in (("job0zzzz", sid(1), "blocked", "잠든관리", True), ("job0work", sid(2), "working", "일하다멈춤", True),
                                  ("job0stop", sid(3), "stopped", "멈춘것", True), ("job0done", sid(4), "done", "끝난것", True),
                                  ("job0norf", sid(5), "blocked", "다시못띄움", False), ("job0live", sid_live, "blocked", "산 것", True)):
        (j / job).mkdir()
        (j / job / "state.json").write_text(json.dumps({"state": st, "detail": "결정 대기", "sessionId": sd, "name": name, "cwd": "/tmp",
                                                        "updatedAt": "2026-12-19T07:58:49.459Z", **({"respawnFlags": ["-n", name]} if rf else {})},
                                                       ensure_ascii=False))
    sc = SessionFiles(s, j)()
    by = {r["name"]: r for r in sc.rows}
    assert set(by) == {"산 것", "잠든관리", "일하다멈춤"}, by.keys()
    assert by["잠든관리"]["asleep"] and by["잠든관리"]["id"] == "job0zzzz" and by["잠든관리"]["kind"] == "background" and by["잠든관리"]["status"] == "idle"
    assert not by["산 것"].get("asleep") and by["산 것"]["pid"] == child
    assert sc.bg_live == 1, "살아 있는 bg 수에는 안 셈"
    # 화면: task 파일 관리: 잠든관리 → 그 프로젝트가 살아 있고, 세션이 남긴 정할 것이 카드로
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "ops.md").write_text("# ops — 시험\n끝 조건: 인터뷰 중\n관리: 잠든관리\n묶음: 바자르\n\n## 정책\n\n## 상태\n", encoding="utf-8")
    rec = tmp_path / "projects" / "-tmp" / f"{sid(1)}.jsonl"
    rec.parent.mkdir(parents=True)
    rec.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (
        {"type": "user", "timestamp": "2026-12-19T07:50:00.000Z", "sessionId": sid(1), "cwd": "/tmp", "message": {"role": "user", "content": "목표: 바자르 정리"}},
        {"type": "assistant", "timestamp": "2026-12-19T07:58:00.000Z", "sessionId": sid(1), "cwd": "/tmp",
         "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "인터뷰 질문입니다.\n\n[정할 것] 작업 방향 | (a) 효율 (b) 바네사 | 추천 (a) | 왜: 빠름 고르면: (a) 효율부터 / (b) 바네사부터"}],
                     "usage": {"input_tokens": 10, "output_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}})) + "\n",
                   encoding="utf-8")
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tasks, projects_dir=tmp_path / "projects",
                     agents=lambda: [], session_files=SessionFiles(s, j), summarizers={}, monitor_poll=0.05, replay=0)
    with serve(app) as base:
        def ok():
            d = httpx.get(base + "/api/hub").json()
            b = {x["key"]: x for x in d["bundles"]}
            se = next((x for x in d["sessions"] if x["name"] == "잠든관리"), None)
            return d if se and se["asleep"] and b.get("b:바자르", {}).get("active") and any(w.get("type") == "ask" for w in d["waiting"]) else None
        t0 = time.time()
        while time.time() - t0 < 10 and not ok():
            time.sleep(0.2)
        d = ok()
        assert d, "잠든 관리 세션의 프로젝트가 살아 있고 정할 것 카드가 남아야 함"
        w = next(w for w in d["waiting"] if w.get("type") == "ask")
        assert w["ask"]["title"] == "작업 방향" and w["session"]["id"] == "job0zzzz" and w["answerable"]


def test_held_asks_survive_free_message(dirs, child, tmp_path, data_dir, monkeypatch):
    """사람이 정할 것과 상관없는 말을 보내도 (관리 세션에 바로 말하기) 이전 [정할 것] 카드는 남는다 — 세션이 새 블록을 쓰거나
    일을 마치고 블록 없이 답할 때까지. 사람 말에 제목이 든 것(= 답함)만 빠진다 (12-20 사용자 "앞의 내용을 관리세션에서 취소하지 않는한은 … 남아야")."""
    from session_dashboard import monitor as monmod
    monkeypatch.setattr(monmod, "USAGE_EVERY", 0.2)            # 기록 끝 읽기 간격 (실제 10초)
    s, j = dirs
    sid = "0000beef-0000-4000-8000-000000000000"
    (j / "job0held").mkdir()
    (j / "job0held" / "state.json").write_text(json.dumps({"state": "blocked", "detail": "결정 대기", "sessionId": sid, "name": "보관관리", "cwd": "/tmp",
                                                         "updatedAt": "2026-12-19T07:58:49.459Z", "respawnFlags": ["-n", "보관관리"]}, ensure_ascii=False))
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "ops.md").write_text("# ops — 시험\n관리: 보관관리\n묶음: 보관\n\n## 상태\n", encoding="utf-8")
    rec = tmp_path / "projects" / "-tmp" / f"{sid}.jsonl"
    rec.parent.mkdir(parents=True)
    n = [0]

    def line(kind, text):
        n[0] += 1
        ts = f"2026-12-19T08:{n[0]:02d}:00.000Z"
        if kind == "user":
            return {"type": "user", "timestamp": ts, "sessionId": sid, "cwd": "/tmp", "message": {"role": "user", "content": text}}
        return {"type": "assistant", "timestamp": ts, "sessionId": sid, "cwd": "/tmp",
                "message": {"role": "assistant", "id": f"m{n[0]}", "model": "claude-opus-5-5", "content": [{"type": "text", "text": text}],
                            "usage": {"input_tokens": 10, "output_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}}

    def add(*xs):
        with rec.open("a", encoding="utf-8") as f:
            for x in xs:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")

    block = ("정리했습니다.\n\n[정할 것] 작업 방향 | (a) 효율 (b) 범위 | 추천 (a) | 왜: 빠름 고르면: (a) 바로 / (b) 나중\n"
             "[정할 것] 올릴 시각 | (a) 오전 (b) 오후 | 추천 (b) | 왜: 조회 고르면: (a) 9시 / (b) 6시")
    add(line("user", "목표: 정리"), line("assistant", block))
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tasks, projects_dir=tmp_path / "projects",
                     agents=lambda: [], session_files=SessionFiles(s, j), summarizers={}, monitor_poll=0.05, replay=0)

    def titles(base, want, timeout=10, held=None):
        t0 = time.time()
        got = None
        while time.time() - t0 < timeout:
            d = httpx.get(base + "/api/hub").json()
            ws = [w for w in d["waiting"] if w.get("type") == "ask" and w["session"].get("name") == "보관관리"]
            got = sorted(w["ask"]["title"] for w in ws)
            if got == sorted(want) and (held is None or all(bool(w.get("held")) == held for w in ws)):
                return got, d
            time.sleep(0.15)
        raise AssertionError(f"카드 {got} != {sorted(want)}")

    with serve(app) as base:
        titles(base, ["작업 방향", "올릴 시각"])
        add(line("user", "참고로 내일은 오후에 확인할게요"))                     # 정할 것과 상관없는 말 — 둘 다 남음
        titles(base, ["작업 방향", "올릴 시각"], held=True)
        add(line("user", "[정할 것] 작업 방향 → (a) 효율"))                   # 하나만 답함 — 그것만 빠짐
        titles(base, ["올릴 시각"])
        add(line("assistant", "확인했습니다.\n\n[정할 것] 올릴 시각 | (a) 오전 (b) 오후 | 추천 (b) | 왜: 조회 고르면: (a) 9시 / (b) 6시\n"
                              "[정할 것] 새 질문 | (a) 예 (b) 아니요 | 추천 (a) | 왜: 고르면: (a) 함 / (b) 안 함"))   # 세션이 새 블록 — 그걸로
        titles(base, ["올릴 시각", "새 질문"], held=False)
        add(line("user", "아무 말"), line("assistant", "끝났습니다."))             # 일을 마치고 블록 없이 답함 = 끝난 것 (상태 파일 idle 취급)
        titles(base, [])


def test_coordinator_by_id_survives_ended_process(dirs, tmp_path, data_dir):
    """관리 세션은 id 로 알아보고, 프로세스가 끝나도(done) 붙을 수 있는 '잠든 bg' 로 남는다 (12-20: 주식 관리_세션-h5 프로세스가 끝나
    T·말하기·카드가 끊김, 이름 관리_세션-h5 가 유튜브에도 있었음). 같은 이름의 다른 job 을 잡지 않는다. 지운 job 은 없음(gone)."""
    from session_dashboard.taskfile import parse_task
    s, j = dirs
    mine, other = "c0ffee05-0000-4000-8000-000000000000", "beefca05-0000-4000-8000-000000000000"
    for job, sid, upd, nm in (("c0ffee05", mine, "2026-12-20T08:00:00", "관리_세션-h5"), ("beefca05", other, "2026-12-20T09:00:00", "관리_세션-h5"),
                              ("feed0001", "feed0001-0000-4000-8000-000000000000", "2026-12-20T07:00:00", "report"),
                              ("aaaa0001", "aaaa0001-0000-4000-8000-000000000000", "2026-12-20T07:00:00", "치운일꾼")):
        (j / job).mkdir()
        (j / job / "state.json").write_text(json.dumps({"state": "done", "sessionId": sid, "name": nm,
                                                        "updatedAt": upd, "cwd": str(tmp_path)}))
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    # 옛 파일: 관리 줄엔 이름만, id 는 넘김 줄에서
    (tasks / "stock.md").write_text("# stock — 시험\n끝 조건: 진행 중\n관리: 관리_세션-h5\n묶음: 주식\n\n## 상태\n"
                                    "- 12-20 17:57 관리 세션 넘김: 관리_세션-h4 → 관리_세션-h5 (id c0ffee05) — 맥락이 커서\n\n## 세션\n"
                                    "- 2026-12-20 16:15 띄움 `report` (id feed0001) — report\n"
                                    "- 2026-12-20 16:16 띄움 `치운일꾼` (id aaaa0001) — x\n- 2026-12-20 16:30 정리 `치운일꾼` (id aaaa0001) — 끝\n", encoding="utf-8")
    (tasks / "yt.md").write_text("# yt — 시험\n끝 조건: 진행 중\n관리: 관리_세션-h9 (id 0badc0de)\n묶음: 유튜브\n", encoding="utf-8")
    assert parse_task(tasks / "stock.md").coordinator_id == "c0ffee05"
    yt = parse_task(tasks / "yt.md")
    assert (yt.coordinator, yt.coordinator_id) == ("관리_세션-h9", "0badc0de")
    # 같은 잠든 관리 세션인데 8일 동안 안 바뀐 task — 끝난 일로 접혀야 한다
    (tasks / "old.md").write_text("# old — 시험\n끝 조건: 끝남\n관리: 관리_세션-h5 (id c0ffee05)\n묶음: 주식\n", encoding="utf-8")
    os.utime(tasks / "old.md", (time.time() - 8 * 86400,) * 2)
    # 같은 관리 세션이 맡은 다른 task — 7일 안이지만 stock.md 보다 옛 것 (옛 소통용이 task 여럿을 맡던 모양)
    (tasks / "older2.md").write_text("# older2 — 시험\n끝 조건: 끝남\n관리: 관리_세션-h5 (id c0ffee05)\n묶음: 주식\n", encoding="utf-8")
    os.utime(tasks / "older2.md", (time.time() - 2 * 86400,) * 2)
    files = SessionFiles(s, j)
    assert not files().rows, "관리 세션이 아닌 done job 은 목록에 안 넣는다"
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=tasks, projects_dir=tmp_path / "projects",
                     agents=lambda: [], session_files=files, summarizers={}, monitor_poll=0.05, replay=0)
    with serve(app) as base:
        end, c, sess = time.time() + 8, None, []
        while time.time() < end:
            d = httpx.get(base + "/api/hub").json()
            t = next((x for x in d["bundles"] if x["key"] == "t:stock"), None)
            c = next((c for c in (t or {}).get("chain") or [] if c["role"] == "관리"), None)
            sess = [x for x in d["sessions"] if x.get("name") == "관리_세션-h5"]
            if c and c.get("bg"):
                break
            time.sleep(0.1)
        assert c and c["bg"] == "c0ffee05" and c["state"] == "done", c
        assert [x["id"] for x in sess] == ["c0ffee05"] and sess[0]["asleep"], "같은 이름의 다른 job(beefca05)을 잡지 않음"
        ids = {x["id"] for x in httpx.get(base + "/api/hub").json()["sessions"]}
        assert "feed0001" in ids and "aaaa0001" not in ids, "정리 안 된 작업 세션은 남고, 정리한 것은 빠짐"
        tree = httpx.get(base + "/api/tasks/stock").json()["tree"]
        assert next(n for n in tree if n["kind"] == "coordinator")["attach"] == {"ok": True, "id": "c0ffee05", "why": None}
        yc = next(c for c in next(x for x in httpx.get(base + "/api/hub").json()["bundles"] if x["key"] == "t:yt")["chain"] if c["role"] == "관리")
        assert yc["state"] == "gone" and not yc.get("bg"), "job 이 없는 id 는 없음"
        act = {x["key"]: x["active"] for x in httpx.get(base + "/api/hub").json()["bundles"] if x["kind"] == "task"}
        assert act["t:stock"], "잠든 관리 세션 + 7일 안에 바뀐 task 파일 → 진행 중 (12-20 바자르: 턴마다 '끝난 것'으로 접혀 T 가 갈 곳이 사라짐)"
        assert not act["t:yt"], "관리 세션 job 이 없으면 진행 중 아님"
        assert not act["t:old"], "8일 안 바뀐 task 는 관리 세션이 잠들어 있어도 끝난 것"
        assert not act["t:older2"], "같은 관리 세션의 더 옛 task 는 진행 중 아님"
