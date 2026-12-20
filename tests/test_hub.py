"""허브 API E2E — 세션 전체·안건·대기 응답 (12-15). 가짜 기록 묶음 + 가짜 claude(fake_term) + 실제 uvicorn.

보는 것: 첫 화면 묶음(기다리는 것·묶음·개별 세션) / 안건 답 → task 파일 줄 + 낸 세션에 실제로 들어감 / 같은 답 2회 /
없는 번호 / 모양 안 맞는 줄은 남되 답 못 함 / 미룸 / 대화형이 낸 안건(넣을 길 없음 — 파일에만) / 승인·거절·새 지시 /
승인 대기 아닌데 승인 / 없는 세션 / 토큰·출처 / 서버 재시작 뒤 답이 그대로 / 화면이 열려 있어도 claude 실행 0.
"""
from __future__ import annotations

import json
import re
import time

import httpx
import pytest

from session_dashboard import create_app
from session_dashboard.fake_monitor import PROJECT_ROOTS, build, fake_agents, sid_of
from session_dashboard.summarizer import FakeSummarizer
from session_dashboard.term import TermManager
from conftest import serve


@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


def make(data_dir, bundle):
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=fake_agents(bundle), monitor_poll=0.1, replay=0, term=TermManager.fake(data_dir, bundle), project_roots=PROJECT_ROOTS,
                     summarizers={"haiku": FakeSummarizer("haiku"), "local": FakeSummarizer("local", ok=False)})
    app.state.monitor.agents_every = 0.05
    app.state.monitor.tasks_every = 0.1
    return app


def token_of(base: str) -> str:
    return re.search(r'name="askp-term-token" content="([^"]+)"', httpx.get(base + "/").text).group(1)


def typed(bundle) -> list[dict]:
    p = bundle / "typed.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("조건이 안 맞음")


def hub(base):
    return httpx.get(base + "/api/hub").json()


def test_hub_overview(data_dir, bundle):
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["clusters"] and x["sessions"] else None)(hub(base)))
        w = h["waiting"]
        kinds = [(x["type"], x["item"]["id"] if x["type"] == "agenda" else x["session"]["name"]) for x in w]
        # 막힌 것(막힌 안건·승인 대기 세션) 먼저, 안 막힌 안건은 뒤
        blocking = {("agenda", "sim-1"), ("agenda", "datasync-1"), ("session", "bazaar-datasync"), ("session", "report-fix"),
                    ("session", "name-pick")}
        assert set(kinds[:5]) == blocking, kinds
        assert ("agenda", "main-1") in kinds[5:] and ("agenda", "notes-1") in kinds[5:]
        # 답함·소통용이 정함은 기다리는 것에 없다. 모양 안 맞는 줄은 있되 답 못 함
        ids = [k[1] for k in kinds]
        assert "page-1" not in ids and "sim-2" not in ids
        bad = next(x for x in w if x["type"] == "agenda" and not x["item"]["ok"])
        assert bad["answerable"] is False and "CSV" in bad["item"]["raw"]
        bz = next(c for c in h["clusters"] if c["name"] == "bazaar")
        assert (bz["agenda_open"], bz["agenda_blocking"]) == (5, 2)
        assert h["clusters"][0]["name"] == "bazaar", "막힌 안건이 있는 묶음 먼저"
        # 개별 세션 = 어느 task 에도 안 든 세션 (대화형 '딴 일' + bg 둘)
        solo = {s["name"] for s in h["solo"]}
        assert {"딴 일", "report-fix", "doc-check"} <= solo and "bazaar-sim" not in solo
        rf = next(s for s in h["solo"] if s["name"] == "report-fix")
        assert rf["waiting_for"] == "permission prompt" and "build_report" in rf["detail"]
        # 낸 세션 찾기: sim-1 → bazaar-sim(bg), main-1 → 소통용(대화형, bg 아님)
        t = {x["item"]["id"]: x for x in w if x["type"] == "agenda"}
        assert (t["sim-1"]["target"], t["sim-1"]["target_bg"]) == ("bazaar-sim", sid_of("bazaar-sim")[:8])
        assert t["main-1"]["target"] == "바자르 계산기 교정과 덱 페이지 조율" and t["main-1"]["target_bg"] is None
        # 같은 요청 2회 → 같은 답 ('idle' 은 지금 시각에서 잰 초라 두 요청이 초 경계를 넘으면 1 다르다 — 그것만 빼고 본다)
        still = lambda ws: [{**x, "session": {k: v for k, v in x["session"].items() if k != "idle"}} if x.get("session") else x for x in ws]
        assert still(hub(base)["waiting"]) == still(w), "같은 요청 2회 → 같은 답"


