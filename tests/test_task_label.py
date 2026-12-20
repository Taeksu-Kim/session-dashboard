"""task 이름표 E2E — 제목으로 요약기 한 번, SQLite, 제목이 바뀔 때만 다시, 요약과 같은 실행기·상한·끔 (tasks/askpanel-task-label.md).

부정 케이스: 화면 없을 때 안 부름 · 같은 제목 2바퀴 · 제목 바뀜 · task 새로 생김 · 재시작 · 끔 · 상한 · 영어 답 · 실패 뒤 간격 · 빈 제목.
"""
from __future__ import annotations

import json
import time

import httpx
import pytest

from session_dashboard import create_app
from session_dashboard.fake_monitor import Replayer, build, fake_agents
from session_dashboard.summarizer import FakeSummarizer, LABEL_CHARS, SummaryError, clean_label
from session_dashboard.taskfile import title_label
from conftest import Events, serve


@pytest.fixture
def bundle(tmp_path):
    return build(tmp_path / "bundle")


def make(data_dir, bundle, haiku=None, gap=0.0):
    haiku = haiku or FakeSummarizer("haiku")
    app = create_app(data_dir, sessions=lambda: [], tasks_dir=bundle / "tasks", projects_dir=bundle / "projects",
                     agents=fake_agents(bundle), summarizers={"haiku": haiku, "local": FakeSummarizer("local", ok=False)},
                     monitor_poll=0.1, summary_gap=gap, replay=0)
    app.state.summary.every = 0.1
    app.state.monitor.agents_every = 0.05
    app.state.monitor.tasks_every = 0.1
    return app, haiku


def labels(base) -> dict[str, tuple[str, str | None]]:
    return {r["name"]: (r["label"], r["label_model"]) for r in httpx.get(base + "/api/tasks").json()}


def label_calls(h: FakeSummarizer) -> list[str]:
    """보낸 묶음들에 든 이름표 항목 머리 ("줄임 이름: … · 제목: …") — 이름표는 요약과 같은 묶음에 탄다."""
    return [head for c in h.calls for k, head, _ in h.items(c) if k.startswith("t")]


def wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("조건이 안 맞음")


def test_title_label_fallback():
    # 맨 앞 프로젝트 이름은 제목 앞부분에서도 뗀다 (12-13 — 요약기 답만 떼서 꺼져 있을 때·만들기 전엔 "ask_panel …" 이 그대로 보였다)
    assert title_label('ask_panel "새 작업" 버튼: task 없이 소통용 bg 세션을 띄우고', "askp6") == '"새 작업" 버튼'
    assert title_label("ask_panel 을 task·세션 오버뷰 중심으로", "askp2") == "task·세션 오버뷰 중심으로"
    assert title_label("stock_agent 종목별 장부(ms-ledger)가 잘 됐나", "x").startswith("종목별 장부")
    assert title_label("claude_relay agents", "x") == "claude_relay agents", "뗀 뒤 한국어가 없으면 그대로"
    assert title_label("유튜브 채널 영상 정리", "youtube") == "유튜브 채널 영상 정리"
    long = "질문 탭 다시 만들기 + 작은 결함 (남은 문제 고치기)"
    out = title_label(long, "askp3")
    assert out.endswith("…") and len(out) <= 19 and long.startswith(out[:-1]), out
    assert title_label("", "dbt") == "dbt" and title_label("dbt", "dbt") == "dbt", "빈 제목·제목 없는 파일 → 줄임 이름"
    assert title_label("`ask_panel` **굵게**: 뒤", "x") == "굵게"
    assert title_label("`doc_reader` **굵게** 글: 뒤", "x") == "굵게 글"
    # 이름표 다듬기 — 첫 줄, 머리·따옴표·마침표 빼고, 길면 자름
    assert clean_label('이름표: "새 작업 버튼".\n설명') == "새 작업 버튼"
    assert len(clean_label("가" * 60)) <= LABEL_CHARS
    # 맨 앞 프로젝트 폴더 이름은 뗀다 (진짜 Haiku 가 지시를 어기고 붙임) — 남는 게 한국어일 때만
    assert clean_label("ask_panel 새 작업 버튼") == "새 작업 버튼"
    assert clean_label("`stock_agent` 장부 검토") == "장부 검토"
    assert clean_label("검토 지점 효과 (러프, 예비)") == "검토 지점 효과" and clean_label("(예비)") == "(예비)"
    assert clean_label("doc_reader serve") == "doc_reader serve" and clean_label("모델·effort 교차 실험") == "모델·effort 교차 실험"


