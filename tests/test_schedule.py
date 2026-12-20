"""예약 (schedule.py) — 시각 한 번 / 같은 tick 두 번 / 조건 거짓→참 / 재시작 뒤 밀린 것 한 번 / 취소 / 만료 / 되풀이 하루 상한 / 넣기 실패 3회.
넣기(deliver)·조건(check)만 가짜, task 파일·상태 파일·CLI 는 진짜."""
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

from session_dashboard import schedule as sch
from session_dashboard.app import create_app
from conftest import serve

PY = sys.executable
T0 = sch.ts("2026-12-21 09:00")


def task(tmp_path: Path) -> Path:
    d = tmp_path / "tasks"
    d.mkdir(exist_ok=True)
    p = d / "ops.md"
    p.write_text("# ops — 시험\n관리: 관리A\n\n## 상태\n- 관리A 12-21 08:00: 시작\n", encoding="utf-8")
    return p


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok, self.cond = [], ok, False

    def deliver(self, it, text):
        self.sent.append((it.id, text))
        return (self.ok, "" if self.ok else "세션 없음")

    def check(self, cmd):
        return self.cond, "종료 0" if self.cond else "종료 1"


def mk(p, box, data):
    return sch.Scheduler(p.parent, data, box.deliver, check=box.check)


def test_once_no_double_restart_catchup(tmp_path):
    p, data, box = task(tmp_path), tmp_path / "data", Box()
    data.mkdir()
    it = sch.add(p, at="2026-12-21 09:10", say="노출 보고서 봐 줘", now=T0)
    assert "## 예약" in p.read_text(encoding="utf-8") and it.until == it.at + sch.UNTIL_DEFAULT
    s = mk(p, box, data)
    assert s.tick(T0 + 300) == [] and box.sent == [], "시각 전엔 안 깨움"
    # 서버가 꺼져 있다 켜짐 (새 Scheduler = 재시작) — 밀린 것은 한 번, '늦게 깨움'
    s2 = mk(p, box, data)
    s2.tick(T0 + 3600)
    s2.tick(T0 + 3600)                                            # 같은 tick 두 번
    mk(p, box, data).tick(T0 + 3700)                              # 다시 재시작
    assert len(box.sent) == 1, box.sent
    txt = box.sent[0][1]
    assert txt.startswith(f"[예약 {it.id}] 노출 보고서 봐 줘") and "늦게 깨움" in txt and "task 파일 지금 상태부터" in txt and str(p) in txt
    assert s2.summary()["ops"][0]["status"] == "끝"


def test_condition_false_then_true_and_expiry(tmp_path):
    p, data, box = task(tmp_path), tmp_path / "data", Box()
    data.mkdir()
    a = sch.add(p, at="2026-12-21 09:00", say="렌더 끝나면 QA", when="test -f out/done", every="10m", now=T0)
    b = sch.add(p, at="2026-12-21 09:00", say="안 올 조건", when="false", until="2026-12-21 10:00", now=T0)
    s = mk(p, box, data)
    s.tick(T0)
    assert box.sent == [] and {x["id"]: x["status"] for x in s.summary()["ops"]} == {a.id: "확인 중", b.id: "확인 중"}
    s.tick(T0 + 300)                                              # 10분 안 됨 — 다시 안 봄
    assert s.summary()["ops"][0]["checks"] == 1
    box.cond = True
    s.tick(T0 + 600)
    assert [x[0] for x in box.sent] == [a.id, b.id] and "조건 `test -f out/done` 맞음" in box.sent[0][1]
    # b 는 조건이 '맞음'으로 바뀌어 같이 깨움 — 만료는 따로: 새 예약 c 가 until 을 넘김
    box.cond = False
    c = sch.add(p, at="2026-12-21 09:00", say="만료될 것", when="false", until="2026-12-21 09:30", now=T0)
    s.tick(T0 + 3600)
    st = {x["id"]: x for x in s.summary()["ops"]}
    assert st[c.id]["status"] == "만료" and st[a.id]["status"] == "끝"