def test_answer_agenda_delivers_once(data_dir, bundle):
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: hub(base)["clusters"])
        tok = token_of(base)
        url = base + "/api/agenda/bazaar/sim-1"
        r = httpx.post(url, json={"answer": "(b) 같은 덱끼리만\n시험은 밤에"}, headers={"x-askp-term-token": tok}, timeout=30)
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["delivered"]["ok"] is True and j["item"]["state"] == "답함" and j["item"]["answer_by"] == "사용자"
        assert j["item"]["answer"] == "(b) 같은 덱끼리만 / 시험은 밤에"
        line = next(ln for ln in (bundle / "tasks" / "bazaar.md").read_text(encoding="utf-8").splitlines() if " sim-1 " in ln)
        assert line.startswith("- [답함] sim-1 ") and "→ (b) 같은 덱끼리만 / 시험은 밤에 사용자 " in line
        got = [x for x in typed(bundle) if x["id"] == sid_of("bazaar-sim")[:8]]
        assert [x["line"] for x in got] == ["[안건 답] sim-1 — (b) 같은 덱끼리만 / 시험은 밤에"], "세션에 한 줄로 들어감 (줄바꿈이 Enter 로 안 감)"
        # 같은 답 2회 → 409, 두 번째는 세션에 안 감
        r2 = httpx.post(url, json={"answer": "(a)"}, headers={"x-askp-term-token": tok}, timeout=30)
        assert r2.status_code == 409 and "이미 답함" in r2.json()["detail"]
        assert len([x for x in typed(bundle) if x["id"] == sid_of("bazaar-sim")[:8]]) == 1
        # 기다리는 것에서 빠짐 (task 파일을 다시 읽은 뒤)
        wait(lambda: all(x.get("item", {}).get("id") != "sim-1" for x in hub(base)["waiting"]))
        d = hub(base)["deliveries"][0]
        assert (d["task"], d["item"], d["ok"]) == ("bazaar", "sim-1", True)


def test_answer_agenda_edges(data_dir, bundle):
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: hub(base)["clusters"])
        tok = token_of(base)
        h = {"x-askp-term-token": tok}
        assert httpx.post(base + "/api/agenda/bazaar/zzz-9", json={"answer": "x"}, headers=h).status_code == 404
        assert httpx.post(base + "/api/agenda/nope/sim-1", json={"answer": "x"}, headers=h).status_code == 404
        assert httpx.post(base + "/api/agenda/bazaar/?7", json={"answer": "x"}, headers=h).status_code == 404, "모양 안 맞는 줄은 답 못 함"
        assert httpx.post(base + "/api/agenda/bazaar/main-1", json={"answer": "   \n "}, headers=h).status_code == 400
        assert httpx.post(base + "/api/agenda/bazaar/main-1", json={"answer": "(a)"}, headers={"x-askp-term-token": "nope"}).status_code == 403
        assert httpx.post(base + "/api/agenda/bazaar/main-1", json={"answer": "(a)"},
                          headers={**h, "Origin": "https://evil.example"}).status_code == 403
        # 대화형 소통용이 낸 안건 — 파일에만 적고, 넣을 길 없음을 알린다
        r = httpx.post(base + "/api/agenda/bazaar/main-1", json={"answer": "(a) 지움"}, headers=h, timeout=30)
        assert r.status_code == 200 and r.json()["delivered"]["ok"] is False and "대화형" in r.json()["delivered"]["reason"]
        # 미룸 — 상태만, 세션엔 미룸 알림
        r = httpx.post(base + "/api/agenda/bazaar/datasync-1", json={"state": "미룸"}, headers=h, timeout=30)
        assert r.status_code == 200 and r.json()["item"]["state"] == "미룸", r.text
        assert any(x["line"].startswith("[안건 답] datasync-1 — 미룸") for x in typed(bundle))
        assert httpx.post(base + "/api/agenda/bazaar/datasync-1", json={"state": "답함", "answer": "(a)"}, headers=h).status_code == 409
        assert httpx.post(base + "/api/agenda/bazaar/main-2", json={"state": "끝"}, headers=h).status_code == 400


def test_session_actions(data_dir, bundle):
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: hub(base)["solo"])
        tok = token_of(base)
        h = {"x-askp-term-token": tok}
        rf, dc = sid_of("report-fix")[:8], sid_of("doc-check")[:8]
        r = httpx.post(f"{base}/api/sessions/{rf}/act", json={"action": "approve"}, headers=h, timeout=30)
        assert r.status_code == 200 and r.json()["delivered"]["ok"], r.text
        assert [x["line"] for x in typed(bundle) if x["id"] == rf] == [""], "승인 = 빈 Enter 하나"
        r = httpx.post(f"{base}/api/sessions/{rf}/act", json={"action": "deny", "text": "보고서는 내일\n다시"}, headers=h, timeout=30)
        assert r.status_code == 200
        assert [x["line"] for x in typed(bundle) if x["id"] == rf][1:] == ["[ESC]", "보고서는 내일 / 다시"]
        # 승인 대기가 아닌 세션에 승인 → 409, 새 지시는 됨
        assert httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "approve"}, headers=h).status_code == 409
        r = httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "say", "text": "깨진 링크 목록도 남겨 줘"}, headers=h, timeout=30)
        assert r.status_code == 200 and [x["line"] for x in typed(bundle) if x["id"] == dc] == ["깨진 링크 목록도 남겨 줘"]
        assert httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "say", "text": " "}, headers=h).status_code == 400
        assert httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "rm"}, headers=h).status_code == 400
        assert httpx.post(f"{base}/api/sessions/deadbeef/act", json={"action": "say", "text": "x"}, headers=h).status_code == 404
        assert httpx.post(f"{base}/api/sessions/../act", json={"action": "say", "text": "x"}, headers=h).status_code in (400, 404)
        # 선택지 질문 대기(input needed): 승인 단추 대상은 아니고(409), 번호를 보내면 그대로 한 줄
        npk = sid_of("name-pick")[:8]
        assert httpx.post(f"{base}/api/sessions/{npk}/act", json={"action": "approve"}, headers=h).status_code == 409
        r = httpx.post(f"{base}/api/sessions/{npk}/act", json={"action": "say", "text": "2"}, headers=h, timeout=30)
        assert r.status_code == 200 and [x["line"] for x in typed(bundle) if x["id"] == npk] == ["2"]
        # 대화형 세션은 bg 가 아니라 못 보냄
        assert httpx.post(f"{base}/api/sessions/{sid_of('딴 일')[:8]}/act", json={"action": "say", "text": "x"}, headers=h).status_code == 404