def test_label_once_per_title(data_dir, bundle):
    app, haiku = make(data_dir, bundle)
    rp = Replayer(bundle, 0)
    with serve(app) as base:
        rp.step()
        time.sleep(0.6)
        assert label_calls(haiku) == [], "화면(SSE)이 없으면 이름표도 안 부름"
        first = labels(base)
        assert all(lab and model is None for lab, model in first.values()), f"없는 동안은 제목 앞부분 — 빈칸 없음 {first}"
        assert first["panel8"][0] == '"새 작업" 버튼'
        ev = Events(base)
        wait(lambda: all(m == "fake-haiku" for _, m in labels(base).values()))
        n_tasks = len(first)
        assert len(label_calls(haiku)) == n_tasks, "task 마다 한 번"
        assert labels(base)["panel8"] == ("새 작업 버튼", "fake-haiku")
        ev.wait(lambda e: any(d["task"].get("label") == "새 작업 버튼" for d in e.of("task")))   # SSE 로 화면에 감
        assert "줄임 이름: panel8" in next(c for c in label_calls(haiku) if "panel8" in c), "프롬프트에 줄임 이름·제목"
        # 같은 제목 → 바퀴가 여러 번 돌아도 다시 안 부름
        time.sleep(0.8)
        assert len(label_calls(haiku)) == n_tasks
        # 제목이 바뀐 task 만 다시
        p = bundle / "tasks" / "panel7.md"
        text = p.read_text(encoding="utf-8").replace("총보 화살 무게:", "총보 화살 다시 그리기:", 1)
        p.write_text(text, encoding="utf-8")
        wait(lambda: labels(base)["panel7"] == ("화살 다시 그리기", "fake-haiku"))
        assert len(label_calls(haiku)) == n_tasks + 1
        # 새 task
        (bundle / "tasks" / "newone.md").write_text("# newone — 결론 직전 검토: 러프 실험\n끝 조건: x\n", encoding="utf-8")
        wait(lambda: labels(base).get("newone") == ("결론 직전 검토", "fake-haiku"))
        assert len(label_calls(haiku)) == n_tasks + 2
        # 비용은 요약과 같은 상한 계산에 들어감
        st = httpx.get(base + "/api/monitor/health").json()["summarizer"]
        assert st["spent_hour_usd"] >= (n_tasks + 2) * 0.0012 - 1e-9
        ev.close()
    # 재시작 → SQLite 에서 읽음, 다시 안 부름
    app2, haiku2 = make(data_dir, bundle)
    with serve(app2) as base:
        ev = Events(base)
        assert labels(base)["panel7"] == ("화살 다시 그리기", "fake-haiku")
        time.sleep(0.8)
        assert label_calls(haiku2) == [], "재시작 뒤에도 제목이 같으면 다시 안 부름"
        ev.close()


def test_label_off_cap_and_bad_answers(data_dir, bundle):
    haiku = FakeSummarizer("haiku", cost=0.0, label_cost=0.2)
    app, _ = make(data_dir, bundle, haiku, gap=0.3)
    app.state.summary.batch_labels = 1                  # 묶음마다 이름표 하나 — 상한은 묶음 사이에서 본다
    with serve(app) as base:
        # 끔 → 이름표도 안 부르고 제목 앞부분
        assert httpx.put(base + "/api/monitor/summarizer", json={"kind": "off"}).status_code == 200
        ev = Events(base)
        time.sleep(0.6)
        assert label_calls(haiku) == [] and all(m is None and lab for lab, m in labels(base).values())
        # 켬 → 0.2 × 3 = 0.6 ≥ 0.5 에서 멈춤 (요약과 같은 상한)
        httpx.put(base + "/api/monitor/summarizer", json={"kind": "haiku"})
        wait(lambda: not httpx.get(base + "/api/monitor/health").json()["summarizer"]["ok"])
        time.sleep(0.5)
        n = len(label_calls(haiku))
        assert n == 3, n
        st = httpx.get(base + "/api/monitor/health").json()["summarizer"]
        assert "상한" in st["reason"]
        got = labels(base)
        assert sum(1 for _, m in got.values() if m) == 3 and all(lab for lab, _ in got.values()), "못 만든 것은 제목 앞부분"
        ev.close()


