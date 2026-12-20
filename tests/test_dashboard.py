"""대시보드 (12-18) — 프로젝트 귀속·비용·쉰 큰 세션·선택지 단추. 가짜 묶음 + 가짜 claude(fake_term) + 실제 uvicorn (모델·claude 0).

보는 것: 세션 → 프로젝트 정답표(가짜 묶음을 만든 뜻대로) / 프로젝트 판 비용 합 / 쉰 큰 세션 경계(59·61분, 9만·11만) /
선택지 질문 단추(choose): 맞으면 번호 한 줄, 질문이 바뀌었으면 409·안 보냄, 범위 밖 400, 승인 대기·대화형은 못 함.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from session_dashboard.fake_monitor import build, sid_of
from session_dashboard.monitor import IDLE_BIG_CTX, IDLE_CACHE, Monitor
from conftest import serve
from test_hub import hub, make, token_of, typed, wait

# 가짜 묶음을 만든 뜻 (fake_monitor 주석): 바자르 = games/the_bazaar, 유튜브 = youtube_notes, 패널 = ask_panel,
# 개별 세션은 고친 파일(딴 일 stock_agent, doc-check doc_reader, name-pick ad_report), 파일이 없으면 연 폴더(report-fix ad_report)
ANSWER = {"바자르 계산기 교정과 덱 페이지 조율": "the_bazaar", "bazaar-sim": "the_bazaar", "bazaar-datasync": "the_bazaar",
          "바자르 드래곤 템포덱 승률": "the_bazaar", "bz10-helper": "the_bazaar",
          "유튜브 소통": "youtube_notes", "yt-stt": "youtube_notes", "yt-notes": "youtube_notes",
          "여러 세션 운영 방식과 질문 패널 조율": "ask_panel", "panel-api": "ask_panel", "panel-ui": "ask_panel",
          "딴 일": "stock_agent", "doc-check": "doc_reader", "name-pick": "ad_report", "report-fix": "ad_report"}


@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


def mk(data_dir, bundle):
    app = make(data_dir, bundle)
    app.state.monitor.usage_every = 0.2
    return app


def ready(base):
    h = hub(base)
    return h if h["projects"] and all(s["cost"] is not None for s in h["sessions"] if s["name"] == "name-pick") else None


def test_projects_answer_table_and_costs(data_dir, bundle):
    with serve(mk(data_dir, bundle)) as base:
        h = wait(lambda: ready(base), 15)
        got = {s["name"]: s["project"] for s in h["sessions"]}
        assert {k: got.get(k) for k in ANSWER} == ANSWER
        by = {p["name"]: p for p in h["projects"]}
        bz = by["the_bazaar"]
        assert set(bz["clusters"]) >= {"bazaar"} and bz["blocking"] >= 1
        assert bz["cost"] == pytest.approx(1.234 + 0.9 + 0.7 + 6.8, abs=1e-3), "작업 세션(끝난 bazaar-page 포함) + 소통용"
        assert by["doc_reader"]["idle_big"] == 1 and by["stock_agent"]["idle_big"] == 0
        # 머리 합 = 세션마다 한 번 (가짜 USAGE: 바자르 9.634 + 유튜브 3.1 + 딴 일 14.2 + doc-check 3.1 + name-pick 0.3)
        assert h["cost_total"] == pytest.approx(9.634 + 3.1 + 14.2 + 3.1 + 0.3, abs=1e-3)
        assert sum(p["cost"] or 0 for p in h["projects"]) == pytest.approx(h["cost_total"], abs=1e-3), "판끼리 세션이 겹치지 않으면 판 합 = 머리 합"
        assert by["the_bazaar"]["sessions_live"] == len({s["session_id"] for s in h["sessions"] if s["project"] == "the_bazaar"})
        # 기다림마다 프로젝트, 판 순서 = 막힘 있는 곳 먼저
        assert all(w["project"] for w in h["waiting"])
        assert h["projects"][0]["blocking"] >= h["projects"][-1]["blocking"]
        # 선택지 질문은 답을 기다릴 때만 붙는다
        q = {s["name"]: s["question"] for s in h["sessions"]}
        assert q["name-pick"]["simple"] and q["name-pick"]["options"] == ["날짜_주제.md", "주제_날짜.md", "지금처럼 둠"]
        assert q["doc-check"] is None and q["report-fix"] is None


def test_choose_action(data_dir, bundle):
    with serve(mk(data_dir, bundle)) as base:
        wait(lambda: ready(base), 15)
        h = {"x-askp-term-token": token_of(base)}
        npk, rf = sid_of("name-pick")[:8], sid_of("report-fix")[:8]
        url = f"{base}/api/sessions/{npk}/act"
        text = "보고서 파일 이름 규칙을 고르세요 (가짜)"
        qid = "toolu_fake_namepick_q"
        r = httpx.post(url, json={"action": "choose", "index": 1, "expect": "다른 질문", "expect_id": qid}, headers=h)
        assert r.status_code == 409 and r.json()["now"] == text
        assert httpx.post(url, json={"action": "choose", "index": 1, "expect": text}, headers=h).status_code == 409, "질문 id 없이 글만 맞으면 안 보냄"
        assert httpx.post(url, json={"action": "choose", "index": 3, "expect": text, "expect_id": qid}, headers=h).status_code == 400
        assert httpx.post(url, json={"action": "choose", "index": "1", "expect": text, "expect_id": qid}, headers=h).status_code == 400
        assert [x["line"] for x in typed(bundle) if x["id"] == npk] == [], "잘못된 고르기는 아무것도 안 보냄"
        r = httpx.post(url, json={"action": "choose", "index": 1, "expect": text, "expect_id": qid}, headers=h, timeout=30)
        assert r.status_code == 200 and r.json()["delivered"]["ok"]
        assert [x["line"] for x in typed(bundle) if x["id"] == npk] == ["2"], "두 번째 선택지 = 번호 2 한 줄"
        # 권한 승인 대기 세션엔 고르기 없음, 대화형은 bg 가 아니라 못 보냄, 토큰 없으면 거부
        assert httpx.post(f"{base}/api/sessions/{rf}/act", json={"action": "choose", "index": 0, "expect": text, "expect_id": qid}, headers=h).status_code == 409
        assert httpx.post(f"{base}/api/sessions/{sid_of('딴 일')[:8]}/act", json={"action": "choose", "index": 0, "expect": text, "expect_id": qid}, headers=h).status_code == 404
        assert httpx.post(url, json={"action": "choose", "index": 0, "expect": text, "expect_id": qid}).status_code in (401, 403)


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("idle_min,ctx,big", [(59, 110_000, False), (61, 110_000, True), (61, 90_000, False), (61, IDLE_BIG_CTX, True)])
def test_idle_big_boundaries(tmp_path, idle_min, ctx, big):
    assert IDLE_CACHE == 3600 and IDLE_BIG_CTX == 100_000
    now = time.time()
    p = tmp_path / "s.jsonl"
    p.write_text(json.dumps({"type": "assistant", "timestamp": _iso(now - idle_min * 60), "sessionId": "s1",
                             "message": {"role": "assistant", "content": [], "model": "claude-opus-5-5",
                                         "usage": {"input_tokens": 6, "cache_read_input_tokens": ctx - 6, "cache_creation_input_tokens": 0}}}) + "\n",
                 encoding="utf-8")
    (tmp_path / "tasks").mkdir()
    mon = Monitor(tmp_path / "tasks", tmp_path / "projects", lambda: [], lambda *_: None, scanner=False, project_roots=[tmp_path])
    mon.usage.update("s1", p)
    with mon.usage_lock:
        u = mon._usage_of("s1", None, now)
    assert u["ctx"] == ctx and abs(u["idle"] - idle_min * 60) <= 2
    assert u["idle_big"] is big


def test_live_session_of_ended_cluster_is_shown_as_solo(data_dir, bundle):
    """끝난 묶음(old-trial — 작업 세션 모두 정리)의 소통용이 아직 살아 있으면 개별 세션으로 판에 나온다 (12-18 진짜 기록: 안 보였음)."""
    from session_dashboard.fake_monitor import CWD, register_extra
    register_extra(bundle, {"pid": 49001, "cwd": CWD + "/stock_agent", "kind": "interactive", "startedAt": int(time.time() * 1000) - 600_000,
                            "sessionId": sid_of("실험 소통"), "name": "실험 소통", "status": "idle"})
    with serve(mk(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if any(s["name"] == "실험 소통" for s in x["sessions"]) else None)(hub(base)), 15)
        old = next(c for c in h["clusters"] if c["name"] == "old-trial")
        assert not old["active"]
        s = next(s for s in h["sessions"] if s["name"] == "실험 소통")
        assert s["task"] is None and any(x["session_id"] == s["session_id"] for x in h["solo"])
        assert any(s["session_id"] in p["solo"] for p in h["projects"] if p["name"] == "stock_agent"), "연 폴더로 판에 놓임"


def test_choose_reads_fresh_question(data_dir, bundle):
    """누르기 직전 기록 끝을 다시 읽는다 — 장부(10초마다)가 늦어도 바뀐 질문엔 옛 번호를 안 보낸다. 질문 뒤 다른 응답이 오면 지난 질문은 버린다."""
    import json, uuid
    from session_dashboard.fake_monitor import FOLDER
    with serve(mk(data_dir, bundle)) as base:
        wait(lambda: (lambda x: x if any(s["name"] == "name-pick" and s["question"] for s in x["sessions"]) else None)(hub(base)), 25)
        h = {"x-askp-term-token": token_of(base)}
        npk = sid_of("name-pick")[:8]
        url = f"{base}/api/sessions/{npk}/act"
        text = "보고서 파일 이름 규칙을 고르세요 (가짜)"
        path = Path(bundle) / "projects" / FOLDER / f"{sid_of('name-pick')}.jsonl"
        def say(content):
            row = {"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "sessionId": sid_of("name-pick"),
                   "uuid": str(uuid.uuid4()), "message": {"role": "assistant", "id": f"msg_t_{uuid.uuid4().hex[:12]}", "content": content}}
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        # 같은 글, 선택지만 다른 새 질문 — 옛 질문 id 로 누르면 막힘
        q2 = {"question": text, "header": "파일 이름", "multiSelect": False, "options": [{"label": "A"}, {"label": "B"}]}
        say([{"type": "tool_use", "id": "toolu_t_q2", "name": "AskUserQuestion", "input": {"questions": [q2]}}])
        r = httpx.post(url, json={"action": "choose", "index": 1, "expect": text, "expect_id": "toolu_fake_namepick_q"}, headers=h)
        assert r.status_code == 409, r.text
        # 질문 뒤에 다른 응답(재개 등) — 지난 질문은 단추가 되지 않음
        say([{"type": "text", "text": "다시 시작했습니다"}])
        r = httpx.post(url, json={"action": "choose", "index": 1, "expect": text, "expect_id": "toolu_t_q2"}, headers=h)
        assert r.status_code == 409 and "선택지 질문을 기다리는 세션이 아닙니다" in r.json()["detail"], r.text
        assert [x["line"] for x in typed(bundle) if x["id"] == npk] == [], "둘 다 아무것도 안 보냄"


def test_wait_done(data_dir, bundle):
    """'완료' — 직접 처리했거나 상황이 바뀌어 끝난 기다림을 내린다. 세션엔 아무것도 안 보냄, 같은 요청 2회·되돌리기·재시작 뒤 유지."""
    sid = sid_of("report-fix")
    def rf(h):
        return next(s for s in h["sessions"] if s["session_id"] == sid)
    def waiting_ids(h):
        return {w["session"]["session_id"] for w in h["waiting"] if w["type"] == "session"}
    with serve(mk(data_dir, bundle)) as base:
        h0 = wait(lambda: (lambda x: x if sid in waiting_ids(x) else None)(hub(base)), 15)
        detail = rf(h0)["detail"]
        tok = {"x-askp-term-token": token_of(base)}
        url = f"{base}/api/waits/done"
        assert httpx.post(url, json={"session_id": sid, "expect": detail}).status_code in (401, 403)
        assert httpx.post(url, json={"session_id": "../x"}, headers=tok).status_code == 400
        assert httpx.post(url, json={"session_id": "0" * 36}, headers=tok).status_code == 404
        r = httpx.post(url, json={"session_id": sid, "expect": "다른 내용"}, headers=tok)
        assert r.status_code == 409 and r.json()["now"] == detail
        for _ in range(2):                                     # 같은 요청 2회 — 둘 다 받음
            assert httpx.post(url, json={"session_id": sid, "expect": detail}, headers=tok).status_code == 200
        h1 = hub(base)
        assert sid not in waiting_ids(h1) and rf(h1)["wait_done"] == "permission prompt" and rf(h1)["waiting_for"] is None
        assert [x for x in typed(bundle) if x["id"] == sid[:8]] == [], "세션엔 아무것도 안 보냄"
        assert httpx.post(url, json={"session_id": sid, "undo": True}, headers=tok).status_code == 200
        assert sid in waiting_ids(hub(base)), "되돌리면 다시 기다리는 것"
        assert httpx.post(url, json={"session_id": sid, "expect": detail}, headers=tok).status_code == 200
        # 안건 완료 — 형식은 답함 + 완료 글, 낸 세션엔 '더 하지 않음'
        r = httpx.post(base + "/api/agenda/bazaar/datasync-1", json={"state": "완료"}, headers=tok, timeout=30)
        assert r.status_code == 200 and r.json()["item"]["state"] == "답함" and "완료" in r.json()["item"]["answer"], r.text
        assert any(x["line"].startswith("[안건 답] datasync-1 — 완료") and "더 하지 않음" in x["line"] for x in typed(bundle))
    with serve(mk(data_dir, bundle)) as base:                  # 재시작 — 내린 것은 그대로
        h2 = wait(lambda: (lambda x: x if any(s["session_id"] == sid for s in x["sessions"]) else None)(hub(base)), 15)
        assert sid not in waiting_ids(h2) and rf(h2)["wait_done"] == "permission prompt"