def test_restart_keeps_answers_and_no_claude_runs(data_dir, bundle):
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: hub(base)["clusters"])
        tok = token_of(base)
        assert httpx.post(base + "/api/agenda/youtube/notes-1", json={"answer": "(a) 한 쪽"},
                          headers={"x-askp-term-token": tok}, timeout=30).status_code == 200
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["clusters"] else None)(hub(base)))
        assert all(x.get("item", {}).get("id") != "notes-1" for x in h["waiting"]), "재시작 뒤에도 답한 안건은 닫힘"
        assert h["deliveries"] and h["deliveries"][0]["item"] == "notes-1", "보낸 기록도 남음"
        before = len(typed(bundle))
        for _ in range(5):
            hub(base)
            time.sleep(0.2)
        assert len(typed(bundle)) == before, "허브를 읽기만 해서는 세션에 붙지 않는다 (attach = claude 실행은 사람이 누를 때만)"


def test_draft_in_input_blocks_typing(data_dir, bundle):
    """바깥 터미널에서 붙어 쓰던 글이 입력 칸에 있으면 화면이 글을 넣지 않는다 (structure.md §4 ③, 12-19).
    진짜 claude 는 쓰던 글을 세션에 두고 다른 attach 에도 보여 준다 — 가짜도 같게(draft-<id>.txt)."""
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: hub(base)["solo"] and hub(base)["clusters"])
        h = {"x-askp-term-token": token_of(base)}
        dc, sim = sid_of("doc-check")[:8], sid_of("bazaar-sim")[:8]
        (bundle / f"draft-{dc}.txt").write_text("내가 터미널에서 쓰던", encoding="utf-8")
        r = httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "say", "text": "깨진 링크도"}, headers=h, timeout=30)
        d = r.json()["delivered"]
        assert r.status_code == 200 and d["ok"] is False and "쓰던 글" in d["reason"], d
        assert not [x for x in typed(bundle) if x["id"] == dc], "섞인 줄이 들어가지 않음"
        # 같은 요청 2회 — 여전히 안 넣음
        assert httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "say", "text": "깨진 링크도"}, headers=h, timeout=30).json()["delivered"]["ok"] is False
        # 쓰던 글을 지우면 다시 넣는다
        (bundle / f"draft-{dc}.txt").write_text("", encoding="utf-8")
        r = httpx.post(f"{base}/api/sessions/{dc}/act", json={"action": "say", "text": "깨진 링크도"}, headers=h, timeout=30)
        assert r.json()["delivered"]["ok"] is True and [x["line"] for x in typed(bundle) if x["id"] == dc] == ["깨진 링크도"]
        # 안건 답도 같다 — 답은 task 파일에 남고(기록), 세션에는 안 들어가며 이유가 온다
        (bundle / f"draft-{sim}.txt").write_text("abc", encoding="utf-8")
        r = httpx.post(base + "/api/agenda/bazaar/sim-1", json={"answer": "(b)"}, headers=h, timeout=30)
        j = r.json()
        assert r.status_code == 200 and j["item"]["state"] == "답함" and j["delivered"]["ok"] is False and "쓰던 글" in j["delivered"]["reason"]
        assert not [x for x in typed(bundle) if x["id"] == sim]
        # 다시 보내기 (12-19 끝 검토 A6 — 카드는 빠졌는데 세션은 답을 못 받음): 쓰던 글이 그대로면 또 안 넣음 → 지우면 한 번 넣음 → 두 번째는 거부
        rs = lambda item: httpx.post(f"{base}/api/agenda/bazaar/{item}/resend", json={}, headers=h, timeout=30)
        und = lambda: {(w["task"], w["item"]["id"]): w for w in hub(base)["waiting"] if w.get("undelivered")}
        # 못 넣은 답은 대기열에 '못 넣음'으로 남는다 — 막힘으로 세고, 끝난 것처럼 수가 줄지 않게 (최종 평가 2회차 ⑦)
        u = wait(lambda: und().get(("bazaar", "sim-1")))
        assert u["item"]["state"] == "답함" and "쓰던 글" in u["undelivered"]["reason"] and u["target_bg"] == sim
        assert not [w for w in hub(base)["waiting"] if w["type"] == "agenda" and w["item"]["id"] == "sim-1" and not w.get("undelivered")], "열린 카드와 겹치지 않음"
        rs_yt = lambda: httpx.post(f"{base}/api/agenda/youtube/notes-1/resend", json={}, headers=h, timeout=30)
        assert rs("sim-1").json()["delivered"]["ok"] is False and not [x for x in typed(bundle) if x["id"] == sim]
        (bundle / f"draft-{sim}.txt").write_text("", encoding="utf-8")
        r = rs("sim-1")
        assert r.status_code == 200 and r.json()["delivered"]["ok"] is True, r.text
        assert [x["line"] for x in typed(bundle) if x["id"] == sim] == ["[안건 답] sim-1 — (b)"], typed(bundle)
        assert rs("sim-1").status_code == 409, "이미 넣은 답은 다시 넣지 않음"
        wait(lambda: ("bazaar", "sim-1") not in und())
        assert rs("datasync-1").status_code == 409, "아직 열린 안건은 보낼 답이 없음"
        assert httpx.post(f"{base}/api/agenda/bazaar/sim-1/resend", json={}, timeout=30).status_code == 403, "토큰 없으면 거부"
        # 입력 칸이 안 보이면(권한 창이 떠 있음) 글을 넣지 않는다 — 숫자가 선택지를 고를 수 있어서 (끝 검토 A6: 못 찾으면 그냥 넣던 구멍)
        nt = sid_of("yt-notes")[:8]
        (bundle / f"dialog-{nt}").write_text("", encoding="utf-8")
        r = httpx.post(base + "/api/agenda/youtube/notes-1", json={"answer": "(a)"}, headers=h, timeout=30).json()
        assert r["delivered"]["ok"] is False and "입력 칸을 못 찾아" in r["delivered"]["reason"], r
        assert not [x for x in typed(bundle) if x["id"] == nt]
        (bundle / f"dialog-{nt}").unlink()
        wait(lambda: ("youtube", "notes-1") in und())
        # 사람이 터미널에서 직접 전했으면 '직접 전함'으로 내린다 — 세션엔 안 감, 다시 보내기도 거부
        dv = lambda: httpx.post(f"{base}/api/agenda/youtube/notes-1/delivered", json={}, headers=h, timeout=30)
        assert dv().status_code == 200 and dv().status_code == 409, "두 번째는 내릴 것이 없음"
        wait(lambda: ("youtube", "notes-1") not in und())
        assert rs_yt().status_code == 409 and not [x for x in typed(bundle) if x["id"] == nt]
        assert httpx.post(f"{base}/api/agenda/youtube/notes-1/delivered", json={}, timeout=30).status_code == 403
        # 승인(권한 창)은 쓰던 글을 보지 않는다 — ❯ 가 고르는 표시라서
        rf = sid_of("report-fix")[:8]
        (bundle / f"draft-{rf}.txt").write_text("xyz", encoding="utf-8")
        assert httpx.post(f"{base}/api/sessions/{rf}/act", json={"action": "approve"}, headers=h, timeout=30).json()["delivered"]["ok"] is True