class _Odd(FakeSummarizer):
    """첫 이름표는 영어, 다음은 실패, 그 뒤 정상."""

    def __init__(self):
        super().__init__("haiku", cost=0.0)
        self.mode = "english"

    def ask(self, prompt):
        p8 = [k for k, head, _ in self.items(prompt) if k.startswith("t") and "줄임 이름: panel8 " in head]
        if p8 and self.mode == "fail":
            self.calls.append(prompt)
            raise SummaryError("가짜 실패")
        raw, cost = super().ask(prompt)
        if p8 and self.mode == "english":
            ans = json.loads(raw)
            ans[p8[0]] = "New work button"
            raw = json.dumps(ans, ensure_ascii=False)
        return raw, cost


def test_label_english_and_failure(data_dir, bundle):
    odd = _Odd()
    app, _ = make(data_dir, bundle, odd, gap=0.3)
    with serve(app) as base:
        ev = Events(base)
        wait(lambda: sum(1 for _, m in labels(base).values() if m) == len(labels(base)) - 1)
        p8 = lambda: [c for c in label_calls(odd) if "panel8" in c]  # noqa: E731
        assert len(p8()) == 1
        assert labels(base)["panel8"] == ('"새 작업" 버튼', None), "영어 답은 버리고 제목 앞부분 (프로젝트 이름 뗌)"
        time.sleep(0.8)
        assert len(p8()) == 1, "영어로 답한 제목은 묶음이 여러 번 돌아도 다시 안 부름 (제목이 바뀌면 다시)"
        # 제목이 바뀜 → 다시, 이번엔 묶음 통째 실패 → 다음 간격에 한 번 더 → 2번 연속 실패면 그 task 만 쉰다
        odd.mode = "fail"
        p = bundle / "tasks" / "panel8.md"
        p.write_text(p.read_text(encoding="utf-8").replace("버튼:", "단추:", 1), encoding="utf-8")
        wait(lambda: len(p8()) == 3)
        time.sleep(1.0)
        assert len(p8()) == 3 and labels(base)["panel8"][1] is None, "2번 연속 실패 → 쉼 (간격마다 다시 부르지 않음)"
        assert httpx.get(base + "/api/tasks").status_code == 200
        ev.close()


def test_cached_label_tidied_on_load(data_dir, bundle):
    """다듬기 규칙보다 먼저 저장된 이름표 ("ask_panel 새 작업 버튼 세션 연결" — 12-13 8778 DB 5건)도 지금 규칙으로 보인다.
    제목이 안 바뀌었으니 요약기는 다시 안 부른다 (순수 함수로 다듬기)."""
    import sqlite3
    from session_dashboard.taskfile import parse_task
    app, _ = make(data_dir, bundle)
    with serve(app):
        pass                                            # 표 만들기
    title = parse_task(bundle / "tasks" / "panel8.md").title
    db = sqlite3.connect(data_dir / "session_dashboard.sqlite")
    db.execute("insert into task_label(task, title, text, at, model, cost_usd) values (?,?,?,?,?,?)",
               ("panel8", title, "ask_panel 새 작업 버튼 세션 연결", time.time(), "haiku", 0.0001))
    db.execute("insert into task_label(task, title, text, at, model, cost_usd) values (?,?,?,?,?,?)",
               ("panel4", parse_task(bundle / "tasks" / "panel4.md").title, "panel4 터미널 칸", time.time(), "haiku", 0.0001))
    db.commit(); db.close()
    app, h = make(data_dir, bundle)
    with serve(app) as base:
        lab = labels(base)
        assert lab["panel8"] == ("새 작업 버튼 세션 연결", "haiku") and lab["panel4"] == ("터미널 칸", "haiku")
        ev = Events(base)                               # 화면이 열려도 이 둘은 제목이 그대로라 다시 안 부름
        wait(lambda: sum(1 for _, m in labels(base).values() if m) == len(labels(base)))
        assert not [c for c in label_calls(h) if "panel8" in c or "panel4" in c]
        ev.close()