def test_cancel_and_cli(tmp_path):
    p, data, box = task(tmp_path), tmp_path / "data", Box()
    data.mkdir()
    r = subprocess.run([PY, "-m", "session_dashboard", "schedule", "add", "--task", str(p), "--at", "+1m", "--say", "a | b 확인"],
                       capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    assert r.returncode == 0, r.stdout + r.stderr
    iid = r.stdout.split()[1]
    assert "say: a / b 확인" in p.read_text(encoding="utf-8"), "줄 구분자는 바꿔 넣음"
    r = subprocess.run([PY, "-m", "session_dashboard", "schedule", "cancel", iid, "--task", str(p), "--why", "필요 없어짐"],
                       capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    assert r.returncode == 0 and "| 취소" in p.read_text(encoding="utf-8"), r.stdout
    mk(p, box, data).tick(time.time() + 3600)
    assert box.sent == []
    r = subprocess.run([PY, "-m", "session_dashboard", "schedule", "list", "--task", str(p), "--data-dir", str(data)],
                       capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    assert iid in r.stdout and "취소" in r.stdout, r.stdout
    r = subprocess.run([PY, "-m", "session_dashboard", "schedule", "add", "--task", str(p), "--at", "내일", "--say", "x"],
                       capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    assert r.returncode == 3 and "시각을 못 읽음" in r.stdout


def test_recurring_day_cap_and_fail_cap(tmp_path):
    p, data, box = task(tmp_path), tmp_path / "data", Box()
    data.mkdir()
    it = sch.add(p, at="2026-12-21 06:00", say="한 시간마다 점검", every="1h", now=T0 - 4 * 3600)
    s = mk(p, box, data)
    for h in range(0, 8):                                         # 06:00~13:00 매시 — 밀린 창은 한 번, 하루 3번까지
        s.tick(sch.ts("2026-12-21 06:00") + h * 3600 + 30)
        s.tick(sch.ts("2026-12-21 06:00") + h * 3600 + 90)
    assert len(box.sent) == sch.DAY_MAX, len(box.sent)
    s.tick(sch.ts("2026-12-22 06:00") + 30)                       # 다음 날 다시
    assert len(box.sent) == sch.DAY_MAX + 1
    # 넣기 실패 3회 → 실패로 멈춤
    bad = Box(ok=False)
    q = sch.add(p, at="2026-12-21 09:00", say="못 넣을 것", now=T0)
    s2 = sch.Scheduler(p.parent, data, bad.deliver, check=bad.check)
    for k in range(5):
        s2.tick(T0 + k * (sch.RETRY + 1))
    st = {x["id"]: x for x in s2.summary()["ops"]}
    assert st[q.id]["status"] == "실패" and len([x for x in bad.sent if x[0] == q.id]) == sch.FAIL_MAX, st[q.id]
    assert st[it.id]["status"] == "대기"


def test_hub_shows_schedules_and_server_tick(tmp_path, data_dir):
    """서버 연결 — 허브에 예약이 보이고, 서버 실행기가 돈다 (관리 세션이 없으니 '못 찾음'으로 다시 시도 대기)."""
    p = task(tmp_path)
    it = sch.add(p, at="+0m", say="서버가 깨움")
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=p.parent, projects_dir=tmp_path / "projects", agents=lambda: [],
                     summarizers={}, monitor_poll=0.05, replay=0, schedule_tick=0.2)
    with serve(app) as base:
        t0, row = time.time(), None
        while time.time() - t0 < 8:
            row = (httpx.get(base + "/api/hub").json().get("schedules") or {}).get("ops", [{}])[0]
            if row.get("last_result"):
                break
            time.sleep(0.2)
    assert row["id"] == it.id and "넣지 못함" in row["last_result"] and "관리A" in row["last_result"], row
    st = json.loads((data_dir / "schedules.json").read_text(encoding="utf-8"))
    assert st[it.id]["fails"] == 1