def test_permission_wait_shows_pending_call(data_dir, bundle):
    """승인 대기 카드 = 결과가 아직 안 온 도구 호출 그대로 (12-19 최종 평가 ⑦: 무엇을 허용하는지 안 보이는데 허용이 가장 쉬운 동작).
    부정: 결과가 오면 사라짐 / 다음 응답이 오면(끊긴 호출) 사라짐 / 승인 대기가 아닌 기다림엔 없음."""
    app = make(data_dir, bundle)
    app.state.monitor.usage_every = 0.1                 # 기록 꼬리 읽기 간격 (기본 10초) — 덧붙인 줄을 시험 시간 안에 읽게
    with serve(app) as base:
        sess = lambda: {s["name"]: s for s in hub(base)["sessions"]}
        s = wait(lambda: (lambda x: x if x.get("report-fix", {}).get("pending_tools") else None)(sess()))
        rf = s["report-fix"]["pending_tools"]
        assert [(t["tool"], t["what"], t["kind"]) for t in rf] == [("Bash", "python build_report.py --all --out reports/", "cmd")], rf
        ds = s["bazaar-datasync"]["pending_tools"]
        assert ds and ds[0]["tool"] == "Edit" and ds[0]["what"].endswith("data/convert.py") and ds[0]["size"] == "-2줄 +4줄", ds
        assert s["name-pick"]["waiting_for"] == "input needed" and s["name-pick"]["pending_tools"] == [], "선택지 질문 대기엔 없음"
        assert all(not x["pending_tools"] for n, x in s.items() if x["waiting_for"] != "permission prompt"), "승인 대기만"
        # 결과가 오면 사라진다 (세션 상태는 아직 승인 대기로 남아 있어도)
        p = next(bundle.rglob(f"{sid_of('report-fix')}.jsonl"))
        tid = next(c["id"] for ln in p.read_text(encoding="utf-8").splitlines() if '"tool_use"' in ln
                   for c in json.loads(ln)["message"]["content"] if c.get("name") == "Bash")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "timestamp": "2026-12-19T00:00:00Z", "sessionId": sid_of("report-fix"),
                                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}) + "\n")
        wait(lambda: sess()["report-fix"]["pending_tools"] == [])
        # 결과 없이 다음 응답이 오면 끊긴 호출 — 남기지 않는다
        p2 = next(bundle.rglob(f"{sid_of('bazaar-datasync')}.jsonl"))
        with open(p2, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-12-19T00:00:01Z", "sessionId": sid_of("bazaar-datasync"),
                                "message": {"role": "assistant", "id": "msg_after", "content": [{"type": "text", "text": "다시 시작합니다."}]}}) + "\n")
        wait(lambda: sess()["bazaar-datasync"]["pending_tools"] == [])


