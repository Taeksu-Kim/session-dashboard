"""관리 세션 넘기기 E2E (12-19 "추천대로 진행" — (a) 기준을 넘으면 관리 세션이 스스로 넘김 + 화면 '넘기기').

실제 uvicorn + 가짜 claude. 넘기면 새 관리 세션이 '이어받음' 지시로 뜨고, task 파일 `관리:` 줄이 새 이름이 되어 화면이 그 세션을
같은 task·프로젝트의 관리 세션으로 본다. 부정 케이스: `관리:` 줄 없음 / task 파일 없음 / 두 번 넘김(h2 → h3) / 쓰는 이름 건너뜀 /
기준 아래·위·쉰 시간 / 대시보드에 없는 이름 / 대시보드 꺼짐(--check 는 넘기지 않음).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from session_dashboard import handoff
from conftest import serve
from test_new_work import make, wait
from test_term import token_of

ROOT = Path(__file__).resolve().parent.parent


def test_handoff_e2e(data_dir, tmp_path):
    from session_dashboard.fake_monitor import build
    bundle = build(tmp_path / "bundle")
    log = tmp_path / "launch.jsonl"
    app = make(data_dir, bundle, log)
    with serve(app) as base:
        h = {"x-askp-term-token": token_of(base)}
        r = httpx.post(base + "/api/term/new", json={"name": "mg1", "bundle": "넘기기 시험", "manage": True, "prompt": "목표"}, headers=h, timeout=30)
        assert r.status_code == 201, r.text
        task = bundle / "tasks" / "mgtask.md"
        task.write_text("# mgtask — 시험\n끝 조건: 진행 중\n관리: mg1\n묶음: 넘기기 시험\n\n## 정책\n- 조회 순 (사람)\n\n## 결정\n\n## 상태\n- 인계: 다음 할 일 7편\n\n",
                        encoding="utf-8")
        wait(lambda: any(c.get("coordinator") == "mg1" for c in httpx.get(base + "/api/hub").json()["clusters"]), 15)
        used = {s["name"] for s in httpx.get(base + "/api/hub").json()["sessions"]}
        r1 = handoff.run(task, app.state.term, used=used)
        assert r1["from"] == "mg1" and r1["to"] == "mg1-h2"
        a = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        sysp = a[a.index("--append-system-prompt") + 1]
        assert a[a.index("-n") + 1] == "mg1-h2" and a[a.index("--model") + 1] == "opus" and a[a.index("--effort") + 1] == "xhigh"
        assert a[a.index("--permission-mode") + 1] == "auto"
        for want in (str(task), "인터뷰는 다시 하지 않는다", "mg1", "manage.md", "넘기기 시험", "제목 글자 그대로"):
            assert want in sysp, want
        assert "인계" in a[-1]
        t = task.read_text(encoding="utf-8")
        assert "관리: mg1-h2" in t and "관리: mg1\n" not in t
        st = t.split("## 상태", 1)[1]
        assert st.index("인계: 다음 할 일 7편") < st.index("관리 세션 넘김: mg1 → mg1-h2")       # 인계 뒤에, 절 안에
        assert "- 조회 순 (사람)" in t                                                       # 정책은 그대로
        # 화면은 새 이름을 같은 task 의 관리 세션으로 본다
        hb = wait(lambda: (lambda d: d if any(c.get("coordinator") == "mg1-h2" for c in d["clusters"]) else None)(httpx.get(base + "/api/hub").json()), 15)
        assert any(b["key"] == "t:mgtask" and b.get("parent") == "b:넘기기 시험" for b in hb["bundles"])
        # 한 번 더 넘기면 h3, 쓰는 이름은 건너뜀
        r2 = handoff.run(task, app.state.term, used={"mg1-h3"})
        assert r2["from"] == "mg1-h2" and r2["to"] == "mg1-h4"
        assert task.read_text(encoding="utf-8").count("관리 세션 넘김:") == 2
        # --check 명령: 가짜 세션은 맥락이 작다 → 1(아직), 대시보드 꺼짐 → 2, 넘기지 않음
        env = {**os.environ, "ASKP_FAKE": "1"}
        p = subprocess.run([sys.executable, "-m", "session_dashboard", "handoff", "--task", str(task), "--check", "--hub", base + "/api/hub"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        assert p.returncode == 1 and "아직" in p.stdout, p.stdout + p.stderr
    n = len(log.read_text(encoding="utf-8").splitlines())
    p = subprocess.run([sys.executable, "-m", "session_dashboard", "handoff", "--task", str(task), "--check", "--hub", "http://127.0.0.1:9/api/hub"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 2 and "판정 못 함" in p.stdout
    assert len(log.read_text(encoding="utf-8").splitlines()) == n


def test_handoff_refuses(tmp_path):
    bad = tmp_path / "bad.md"
    bad.write_text("# bad\n묶음: x\n\n## 상태\n관리: 본문에만\n", encoding="utf-8")
    with pytest.raises(handoff.HandoffError, match="관리"):
        handoff.read_head(bad)                       # 머리에 없으면 (본문 줄은 안 읽음)
    with pytest.raises(handoff.HandoffError, match="없습니다"):
        handoff.read_head(tmp_path / "none.md")
    p = subprocess.run([sys.executable, "-m", "session_dashboard", "handoff", "--task", str(bad)], cwd=ROOT,
                       env={**os.environ, "ASKP_FAKE": "1"}, capture_output=True, text=True, timeout=30)
    assert p.returncode == 3 and "넘기지 못함" in p.stdout
    old = tmp_path / "old.md"
    old.write_text("# old\n소통용: coord-a\n\n## 결정\n", encoding="utf-8")       # 옛 줄도 읽고, 상태 절이 없으면 만든다
    assert handoff.read_head(old) == ("coord-a", "")
    handoff.mark(old, "coord-a", "coord-a-h2", "abcd1234")
    t = old.read_text(encoding="utf-8")
    assert "관리: coord-a-h2" in t and t.rstrip().endswith("이어받은 세션이 이 아래부터 씀") and "## 상태" in t
    assert len(handoff.next_name("x" * 40)) <= 40 and handoff.next_name("x" * 40).endswith("-h2")


def test_handoff_check():
    rv = {"ctx": 300_000, "wait_ctx": 250_000, "idle_ctx": 100_000, "idle": 2700}
    d = lambda ctx, idle: {"rollover": rv, "sessions": [{"name": "m", "ctx": ctx, "idle": idle}]}
    assert not handoff.check("m", d(299_999, 0))["due"] and handoff.check("m", d(300_000, 0))["due"]     # 일하는 중 30만
    assert not handoff.check("m", d(249_999, 0), waiting=True)["due"] and handoff.check("m", d(250_000, 0), waiting=True)["due"]   # 기다리기 전 25만
    assert not handoff.check("m", d(120_000, 2000))["due"]
    assert handoff.check("m", d(120_000, 2800))["due"]
    assert not handoff.check("없는", d(900_000, 0))["due"]