def test_decorated_blocks_reach_queue(data_dir, bundle):
    """세션이 블록을 마크다운으로 꾸며 써도(굵게·번호·인용·전각·붙여 씀) 대기열·알림에 오른다 — 예전엔 조용히 사라졌다 (12-19 끝 검토).
    본문 속 '[정할 것]' 낱말·코드 꼴은 항목이 아니다."""
    from session_dashboard.fake_monitor import Writer
    w = Writer(bundle)
    who = "유튜브 소통"
    text = ("(가짜) 정리 순서를 다시 봤어요. 블록은 `[정할 것]` 꼴로 쓰라고 하셨죠.\n\n"
            "**[정할 것]** 썸네일 글꼴 | (a) 고딕 (b) 명조 | 추천 (a) | 왜: 작은 화면에서 읽힘\n"
            "1. [정할 것] 올리는 요일 | (a) 화 (b) 목\n"
            "> ［정할 것］ 자막 색 | (a) 흰색 (b) 노랑\n"
            "- [정할것]: 끝 화면 길이 | (a) 5초 (b) 10초\n"
            "[정할 것] 다음 작업 | (a) 다음 쇼츠 주제 고르기(topic-pick, 백로그 갱신) (b) 롱폼 공개 실험 편성 (c) 다른 것 | 추천 (a) | 왜: 쇼츠가 96%\n"
            "**[알림] 7편 받아 적기 끝 — 고유명사 2곳 표시**")
    w.append(w.path(who), [w.text(who, time.time(), text)])
    with serve(make(data_dir, bundle)) as base:
        def titles():
            h = hub(base)
            asks = {x["ask"]["title"] for x in h["waiting"] if x["type"] == "ask" and (x.get("session") or {}).get("name") == who}
            notes = {n["note"]["title"] for n in h.get("notes", []) if (n.get("session") or {}).get("name") == who}
            return asks, notes
        asks, notes = wait(lambda: (lambda a, n: (a, n) if {"썸네일 글꼴", "올리는 요일", "자막 색", "끝 화면 길이"} <= a else None)(*titles()))
        assert "7편 받아 적기 끝 — 고유명사 2곳 표시" in notes, notes
        assert not any("꼴로 쓰라고" in a for a in asks), "본문 속 낱말은 항목이 아님"
        # 선택지 안 괄호는 표지가 아니다 — 예전엔 (a) 가 통째로 빠져 추천 단추가 사라졌다 (12-19 실사용)
        nx = next(x["ask"] for x in hub(base)["waiting"] if x["type"] == "ask" and x["ask"]["title"] == "다음 작업")
        assert [o["k"] for o in nx["options"]] == ["a", "b", "c"] and nx["rec"] == "a", nx
        assert nx["options"][0]["label"] == "다음 쇼츠 주제 고르기(topic-pick, 백로그 갱신)", nx["options"][0]


def test_card_background_from_report(data_dir, bundle):
    """정할 것 카드의 배경 = 세션 보고에서 질문·선택지·왜와 닿는 줄을 소제목째, 표 값엔 칸 이름. 앞 글의 혼잣말은 안 들어감 (12-19 "정보가 너무 압축돼서")."""
    with serve(make(data_dir, bundle)) as base:
        w = wait(lambda: next((x for x in hub(base)["waiting"] if x["type"] == "ask" and x["ask"]["title"] == "7~12편 정리 순서"), None))
        bg = w["background"]
        heads = [g["head"] for g in bg]
        lines = [l for g in bg for l in g["lines"]]
        assert "2. 노트를 찾는 사람" in heads, heads
        assert any("70%" in l for l in lines), lines                          # 추천 까닭(왜)의 근거 줄
        assert any(l.startswith("9편 — 조회 3,880회") for l in lines), lines   # 표 줄은 칸 이름과 함께
        assert not any("먼저 읽겠습니다" in l for l in lines), "앞 글 혼잣말이 배경에 들어감"
        assert not any(l.startswith("[정할 것]") for l in lines)
        assert sum(len(l) for l in lines) <= 1100 and len(lines) <= 8


def test_question_with_only_did_block_still_caught(data_dir, bundle):
    """본문이 사람에게 묻고 블록은 [진행함]뿐이면 글 속 질문 카드가 남는다. [정할 것]이 있으면 블록이 맡는다 (12-19 끝 검토의 구멍)."""
    from session_dashboard.fake_monitor import Writer
    w = Writer(bundle)
    who = "doc-check"
    w.append(w.path(who), [w.text(who, time.time(), "(가짜) 링크 점검 1차가 끝났습니다.\n\n1차를 끝난 것으로 볼지는 판정해 주실래요?\n\n"
                                                    "[진행함] 점검 결과 표를 README에 붙임 | 되돌리면: 표를 뺌")])
    with serve(make(data_dir, bundle)) as base:
        def text_asks():
            return [x for x in hub(base)["waiting"] if x["type"] == "ask" and x.get("src") == "text"
                    and (x.get("session") or {}).get("name") == who]
        got = wait(text_asks)
        assert any("판정해 주실래요" in q for q in got[0]["ask"]["questions"]), got[0]["ask"]
    w.append(w.path(who), [w.text(who, time.time() + 1, "[정할 것] 1차를 끝으로 볼지 | (a) 끝 (b) 더 봄 | 추천 (a)")])
    with serve(make(data_dir, bundle)) as base:
        wait(lambda: any(x["type"] == "ask" and x.get("src") == "block" and x["ask"]["title"] == "1차를 끝으로 볼지" for x in hub(base)["waiting"]))
        assert not [x for x in hub(base)["waiting"] if x["type"] == "ask" and x.get("src") == "text"
                    and (x.get("session") or {}).get("name") == who], "블록이 있으면 같은 물음을 두 번 올리지 않음"


def test_bundles_named_topics_assign_restart(data_dir, bundle):
    """묶음 = 이름 붙은 주제 (12-19 재정의, structure.md §3.1). 폴더로 나누지 않고, 묶음: > 상위: > 소통용 첫 말이 가리킨 task 순으로 정하고,
    모르는 세션은 '안 묶임' — 사람이 한 번 넣으면 그 세션과 그 세션의 항목이 옮겨 가고 재시작해도 남는다."""
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["clusters"] and x["sessions"] and any(b["key"] == "u:" for b in x["bundles"]) else None)(hub(base)))
        bs = {b["key"]: b for b in h["bundles"]}
        assert not [k for k in bs if k.startswith(("p:", "g:"))], "폴더·무리 노드가 남음"
        assert bs["t:bazaar"]["parent"] == "b:바자르"                       # 묶음: 줄
        assert bs["t:youtube"]["parent"] == "b:유튜브 채널 운영"              # 예전 꼴 상위: (task 이름 아님 → 묶음 이름)
        assert bs["t:panel5"]["parent"] == "b:신호소"                       # 상위: panel → panel 의 묶음을 따라감
        term = next(k for k in bs if k.startswith("t:terminal-") and bs[k]["sessions"])
        assert bs[term]["parent"] == "b:바자르", "터미널 묶음 = 스킬을 부른 대화형 세션의 첫 말이 가리킨 task(bazaar)의 묶음"
        assert bs["t:old-trial"]["parent"] is None and not bs["t:old-trial"]["active"]    # 이름 없는 지난 task 는 혼자, 끝남
        assert bs["b:바자르"]["folders"] == ["the_bazaar"]                   # 폴더는 꼬리표
        un = {s["name"] for s in h["sessions"] if s["bundle"] == "u:"}
        assert un == {"딴 일", "report-fix", "doc-check", "name-pick"}, un
        rf = next(s for s in h["sessions"] if s["name"] == "report-fix")
        assert {w["bundle"] for w in h["waiting"] if (w.get("session") or {}).get("session_id") == rf["session_id"]} == {"u:"}

        tok = token_of(base)
        H = {"x-askp-term-token": tok}
        url = base + "/api/bundles/assign"
        # 거부: 토큰 없음 / id 없음 / 모양 아님 / 이름 길이·줄바꿈
        assert httpx.post(url, json={"session_id": rf["session_id"], "bundle": "x"}).status_code == 403
        assert httpx.post(url, json={"bundle": "x"}, headers=H).status_code == 400
        assert httpx.post(url, json={"session_id": "../etc", "bundle": "x"}, headers=H).status_code == 400
        for bad in ("", "  ", "가" * 41, "a\nb"):
            assert httpx.post(url, json={"session_id": rf["session_id"], "bundle": bad}, headers=H).status_code == 400, bad
        # 넣기 2회 → 같은 결과
        for _ in range(2):
            r = httpx.post(url, json={"session_id": rf["session_id"], "id": rf["id"], "bundle": " 광고   보고서 "}, headers=H)
            assert r.status_code == 200 and r.json()["bundle"] == "광고 보고서", r.text
        h2 = wait(lambda: (lambda x: x if next(s for s in x["sessions"] if s["name"] == "report-fix")["bundle"] == "b:광고 보고서" else None)(hub(base)))
        assert "광고 보고서" in h2["bundle_names"]
        assert {w["bundle"] for w in h2["waiting"] if (w.get("session") or {}).get("session_id") == rf["session_id"]} == {"b:광고 보고서"}
        nb = next(b for b in h2["bundles"] if b["key"] == "b:광고 보고서")
        assert nb["sessions"] == [rf["session_id"]] and nb["folders"] == ["ad_report"] and nb["active"]
        # 새 묶음만 만들기 (세션 없음) — 나무에 끝난 묶음으로 보이고 고를 수 있다
        assert httpx.post(base + "/api/bundles", json={"name": "빈 묶음"}, headers=H).status_code == 201
        assert httpx.post(base + "/api/bundles", json={"name": "빈 묶음"}, headers=H).status_code == 200     # 2회 = 이미 있음
        assert httpx.post(base + "/api/bundles", json={"name": "a\nb"}, headers=H).status_code == 400
        h3 = wait(lambda: (lambda x: x if any(b["key"] == "b:빈 묶음" for b in x["bundles"]) else None)(hub(base)))
        eb = next(b for b in h3["bundles"] if b["key"] == "b:빈 묶음")
        assert not eb["active"] and eb["sessions"] == []
        # 본 때 기록도 새 묶음 키를 받는다
        assert httpx.post(base + "/api/seen", json={"bundle": "b:광고 보고서"}, headers=H).status_code == 200
        assert httpx.post(base + "/api/seen", json={"bundle": "u:"}, headers=H).status_code == 200

    # 재시작 — 넣은 것·만든 묶음이 남는다. 그다음 빼기(null) → 다시 안 묶임
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["sessions"] and any(s["name"] == "report-fix" for s in x["sessions"]) else None)(hub(base)))
        rf = next(s for s in h["sessions"] if s["name"] == "report-fix")
        assert rf["bundle"] == "b:광고 보고서" and "빈 묶음" in h["bundle_names"]
        H = {"x-askp-term-token": token_of(base)}
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": rf["session_id"], "bundle": None}, headers=H).status_code == 200
        wait(lambda: next(s for s in hub(base)["sessions"] if s["name"] == "report-fix")["bundle"] == "u:")


def test_bundle_delete(data_dir, bundle):
    """프로젝트 삭제 (12-19 "프로젝트 삭제도 있으면 좋겠는데") — 나무·이름 목록에서 빠지고 넣어 둔 세션은 미정으로, task 파일은 그대로.
    남은 일(정할 것·진행 중 일감·그 프로젝트로 정해진 세션)이 있으면 409. 지운 뒤 같은 이름으로 세션을 넣으면 다시 보인다. 재시작해도 지운 채."""
    url = "/api/bundles/delete"
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["sessions"] and any(b["key"] == "b:바자르" for b in x["bundles"]) else None)(hub(base)))
        H = {"x-askp-term-token": token_of(base)}
        assert httpx.post(base + url, json={"name": "x"}).status_code == 403
        for bad in ("", "a\nb", "가" * 41, 3):
            assert httpx.post(base + url, json={"name": bad}, headers=H).status_code == 400, bad
        assert httpx.post(base + url, json={"name": "없는 이름"}, headers=H).status_code == 404
        r = httpx.post(base + url, json={"name": "바자르"}, headers=H)          # 진행 중 일감이 있음
        assert r.status_code == 409 and "진행 중 일감" in r.json()["detail"], r.text
        # 사람이 넣은 세션 하나만 있는 프로젝트 — 지우면 그 세션은 미정으로
        rf = next(s for s in h["sessions"] if s["name"] == "report-fix")
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": rf["session_id"], "bundle": "지울 것"}, headers=H).status_code == 200
        wait(lambda: any(b["key"] == "b:지울 것" for b in hub(base)["bundles"]))
        # 규칙으로 든 세션도 지울 때 미정으로 (12-19 사용자 캡처: '이 프로젝트로 정해진 세션 1개'로 거절돼 못 지움) — report-fix 는 정할 것째 미정으로
        r = httpx.post(base + url, json={"name": "지울 것"}, headers=H)
        assert r.status_code == 200 and r.json()["moved"] == 1, r.text
        h1 = wait(lambda: (lambda x: x if next(s for s in x["sessions"] if s["name"] == "report-fix")["bundle"] == "u:" else None)(hub(base)))
        assert {w["bundle"] for w in h1["waiting"] if (w.get("session") or {}).get("session_id") == rf["session_id"]} == {"u:"}
        # 바자르 소통용(규칙으로 바자르에 든 대화형)을 지운 이름에 넣었다 빼도 규칙은 그대로 — 여기선 딴 일로 다시
        dd = next(s for s in h["sessions"] if s["name"] == "딴 일")
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": dd["session_id"], "bundle": "지울 것"}, headers=H).status_code == 200
        wait(lambda: next(s for s in hub(base)["sessions"] if s["name"] == "딴 일")["bundle"] == "b:지울 것")
        r = httpx.post(base + url, json={"name": "지울 것"}, headers=H)
        assert r.status_code == 200 and r.json()["moved"] == 1, r.text
        h2 = wait(lambda: (lambda x: x if next(s for s in x["sessions"] if s["name"] == "딴 일")["bundle"] == "u:" else None)(hub(base)))
        assert "b:지울 것" not in {b["key"] for b in h2["bundles"]} and "지울 것" not in h2["bundle_names"]
        assert httpx.post(base + url, json={"name": "지울 것"}, headers=H).status_code == 404       # 2회 — 이미 없음
        # 끝난 일감만 있는 이름(task 머리 줄로 정해진 것)은 지우면 그 일감까지 숨김, task 파일은 그대로
        assert httpx.post(base + "/api/bundles", json={"name": "빈 것"}, headers=H).status_code == 201
        assert httpx.post(base + url, json={"name": "빈 것"}, headers=H).status_code == 200
    # 재시작 — 지운 채. 같은 이름으로 세션을 넣으면 다시 보인다
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["sessions"] else None)(hub(base)))
        assert "빈 것" not in h["bundle_names"] and not any(b["key"] in ("b:빈 것", "b:지울 것") for b in h["bundles"])
        H = {"x-askp-term-token": token_of(base)}
        dd = next(s for s in h["sessions"] if s["name"] == "딴 일")
        assert dd["bundle"] == "u:"
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": dd["session_id"], "bundle": "지울 것"}, headers=H).status_code == 200
        wait(lambda: any(b["key"] == "b:지울 것" for b in hub(base)["bundles"]))


def test_hub_session_spanning_bundles(data_dir, bundle):
    """진행 중 task 둘 이상의 서로 다른 묶음에 걸친 소통 세션 = 지휘(h:). 같은 묶음 안 task 여럿이면 지휘가 아니다."""
    from session_dashboard.fake_monitor import BZ_COORD
    t = bundle / "tasks" / "youtube.md"
    t.write_text(t.read_text(encoding="utf-8").replace("소통용: 유튜브 소통", f"소통용: {BZ_COORD}"), encoding="utf-8")
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if any(b["key"] == "h:" for b in x["bundles"]) else None)(hub(base)), timeout=12)
        hb = next(b for b in h["bundles"] if b["key"] == "h:")
        names = {s["name"] for s in h["sessions"] if s["session_id"] in hb["sessions"]}
        assert names == {BZ_COORD}, names
        assert next(s for s in h["sessions"] if s["name"] == BZ_COORD)["bundle"] == "h:"
        assert next(s for s in h["sessions"] if s["name"] == "bazaar-sim")["bundle"] == "t:bazaar"       # 띄운 일은 자기 묶음


def test_bundle_rename(data_dir, bundle):
    """프로젝트 이름 바꾸기 (12-19 "나중에 바꿔도 알아서 돌아갈 수 있게") — task 파일은 그대로 옛 이름을 적고 있어도 새 이름 아래로,
    세션·정할 것 번호도 따라감, 옛 이름으로 넣거나 만들면 새 이름으로, 되돌려 바꾸기, 합치기, 다른 프로젝트의 옛 이름은 409, 재시작해도 유지."""
    url = "/api/bundles/rename"
    def keys(x): return {b["key"] for b in x["bundles"]}
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if x["waiting"] and "b:바자르" in keys(x) else None)(hub(base)))
        H = {"x-askp-term-token": token_of(base)}
        assert httpx.post(base + url, json={"name": "바자르", "to": "x"}).status_code == 403
        for bad in ({"name": "바자르", "to": ""}, {"name": "바자르", "to": "a\nb"}, {"name": "바자르"}, {"name": "바자르", "to": "미정"}):
            assert httpx.post(base + url, json=bad, headers=H).status_code == 400, bad
        assert httpx.post(base + url, json={"name": "없는 이름", "to": "새것"}, headers=H).status_code == 404
        tasks0 = {b["key"] for b in h["bundles"] if b.get("parent") == "b:바자르"}
        nos0 = {w["key"]: (w["code"], w["no"]) for w in h["waiting"] if w["bundle"] == "b:바자르" or w["bundle"] in tasks0}
        sess0 = {s["name"] for s in h["sessions"] if s["bundle"] == "b:바자르"}
        assert tasks0 and nos0
        r = httpx.post(base + url, json={"name": "바자르", "to": "바자르 게임"}, headers=H)
        assert r.status_code == 200 and r.json() == {"ok": True, "name": "바자르 게임", "merged": False}, r.text
        h1 = wait(lambda: (lambda x: x if "b:바자르 게임" in keys(x) else None)(hub(base)))
        assert "b:바자르" not in keys(h1) and "바자르" not in h1["bundle_names"] and h1["aliases"] == {"바자르": "바자르 게임"}
        assert {b["key"] for b in h1["bundles"] if b.get("parent") == "b:바자르 게임"} == tasks0      # task 파일은 그대로 '바자르'
        assert {s["name"] for s in h1["sessions"] if s["bundle"] == "b:바자르 게임"} == sess0
        nos1 = {w["key"]: (w["code"], w["no"]) for w in h1["waiting"] if w["key"] in nos0}
        assert nos1 == {k: (c if c != "바자르" else "바자르 게임", n) for k, (c, n) in nos0.items()}, (nos0, nos1)   # 번호는 그대로
        # 옛 이름으로 세션을 넣거나 만들면 지금 이름으로
        dd = next(s for s in h["sessions"] if s["name"] == "딴 일")
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": dd["session_id"], "bundle": "바자르"}, headers=H).status_code == 200
        wait(lambda: next(s for s in hub(base)["sessions"] if s["name"] == "딴 일")["bundle"] == "b:바자르 게임")
        assert httpx.post(base + "/api/bundles", json={"name": "바자르"}, headers=H).json()["created"] is False
        # 같은 요청 2회: 옛 이름 → 지금 이름이라 바뀌는 것 없음
        assert httpx.post(base + url, json={"name": "바자르", "to": "바자르 게임"}, headers=H).json()["ok"]
        # 다른 프로젝트의 옛 이름은 못 씀
        assert httpx.post(base + "/api/bundles", json={"name": "딴 데"}, headers=H).status_code == 201
        wait(lambda: "b:딴 데" in keys(hub(base)))
        r = httpx.post(base + url, json={"name": "딴 데", "to": "바자르"}, headers=H)
        assert r.status_code == 409 and "예전 이름" in r.json()["detail"], r.text
        # 합치기: 딴 일을 '딴 데'로 옮긴 뒤 '딴 데' → '바자르 게임'
        assert httpx.post(base + "/api/bundles/assign", json={"session_id": dd["session_id"], "bundle": "딴 데"}, headers=H).status_code == 200
        wait(lambda: next(s for s in hub(base)["sessions"] if s["name"] == "딴 일")["bundle"] == "b:딴 데")
        r = httpx.post(base + url, json={"name": "딴 데", "to": "바자르 게임"}, headers=H)
        assert r.status_code == 200 and r.json()["merged"] is True, r.text
        h2 = wait(lambda: (lambda x: x if "b:딴 데" not in keys(x) else None)(hub(base)))
        assert next(s for s in h2["sessions"] if s["name"] == "딴 일")["bundle"] == "b:바자르 게임"
        nos = [w["no"] for w in h2["waiting"] if w.get("code") == "바자르 게임"]
        assert len(nos) == len(set(nos)), nos                                                      # 합쳐도 번호 안 겹침
    # 재시작 — 별칭 유지 (task 파일 '바자르' → 바자르 게임), 되돌려 바꾸기
    with serve(make(data_dir, bundle)) as base:
        h = wait(lambda: (lambda x: x if "b:바자르 게임" in keys(x) and x["sessions"] else None)(hub(base)))
        assert "b:바자르" not in keys(h) and {b["key"] for b in h["bundles"] if b.get("parent") == "b:바자르 게임"} == tasks0
        H = {"x-askp-term-token": token_of(base)}
        assert httpx.post(base + url, json={"name": "바자르 게임", "to": "바자르"}, headers=H).status_code == 200
        h = wait(lambda: (lambda x: x if "b:바자르" in keys(x) else None)(hub(base)))
        assert "b:바자르 게임" not in keys(h) and h["aliases"].get("바자르 게임") == "바자르" and "바자르" not in h["aliases"]
        assert {b["key"] for b in h["bundles"] if b.get("parent") == "b:바자르"} == tasks0
