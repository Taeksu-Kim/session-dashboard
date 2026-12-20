"""가짜 task·세션 기록 묶음 + 재생기 — 화면 개발·캡처·E2E 용 (`ASKP_FAKE=1`). 진짜 기록 내용은 하나도 없다.

묶음 (`build(out_dir, now)`):
  tasks/bazaar.md · tasks/youtube.md · tasks/old-trial.md     task 파일 3개 (마지막은 전부 정리된 지난 task)
  agents.json                                                  `claude agents --json` 대신 (task 밖 세션 하나 포함 → 화면에 안 나와야 함)
  extra_agents.json                                            터미널 칸 '새 세션'(fake_term --bg)이 더한 세션 (재생기가 안 덮어씀)
  projects/-home-fake-side-projects/<세션>.jsonl (+ <세션>/subagents/agent-*.jsonl·meta.json)
재생기 (`Replayer`): 몇 초마다 기록에 사건을 덧붙인다 — 도구 호출·글·세션끼리 메시지·서브에이전트 시작/끝·상태 바뀜·idle 알림.
`python -m session_dashboard.fake_monitor <폴더>` 로 묶음만 만들어 볼 수 있다.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

CWD = "/home/fake/side_projects"
# 프로젝트 판(12-18): 바자르는 작업 공간의 다른 묶음 폴더(진짜: <다른 작업 폴더>), 나머지는 side_projects 아래 — 만진 파일로 귀속
BZ_ROOT = "/home/fake/games/the_bazaar"
PROJECT_ROOTS = [CWD, "/home/fake", "/home/fake/games"]   # 가짜 경로는 디스크에 없어 묶음 폴더(games) 판정이 안 되므로 뿌리로 준다
# 이름은 진짜 길이로 (짧은 가짜 이름만 쓰면 화면의 이름 잘림을 못 잡는다 — 12-12 진짜 기록에서만 'a…' 로 잘림이 보임)
BZ_COORD = "바자르 계산기 교정과 덱 페이지 조율"       # 소통용 (진짜 예: "Claude의 다중 세션 인식 수준")
BZ_SIM, BZ_DATA, BZ_PAGE = "bazaar-sim", "bazaar-datasync", "bazaar-page"
FOLDER = "-home-fake-side-projects"


def sid_of(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "askp-fake/" + name))


PIDS = {BZ_COORD: 41001, "유튜브 소통": 41002, BZ_SIM: 41011, BZ_DATA: 41012, "yt-stt": 41021, "yt-notes": 41022,
        "딴 일": 41099, "여러 세션 운영 방식과 질문 패널 조율": 41003, "panel-api": 41031, "panel-ui": 41032,
        "바자르 드래곤 템포덱 승률": 41004, "bz10-helper": 41041, "report-fix": 41051, "doc-check": 41052, "name-pick": 41053}
# task 밖 개별 bg 세션 (허브의 '개별 세션') — 하나는 권한 승인 대기, 하나는 할 일 끝
SOLO_BG = {"report-fix": ("blocked", "Running python build_report.py --all — 주간 보고서 다시 만들기 (가짜)"),
           "doc-check": ("done", "문서 링크 점검 끝 — 깨진 링크 3개 고침 (가짜)"),
           "name-pick": ("asking", "보고서 파일 이름 규칙을 고르세요 (가짜)")}
DETAIL = {BZ_SIM: "교정 시험 12개 돌리는 중 (가짜)", BZ_DATA: "Editing data/convert.py — 새 기록 형식으로 바꾸기 (가짜)",
          "yt-stt": "7편 받아 적는 중 (가짜)", "yt-notes": "정리 노트 6편 끝 (가짜)"}
# 터미널에서 연 세션이 multi-session 스킬을 부르고 task 파일 없이 서브에이전트로 나눈 모양 (진짜 예: 12-12 바자르 세션)
TERM = "바자르 드래곤 템포덱 승률"          # 살아 있는 대화형 — 진행 중 묶음
TERM_OLD = "롱폼 다음 주제 고르기"          # 꺼진 대화형 — 끝남 묶음
TERM_ARGS = ("바자르: 지금까지 만든 자산(페이지·기록·데이터)만 써서, 사용자가 \"10승 하고 싶다\"고 할 때 흐름이 어디서 막히는지 "
             "담당자 다섯이 각자 시각으로 점검하고 통합 전략을 낸다")
TERM_SUBS = [  # (설명, 모델, effort, 끝?, 끝 보고) — 앞 셋 끝, 넷째 진행, 다섯째는 끝 표시 없이 오래 조용
    ("담당: 전략가", "sonnet", "high", True, "ISSUES 근거: README 63줄을 열어 읽음. 상인 풀 표가 10승 흐름의 3일차 선택을 설명하지 못함 — "
                                        "명성 값이 페이지와 데이터에서 다르다 (페이지 12, data/merchants.json 10)."),
    ("담당: 구성", "sonnet", "high", True, "PASS — 구성 시각으로 막히는 곳 없음. 다만 초반 아이템 표가 금 등급만 있어 은 등급 시작을 못 따라감."),
    ("담당: 강화·스킬", "sonnet", "high", True, "ISSUES (수치 2개 고칠 것, 빠진 결정 1개) 근거: 인챈트 기록 README 와 대조. 장전 규칙이 두 곳에서 다르게 적힘."),
    ("담당: 경로·PvE", "sonnet", "high", False, None),
    ("담당: 근거", "haiku", "low", False, None),
    ("통합전략: 전략가", "claude-opus-5-5", "xhigh", False, None),
]


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _hm(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


class Writer:
    """jsonl 줄 만들기."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.proj = root / "projects" / FOLDER
        self.proj.mkdir(parents=True, exist_ok=True)
        self.n = 0

    def path(self, who: str) -> Path:
        return self.proj / f"{sid_of(who)}.jsonl"

    def sub_dir(self, who: str) -> Path:
        d = self.proj / sid_of(who) / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _base(self, typ: str, who: str, at: float) -> dict:
        self.n += 1
        return {"type": typ, "timestamp": _iso(at), "sessionId": sid_of(who), "uuid": str(uuid.uuid4()), "cwd": CWD}

    def append(self, path: Path, rows: list[dict]) -> None:
        with open(path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def tool(self, who: str, at: float, name: str, inp: dict, tid: str | None = None) -> dict:
        d = self._base("assistant", who, at)
        d["message"] = {"role": "assistant", "id": f"msg_fake_{uuid.uuid4().hex[:16]}", "content": [{"type": "tool_use", "id": tid or f"toolu_{uuid.uuid4().hex[:20]}",
                                                         "name": name, "input": inp}]}
        return d

    def text(self, who: str, at: float, text: str) -> dict:
        d = self._base("assistant", who, at)
        d["message"] = {"role": "assistant", "id": f"msg_fake_{uuid.uuid4().hex[:16]}", "content": [{"type": "text", "text": text}]}
        return d

    def human(self, who: str, at: float, text: str) -> dict:
        """사람이 친 말 — 첫 말이 tasks/<이름>.md 를 가리키면 그 task 의 묶음으로 간다 (monitor._session_bundle)."""
        d = self._base("user", who, at)
        d["message"] = {"role": "user", "content": text}
        return d

    def tool_result(self, who: str, at: float, text: str) -> dict:
        d = self._base("user", who, at)
        d["message"] = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_x", "content": text}]}
        return d

    def received(self, to: str, at: float, frm: str, body: str) -> dict:
        d = self._base("user", to, at)
        d["message"] = {"role": "user", "content": f'<cross-session-message from="uds:/run/user/1000/cc-socks/{PIDS.get(frm, 1)}.sock" '
                                                   f'from-name="{frm}" from-mode="prompting">\n{body}\n</cross-session-message>'}
        d["origin"] = {"kind": "peer", "name": frm, "body": body}
        return d

    def idle(self, to: str, at: float, who: str, report: str) -> dict:
        d = self._base("user", to, at)
        d["message"] = {"role": "user", "content": f'[Cross-session idle notice] "{who}", which you asked to be notified about, '
                                                   f"is idle now — it finished a turn at {time.strftime('%H:%M', time.localtime(at))}. "
                                                   f"Its harness reports: «{report}». This is an automated notice."}
        return d

    def exited(self, to: str, at: float, who: str) -> dict:
        d = self._base("user", to, at)
        d["message"] = {"role": "user", "content": f'[Cross-session idle notice] "{who}", which you asked to be notified about, '
                                                   "has exited (at 00:00) before going idle; it will not process further messages."}
        return d

    def notification(self, to: str, at: float, task_id: str, summary: str) -> dict:
        d = self._base("user", to, at)
        d["message"] = {"role": "user", "content": f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>\n"
                                                   f"<summary>{summary}</summary>\n</task-notification>"}
        return d

    def send(self, frm: str, at: float, to: str, body: str) -> list[dict]:
        """보낸 쪽 SendMessage (받는 쪽 줄은 따로)."""
        # summary 는 모델이 쓰는 짧은 글 — 글자 수로 자르면 'tasks/panel5' 가 'tasks/panel' 로 잘려 다른 task 이름이 된다
        return [self.tool(frm, at, "SendMessage", {"to": to, "message": body, "summary": body.split("\n")[0].split(" — ")[0]})]

    def noise(self, who: str, at: float) -> list[dict]:
        a = self._base("attachment", who, at)
        a["attachment"] = {"type": "fake"}
        r = self._base("api-request", who, at)
        return [a, r]

    def title(self, who: str, at: float, title: str) -> dict:
        return {"type": "ai-title", "aiTitle": title, "sessionId": sid_of(who)}

    def cost(self, who: str, usd: float) -> dict:
        return {"type": "cost-state", "sessionId": sid_of(who), "totalCostUSD": usd}

    def said(self, who: str, at: float, text: str, ctx: int, model: str = "claude-opus-5-5") -> dict:
        """usage 가 붙은 응답 — 맥락 크기(input + 캐시 읽기 + 캐시 쓰기)를 화면이 읽는다 (진짜 기록 모양)."""
        d = self._base("assistant", who, at)      # 글 없는 응답 — 화면의 '마지막 말'을 바꾸지 않게 (usage 만 읽힘)
        d["message"] = {"role": "assistant", "id": f"msg_fake_{uuid.uuid4().hex[:16]}", "content": [], "model": model}
        d["message"].update(usage={"input_tokens": 6, "cache_read_input_tokens": ctx - 2006, "cache_creation_input_tokens": 2000,
                                                "output_tokens": 300})
        return d

    def subagent(self, parent: str, at: float, aid: str, desc: str, model: str, finished: bool, tool_use_id: str,
                 steps: list[tuple[str, dict]], effort: str | None = None, report: str | None = None, gap: float = 7) -> None:
        d = self.sub_dir(parent)
        rows = []
        u = self._base("user", parent, at)
        u.update({"isSidechain": True, "agentId": aid, "message": {"role": "user", "content": f"(가짜 지시) {desc}"}})
        rows.append(u)
        for i, (name, inp) in enumerate(steps):
            rows.append(self.tool(parent, at + 5 + i * gap, name, inp))
        if report:      # 끝 보고 — 진짜 서브에이전트 기록 끝의 SubagentHandback 도구 (12-13 CLI 2.1.346)
            rows.append(self.tool(parent, at + 5 + len(steps) * gap, "SubagentHandback", {"message": report}))
        self.append(d / f"agent-{aid}.jsonl", rows)
        self.meta(parent, aid, desc, model, finished, tool_use_id, effort)

    def meta(self, parent: str, aid: str, desc: str, model: str, finished: bool, tool_use_id: str, effort: str | None = None) -> None:
        p = self.sub_dir(parent) / f"agent-{aid}.meta.json"
        tmp = p.with_suffix(".tmp")
        m = {"agentType": "general-purpose", "description": desc, "toolUseId": tool_use_id,
             "spawnDepth": 1, "model": model, "finished": finished}
        if effort:
            m["effort"] = effort
        tmp.write_text(json.dumps(m, ensure_ascii=False))
        os.replace(tmp, p)

    def skill(self, who: str, at: float, skill: str, args: str, bg: bool = False) -> dict:
        d = self.tool(who, at, "Skill", {"skill": skill, "args": args})
        if bg:
            d["sessionKind"] = "bg"     # bg 세션의 줄 모양 (12-13 실측) — 터미널 묶음에서 빠져야 함
        return d


def _task_md(name: str, title: str, goal: str, coord: str, roles: list[tuple[str, str, str]], decisions: list[str],
             status: list[str], sessions: list[tuple[float, str, str, str]], head: list[str] | None = None,
             policy: list[str] | None = None, checklist: list[str] | None = None) -> str:
    out = [f"# {name} — {title}", f"끝 조건: {goal}", f"소통용: {coord}", *(head or [])]
    if policy:
        out += ["", "## 정책  (가짜 — 인터뷰 칸마다 (사람)·(초안)·(가정))"] + policy
    if checklist:
        out += ["", "## 체크리스트  (가짜)"] + checklist
    out += ["", "## 역할", "| 세션 | 맡을 일 | 맡을 파일 | 시작 |", "|---|---|---|---|"]
    out += [f"| {s} | {d} | {o} | 동시 |" for s, d, o in roles]
    out += ["", "## 결정"] + [f"- {d}" for d in decisions]
    out += ["", "## 상태"] + [f"- {s}" for s in status]
    out += ["", "## 세션"]
    for at, act, who, role in sessions:
        verb = "띄움" if act == "spawn" else "정리"
        tail = f" — {role} — 맡은 파일: (가짜) — 폴더 {CWD} — 모드 auto" if act == "spawn" else ""
        out.append(f"- {_hm(at)} {verb} `{who}` (id {sid_of(who)[:8]}){tail}")
    return "\n".join(out) + "\n"


def agents_rows(now: float, states: dict[str, str]) -> list[dict]:
    rows = []
    for name in (BZ_COORD, "유튜브 소통", "딴 일", "여러 세션 운영 방식과 질문 패널 조율", TERM):
        rows.append({"pid": PIDS[name], "cwd": CWD, "kind": "interactive", "startedAt": int((now - 7200) * 1000),
                     "sessionId": sid_of(name), "name": name, "status": states.get(name, "busy")})
    for name in (BZ_SIM, BZ_DATA, "yt-stt", "yt-notes", "panel-api", "panel-ui", "bz10-helper"):
        st = states.get(name, "idle" if name == "panel-api" else "working")
        row = {"pid": PIDS[name], "id": sid_of(name)[:8], "cwd": CWD, "kind": "background",
               "startedAt": int((now - 3000) * 1000), "sessionId": sid_of(name), "name": name,
               "status": "busy" if st == "working" else "idle", "state": st}
        if st == "blocked":   # 실제 승인 대기 모양 (2026-12-12 실측) — status=idle 인 blocked 는 첫 입력 대기라 idle 로 본다
            row.update(status="waiting", waitingFor="permission prompt")
        if name in DETAIL:
            row["detail"] = DETAIL[name]
        rows.append(row)
    for name, (st, detail) in SOLO_BG.items():
        row = {"pid": PIDS[name], "id": sid_of(name)[:8], "cwd": CWD + "/ad_report", "kind": "background",
               # doc-check 은 1시간 반을 쉰 세션 — 쉰 시간보다 먼저 떠 있어야 한다 (평가자: '1시간 넘게 쉼' 옆 '30분'이 모순으로 읽힘)
               "startedAt": int((now - (7200 if name == "doc-check" else 1800)) * 1000), "sessionId": sid_of(name), "name": name, "detail": detail,
               "status": "idle" if st == "done" else "busy", "state": st}
        if st == "blocked":   # 12-15 시범 모양: status waiting + waitingFor permission prompt (state 는 working 그대로)
            row.update(status="waiting", waitingFor="permission prompt", state="working")
        if st == "asking":    # 12-15 실측: 선택지 질문(AskUserQuestion) 대기 = status waiting + waitingFor "input needed", detail = 질문
            row.update(status="waiting", waitingFor="input needed", state="working")
        rows.append(row)
    return rows


def _md(at: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(at))


def agenda_md(name: str, now: float) -> str:
    """12-13 실사용에서 나온 모양을 가짜 내용으로 — 한 작업에 열린 안건 여럿·막힘/안 막힘·사람이 돌릴 명령·소통용이 정함·답함·모양 안 맞는 줄."""
    if name == "bazaar":
        return "\n".join([
            "", "## 안건  (사람이 정할 것 — 한 줄에 하나. 올리는 건 낸 세션, 답은 소통용·화면이 줄 끝에)",
            f"- [열림] sim-1 · 결정 · 막힘 — 판 어긋남을 무엇과 비교할까 | (a) 지금처럼 전체 판 (b) 같은 덱끼리만 (c) 최근 200판 | 추천 (b) | sim {_md(now - 2400)}",
            "  왜: 덱마다 판 수가 달라 전체 판 기준이면 판이 많은 덱이 어긋남 수를 끈다 (가짜). 고르면: (a) 지금 결과 그대로 /"
            " (b) 교정 시험 12개를 다시 돌림, 약 20분 / (c) 옛 규칙 판이 빠져 어긋남이 적게 보임",
            f"- [열림] datasync-1 · 실행 · 막힘 — 기록 변환을 사람이 `python convert.py --all` 로 돌려 줄지 (자동 판정이 막음) | (a) 내가 돌림 (b) 권한 규칙 추가 (c) 안 함 | 추천 (a) | datasync {_md(now - 1300)}",
            "  왜: 변환은 원본 기록 폴더를 덮어써서 작업 세션의 자동 판정이 막았다 (가짜). 고르면: (a) 약 3분, 새 형식으로 바뀐 기록 4,100판 /"
            " (b) 앞으로 이 명령은 묻지 않음 / (c) 새 형식 판은 교정에서 빠짐",
            f"- [열림] main-1 · 정리 · 안 막힘 — 끝난 page 세션의 사본 폴더(1.2G)를 지울까 | (a) 지움 (b) 둠 | 추천 (a) | main {_md(now - 1450)}",
            "  왜: 덱 페이지 초안은 page/ 에 들어갔고 사본은 재현용이었다 (가짜). 고르면: (a) 1.2G 비움, 초안 재현은 못 함 / (b) 그대로",
            f"- [열림] main-2 · 제안 · 안 막힘 — 덱별 승률 표를 주간 단위로도 만들까 | (a) 만듦 (b) 안 만듦 | main {_md(now - 900)}",
            f"- [소통용이 정함] sim-2 · 결정 · 안 막힘 — 교정 순서: 장전 규칙 먼저 / 인챈트 먼저 | (a) 장전 (b) 인챈트 | 추천 (a) | sim {_md(now - 2000)} → (a) 장전 먼저 — 시험이 이미 있음 소통용 {_md(now - 1990)}",
            f"- [답함] page-1 · 승인 · 막힘 — 덱 페이지 미리보기를 공개 폴더에 올릴까 | (a) 올림 (b) 안 올림 | 추천 (b) | page {_md(now - 2600)} → (b) 안 올림 사용자 {_md(now - 2500)}",
            "- 기록 형식 질문: CSV 로 갈지 JSON 으로 갈지 정해 주세요 (형식 안 맞는 줄 — 가짜)",
        ]) + "\n"
    if name == "youtube":
        return "\n".join([
            "", "## 안건",
            f"- [열림] notes-1 · 결정 · 안 막힘 — 정리 노트 길이를 편당 한 쪽으로 줄일까 | (a) 한 쪽 (b) 지금처럼 두세 쪽 | 추천 (a) | notes {_md(now - 700)}",
            "  왜: 6편 노트가 평균 2.6쪽이라 다시 보기 어렵다 (가짜). 고르면: (a) 6편 다시 씀, 약 10분 / (b) 그대로",
        ]) + "\n"
    return ""


def write_agents(root: Path, rows: list[dict]) -> None:
    p = root / "agents.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False))
    os.replace(tmp, p)


def build(root: Path, now: float | None = None) -> Path:
    """묶음을 root 에 새로 만든다 (있던 것은 지운다). root 를 돌려준다."""
    import shutil
    now = now or time.time()
    root = Path(root)
    if root.exists():
        shutil.rmtree(root)
    (root / "tasks").mkdir(parents=True)
    w = Writer(root)
    t0 = now - 3000
    # ── task 파일 ──
    (root / "tasks" / "bazaar.md").write_text(_task_md(
        "bazaar", "바자르 계산기 교정과 덱 페이지 다시 만들기", "교정 판 어긋남 50건 이하 / 덱 페이지 재탐색 결과 표 / 시험 통과",
        BZ_COORD,
        [(BZ_SIM, "계산기 교정(sim/engine.py·rules.py)·판 어긋남 줄이기·교정 시험 (가짜)", "sim/**"),
         (BZ_DATA, "판 기록 모으기(data/**)·형식 변환(convert.py)·빠진 칸 확인 (가짜)", "data/**"),
         (BZ_PAGE, "덱 페이지 다시 만들기(page/index.html)·재탐색 결과 표 (가짜)", "page/**")],
        ["(가짜) 교정은 파이썬판 기준", "(가짜) 페이지는 교정 뒤에"],
        ["bazaar-sim: 3차 교정 중", "bazaar-datasync: 기록 형식 질문으로 막힘"],
        [(t0, "spawn", BZ_SIM, "sim"), (t0 + 20, "spawn", BZ_DATA, "data"), (t0 + 40, "spawn", BZ_PAGE, "page"),
         (now - 1500, "cleanup", BZ_PAGE, "")], head=["묶음: 바자르", "자율: 1"],
        policy=["목적 (사람 가짜): 계산기 결과가 실제 판과 맞게 교정하고 덱 페이지를 다시 만든다",
                "  / 상황: 판 어긋남이 많음 / 이유: 페이지 순위가 계산기에 기댐 / 적용 안 되는 경우: 실제 판 기록이 모자랄 때",
                "끝 상태 (사람 가짜): 교정 판 어긋남 50건 이하, 덱 페이지 재탐색 결과 표",
                "맡기는 범위 (초안 — 아직 사람 확인 전):",
                "  - 하고 알림: 교정 실행·시험·보고서",
                "  - 물어보고 함: 페이지 게시, 규칙 값 바꾸기",
                "부를 조건: 게시·삭제 / 규칙 값이 실제 게임과 다를 수 있을 때",
                "멈출 조건 (가정 — 사람 확인 전): 동시 작업 세션 3개, 계산 한 번 10분 넘으면 멈춤",
                "- (사람 가짜 12-19) 계산기는 파이썬판 기준: \"JS는 최하 우선\"",
                "  / 상황: 판이 둘로 갈림 / 이유: 파이썬판이 교정됨"],
        checklist=["착수 전:",
                   "- [x] 캐시·기록으로 답할 수 있는지 먼저 봤나 — (가짜) \"냅다 다 돌리지 말고\"",
                   "- [ ] 계산 조건이 양쪽 대칭인가 — (가짜) 비대칭으로 결론이 뒤집힌 적 있음",
                   "- [ ] 등급은 한 글자(B/S/G/D)로 넘겼나 — (가짜) 이름은 최저 등급으로 계산됨",
                   "넘기기 전:",
                   "- [ ] 순위를 오차 안 묶음으로 냈나 — (가짜) 1위 하나로 말하지 않음",
                   "- [ ] 숫자마다 측정/인용/가설 표시",
                   "프로젝트 바꿀 때: 다른 영웅으로 넓힐 때 허용 영웅인지"]), encoding="utf-8")
    (root / "tasks" / "youtube.md").write_text(_task_md(
        "youtube", "유튜브 채널 영상 정리", "채널 영상 12편 받아 적기 + 정리 노트", "유튜브 소통",
        [("yt-stt", "받아 적기 (가짜)", "stt/**"), ("yt-notes", "정리 노트 (가짜)", "notes/**")],
        ["(가짜) 받아 적기 모델은 작은 것"], ["yt-notes: 끝남"],
        [(t0 + 600, "spawn", "yt-stt", "stt"), (t0 + 620, "spawn", "yt-notes", "notes")],
        head=["상위: 유튜브 채널 운영", "자율: 2 (추천이 있고 되돌릴 수 있으면 진행 + 알림)"]), encoding="utf-8")
    (root / "tasks" / "old-trial.md").write_text(_task_md(
        "old-trial", "지난 실험 (모두 정리됨)", "실험 2개 비교", "실험 소통", [("ex-a", "실험 A", "-"), ("ex-b", "실험 B", "-")],
        [], ["둘 다 끝"],
        [(now - 86400, "spawn", "ex-a", "a"), (now - 86390, "spawn", "ex-b", "b"),
         (now - 80000, "cleanup", "ex-a", ""), (now - 80000, "cleanup", "ex-b", "")]), encoding="utf-8")
    for nm in ("bazaar", "youtube"):
        with open(root / "tasks" / f"{nm}.md", "a", encoding="utf-8") as f:
            f.write(agenda_md(nm, now))
    os.utime(root / "tasks" / "old-trial.md", (now - 80000, now - 80000))
    os.utime(root / "tasks" / "youtube.md", (now - 2300, now - 2300))
    os.utime(root / "tasks" / "bazaar.md", (now - 1500, now - 1500))
    write_agents(root, agents_rows(now, {BZ_DATA: "blocked", "yt-notes": "done", "유튜브 소통": "idle"}))
    # ── 기록 ──
    c = BZ_COORD
    rows = [w.title(c, t0, "(가짜) 바자르 교정 소통"), *w.noise(c, t0 - 30),
            w.tool(c, t0 - 20, "Read", {"file_path": f"{CWD}/tasks/bazaar.md"}),
            w.tool(c, t0 - 10, "Bash", {"command": "claude --bg ...", "description": "작업 세션 3개 띄우기"}),
            w.text(c, t0 + 60, "세 세션을 띄웠습니다. bazaar-sim 이 교정, bazaar-datasync 가 기록, bazaar-page 가 페이지를 맡습니다."),
            *w.send(c, t0 + 70, BZ_SIM, "[요청] 2차 교정부터 시작해 — task 파일 tasks/bazaar.md")]
    w.append(w.path(c), rows)
    s = BZ_SIM
    rows = [w.title(s, t0, "(가짜) 계산기 교정"), *w.noise(s, t0 + 1),
            w.received(s, t0 + 71, c, "[요청] 2차 교정부터 시작해 — task 파일 tasks/bazaar.md"),
            w.tool(s, t0 + 90, "Read", {"file_path": f"{BZ_ROOT}/sim/engine.py"}),
            w.tool(s, t0 + 200, "Bash", {"command": "pytest -q", "description": "교정 시험 돌리기"}),
            w.text(s, t0 + 400, "2차 교정: 판 어긋남 129건 → 88건."),
            w.tool(s, t0 + 420, "Agent", {"description": "어긋난 판 분류", "prompt": "(가짜)"}, tid="toolu_fake_bzsim_1"),
            {"type": "future-type", "sessionId": sid_of(s)},       # 모르는 type → unknown_lines 1
            '{"type": "assistant", "broken',                         # 깨진 줄 → unknown_lines 2
            w.tool(s, now - 300, "Edit", {"file_path": f"{BZ_ROOT}/sim/rules.py"}),
            w.cost(s, 1.234)]
    path = w.path(s)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n")
    w.subagent(s, t0 + 425, "afake0000000000001", "어긋난 판 분류", "haiku", True, "toolu_fake_bzsim_1",
               [("Grep", {"pattern": "mismatch"}), ("Read", {"file_path": f"{BZ_ROOT}/sim/log.txt"})])
    w.append(w.path(s), [w.notification(s, t0 + 500, "afake0000000000001", "어긋난 판 분류 끝")])
    w.subagent(s, now - 200, "afake0000000000002", "4차 교정 후보 비교", "claude-opus-5-5", False, "toolu_fake_bzsim_2",
               [("Bash", {"command": "python compare.py", "description": "후보 비교"})])
    w.append(w.path(s), [w.tool(s, now - 205, "Agent", {"description": "4차 교정 후보 비교"}, tid="toolu_fake_bzsim_2")])
    d = BZ_DATA
    w.append(w.path(d), [w.title(d, t0, "(가짜) 판 기록 모으기"),
                         w.tool(d, t0 + 100, "Bash", {"command": "ls data", "description": "기록 폴더 보기"}),
                         w.text(d, t0 + 900, "기록 형식이 두 가지라 어느 쪽을 기준으로 할지 정해야 합니다."),
                         *w.send(d, t0 + 910, c, "[막힘] 기록 형식 두 가지 중 기준을 정해 주세요 — tasks/bazaar.md")])
    w.append(w.path(c), [w.received(c, t0 + 911, d, "[막힘] 기록 형식 두 가지 중 기준을 정해 주세요 — tasks/bazaar.md"),
                         w.idle(c, t0 + 915, d, "기록 형식 결정을 기다립니다.")])
    p = BZ_PAGE
    w.append(w.path(p), [w.tool(p, t0 + 120, "Read", {"file_path": f"{BZ_ROOT}/page/index.html"}),
                         w.text(p, t0 + 1300, "페이지 초안 끝."),
                         *w.send(p, t0 + 1310, c, "[완료] 덱 페이지 초안 — tasks/bazaar.md")])
    w.append(w.path(c), [w.received(c, t0 + 1311, p, "[완료] 덱 페이지 초안 — tasks/bazaar.md"),
                         w.exited(c, now - 1490, p),
                         w.tool(c, now - 1495, "Bash", {"command": "claude stop ...", "description": "bazaar-page 정리"})])
    # 소통용의 task 밖 일 (task 창 이전) — 바자르 task 에 섞이면 안 됨
    w.append(w.path(c), [w.notification(c, t0 - 7000, "bfake_old", "예전 백그라운드 명령 끝")])
    # 유튜브
    y = "유튜브 소통"
    w.append(w.path(y), [w.title(y, t0 + 590, "(가짜) 유튜브 정리 소통"),
                         *w.send(y, t0 + 630, "yt-stt", "[요청] 1~6편 받아 적기 — tasks/youtube.md"),
                         w.received(y, now - 900, "yt-notes", "[완료] 정리 노트 6편 — tasks/youtube.md"),
                         w.idle(y, now - 890, "yt-notes", "정리 노트 6편을 끝냈습니다.")])
    t = "yt-stt"
    w.append(w.path(t), [w.title(t, t0 + 600, "(가짜) 받아 적기"),
                         w.received(t, t0 + 631, y, "[요청] 1~6편 받아 적기 — tasks/youtube.md"),
                         w.tool(t, now - 120, "Bash", {"command": "python -m stt ...", "description": "3편 받아 적기"})])
    n = "yt-notes"
    w.append(w.path(n), [w.tool(n, t0 + 700, "Write", {"file_path": f"{CWD}/youtube_notes/notes/ep1.md"}),
                         *w.send(n, now - 901, y, "[완료] 정리 노트 6편 — tasks/youtube.md")])
    # task 밖 세션 — 화면에 나오면 안 됨
    o = "딴 일"
    w.append(w.path(o), [w.tool(o, now - 60, "Bash", {"command": "echo secret", "description": "task 밖 일"}),
                         # skill-craft 호출의 args 에 "multi-session" 낱말만 있음 — 터미널 묶음이 되면 안 됨 (12-12 e6ccdc8c 함정)
                         w.skill(o, now - 50, "skill-craft", "multi-session 스킬 NOTES 정리")])
    # 소통용(task 파일의 `소통용:`)이 부른 multi-session — task 쪽에 이미 있으니 터미널 묶음이 되면 안 됨 (두 번 나옴)
    w.append(w.path(c), [w.skill(c, t0 - 25, "multi-session", "바자르 계산기 교정과 덱 페이지를 세 세션으로")])
    # bg 세션이 부른 multi-session — 터미널에서 연 세션이 아님
    w.append(w.path("yt-stt"), [w.skill("yt-stt", t0 + 640, "multi-session", "받아 적기를 둘로 나눌까", bg=True)])
    _build_usage(w, now)
    _build_panel(root, w, now)
    _build_terminal(root, w, now)
    return root


# 세션 → (비용 USD, 마지막 응답 몇 초 전, 맥락 토큰, 모델) — 프로젝트 판·쉰 큰 세션 표시용. 가짜 값.
USAGE = {BZ_COORD: (6.8, 400, 152_000, "claude-opus-5-5"), BZ_SIM: (1.234, 300, 88_000, "claude-sonnet-5-5"),
         BZ_DATA: (0.9, 420, 61_000, "claude-sonnet-5-5"), BZ_PAGE: (0.7, 1500, 47_000, "claude-sonnet-5-5"),
         "유튜브 소통": (2.1, 890, 74_000, "claude-opus-5-5"), "yt-stt": (0.6, 120, 39_000, "claude-haiku-5-5"),
         "yt-notes": (0.4, 900, 42_000, "claude-sonnet-5-5"),
         "딴 일": (14.2, 40, 186_000, "claude-opus-5-5"),
         "doc-check": (3.1, 5400, 132_000, "claude-opus-5-5"),      # 할 일 끝내고 1시간 반 쉼 + 맥락 13.2만 — 다음 지시 때 캐시를 통째로 다시 씀
         "name-pick": (0.3, 180, 41_000, "claude-sonnet-5-5")}
# 선택지 질문 대기(name-pick) — AskUserQuestion 호출, 아직 답(tool_result) 없음
NAME_Q = {"question": "보고서 파일 이름 규칙을 고르세요 (가짜)", "header": "파일 이름",
          "options": [{"label": "날짜_주제.md", "description": "2026-12-18_주간보고.md — 날짜로 정렬됨"},
                      {"label": "주제_날짜.md", "description": "주간보고_2026-12-18.md — 주제로 모임"},
                      {"label": "지금처럼 둠", "description": "이름 규칙 없이"}], "multiSelect": False}


# 승인 대기 세션의 마지막 도구 호출 (결과 없음) — 실제로는 권한 창이 이 호출을 묻는다. 카드가 무엇을 허용하는지 보이게 (12-19 최종 평가 ⑦)
PENDING = {BZ_DATA: ("Edit", {"file_path": f"{BZ_ROOT}/data/convert.py", "old_string": "def convert(row):\n    return row",
                              "new_string": "def convert(row):\n    if 'v2' in row:\n        return from_v2(row)\n    return row"}),
           "report-fix": ("Bash", {"command": "python build_report.py --all --out reports/", "description": "주간 보고서 다시 만들기 (가짜)"})}


def _build_usage(w: "Writer", now: float) -> None:
    for name in PENDING.keys() - USAGE.keys():         # 비용 줄이 없는 승인 대기 세션도 기다리는 호출은 기록에 있다
        w.append(w.path(name), [w.tool(name, now - 180, *PENDING[name])])
    for name, (usd, ago, ctx, model) in USAGE.items():
        rows = [w.said(name, now - ago, "(가짜) 진행 상황을 정리했습니다.", ctx, model), w.cost(name, usd)]
        if name == "name-pick":
            rows = [w.tool(name, now - 200, "Read", {"file_path": f"{CWD}/ad_report/README.md"}), *rows,
                    w.tool(name, now - 150, "AskUserQuestion", {"questions": [NAME_Q]}, tid="toolu_fake_namepick_q")]
        if name in PENDING:     # 그 세션의 마지막 말 바로 뒤 — 묶음의 '최근 활동' 순서를 바꾸지 않게 (tests/test_monitor 나무 순서)
            rows.append(w.tool(name, now - ago + 20, *PENDING[name]))
        if name == "딴 일":
            rows.insert(0, w.tool(name, now - 45, "Edit", {"file_path": f"{CWD}/stock_agent/ledger.py"}))
        if name == "doc-check":
            rows.insert(0, w.tool(name, now - 5500, "Edit", {"file_path": f"{CWD}/doc_reader/README.md"}))
            # 글 속 질문 — 블록 없이 마지막 문단이 사람에게 묻는 문장 (structure.md §3.3 구조 신호)
            rows.append(w.text(name, now - ago + 5, "(가짜) 문서 링크를 점검해 깨진 링크 3개를 고쳤어요. 고친 곳은 README 2곳, 설치 안내 1곳이에요.\n\n"
                                                 "남은 외부 링크 2개는 사이트가 자동 접속을 막아 확인하지 못했어요. 이 둘은 점검 목록에서 빼 둘까요?"))
        if name == "유튜브 소통":
            # 글 끝 블록 — 정할 것 하나·알림 하나·진행함 하나 (자율 2 묶음)
            # 보고 꼴 — 소제목·표·목록 (카드 '배경'이 이 안에서 질문과 닿는 줄을 고른다, 12-19). 혼잣말 한 줄은 앞 글로
            rows.append(w.text(name, now - ago + 2, "(가짜) 채널 저장소를 먼저 읽겠습니다. 비밀 폴더는 열지 않습니다."))
            rows.append(w.text(name, now - ago + 5, "# (가짜) 채널 정리 노트 현황\n\n한 줄 요약: 1~6편 노트는 끝났고, 많이 본 편과 적게 본 편의 조회 차이가 열 배쯤 납니다.\n\n"
                                                 "## 1. 조회\n| 편 | 조회 | 노트 |\n|---|---|---|\n| 3편 | 4,120회 | 있음 |\n| 9편 | 3,880회 | 없음 |\n| 7편 | 410회 | 없음 |\n\n"
                                                 "## 2. 노트를 찾는 사람\n- 노트 링크 클릭의 70%가 조회수 상위 3편에서 나왔습니다 [측정].\n- 올린 순으로 정리하면 9편 노트는 사흘 뒤에 나옵니다.\n\n"
                                                 "## 3. 남은 편\n- 7~12편 6편이 남았고 편마다 약 40분 걸립니다.\n\n"
                                                 "정리 노트 6편을 확인했어요. 편마다 핵심 장면과 용어 풀이가 들어 있고, 3편은 예시가 부족해 보충했어요.\n\n"
                                                 "[정할 것] 7~12편 정리 순서 | (a) 올린 순 (b) 조회수 높은 순(9편부터) | 추천 (b) | 왜: 많이 본 편부터 노트를 찾는 사람이 많음 고르면: (a) 7편부터 차례로 — 9편 노트는 사흘 뒤 / (b) 9·8·12편 먼저 — 오늘 안에 상위 3편 끝\n"
            "[정할 것] 노트 길이 | (a) 편당 한 쪽 (b) 지금처럼 두세 쪽 | 추천 (a) | 왜: 끝까지 읽은 비율이 한 쪽 노트에서 높음 고르면: (a) 남은 6편을 한 쪽으로, 앞 6편도 줄임 / (b) 그대로 두세 쪽\n"
                                                 "[알림] 1~6편 받아 적기 끝 — 고유명사 오류 표시 3곳\n"
                                                 "[진행함] 받아 적기 모델을 작은 것으로 유지 (추천대로) | 되돌리면: 큰 모델로 7편부터 다시"))
        if name == BZ_COORD:
            rows.append(w.text(name, now - ago + 5, "(가짜) 3차 교정 결과를 받았어요.\n\n[알림] 3차 교정 끝 — 판 어긋남 81→67건 (목표 50건 이하)"))
        w.append(w.path(name), rows)


def _build_terminal(root: Path, w: Writer, now: float) -> None:
    """터미널에서 연 대화형 세션 둘 — 스킬을 부른 뒤 띄운 서브에이전트만 묶음에 (부르기 전 서브에이전트는 빠져야 함)."""
    s, call = TERM, now - 2400
    rows = [w.human(s, now - 6100, "(가짜) tasks/bazaar.md 이어서 — 드래곤 템포덱 승률을 봐 줘"),
            w.title(s, now - 6000, "(가짜) 바자르 드래곤 템포덱 승률"),
            w.tool(s, now - 5000, "Agent", {"description": "예전 일: 계산기 시험", "prompt": "(가짜)"}, tid="toolu_fake_term_old"),
            w.skill(s, call, "multi-session", TERM_ARGS),
            w.text(s, call + 20, "담당자 다섯을 서브에이전트로 띄웁니다 — task 파일 없이 이 대화 안에서."),
            w.tool(s, call + 30, "Bash", {"command": "claude --bg -n bz10-helper --permission-mode auto \"페이지 링크 점검\"",
                                          "description": "도우미 bg 세션 띄우기"})]
    for k, (desc, model, effort, fin, report) in enumerate(TERM_SUBS):
        rows.append(w.tool(s, call + 60 + k * 30, "Agent", {"description": desc, "prompt": "(가짜) " + desc}, tid=f"toolu_fake_term_{k}"))
    rows.append(w.tool(s, now - 100, "Read", {"file_path": f"{BZ_ROOT}/page/decks.html"}))
    w.append(w.path(s), rows)
    w.subagent(s, now - 5000, "afaketerm0000000old", "예전 일: 계산기 시험", "haiku", True, "toolu_fake_term_old",
               [("Bash", {"command": "pytest -q", "description": "계산기 시험"})], report="예전 일 끝.")
    for k, (desc, model, effort, fin, report) in enumerate(TERM_SUBS):
        at = call + 62 + k * 30
        if k == 4:          # 끝 표시 없이 오래 조용 — 마지막 기록이 35분 전
            steps, gap = [("Read", {"file_path": f"{CWD}/README.md"})], 30
        elif fin:
            steps, gap = [("Read", {"file_path": f"{BZ_ROOT}/README.md"}), ("Bash", {"command": "python count.py", "description": "표 세기"})], 200
        else:
            steps, gap = [("Read", {"file_path": f"{BZ_ROOT}/data/route.json"}), ("Grep", {"pattern": "pve"})], now - 65 - at
        w.subagent(s, at, f"afaketerm{k:010d}", desc, model, fin, f"toolu_fake_term_{k}", steps, effort=effort, report=report, gap=gap)
    h = "bz10-helper"
    w.append(w.path(h), [w.title(h, call + 31, "(가짜) 페이지 링크 점검"), w.tool(h, now - 40, "Bash", {"command": "python check_links.py", "description": "링크 점검"})])
    # 꺼진 대화형 세션 — 어제 스킬을 부르고 셋을 띄워 다 끝남 → 끝남 묶음
    o, call = TERM_OLD, now - 30000
    rows = [w.title(o, call - 600, "(가짜) 롱폼 다음 주제"), w.skill(o, call, "multi-session", ""),
            *[w.tool(o, call + 20 + k, "Agent", {"description": d}, tid=f"toolu_fake_old_{k}") for k, d in enumerate(("A: 수요", "B: 관심도", "C: 채널 맞음"))]]
    first = w._base("user", o, call - 700)
    first["message"] = {"role": "user", "content": "롱폼 다음 주제를 담당자 몇 명 지정해서 검토해 줘 — 최종 목적은 조회수"}
    w.append(w.path(o), [first, *rows])
    for k, d in enumerate(("A: 수요", "B: 관심도", "C: 채널 맞음")):
        w.subagent(o, call + 22 + k, f"afakeold{k:011d}", d, "sonnet", True, f"toolu_fake_old_{k}",
                   [("WebSearch", {"query": "longform demand"})], effort="medium", report=f"ISSUES (가짜) {d} 검토 끝 — 근거 3개.", gap=600)


def _build_panel(root: Path, w: Writer, now: float) -> None:
    """소통용 하나가 task 여러 개(panel, panel2~9)를 맡은 모양 — 진짜 기록에서 개요가 지저분했던 조건 (askp5).
    소통용 기록에는 task 마다의 일 + 어느 task 와도 상관없는 일(백그라운드 명령과 그 끝 알림·서브에이전트)이 섞여 있고,
    끝난 세션 하나는 영어로 끝 말을 남겼다."""
    c = PANEL_COORD
    crow: list[dict] = [w.title(c, now - 20000, "(가짜) 백그라운드 세션 정리와 허용 목록 수정")]
    for k, (title, members) in enumerate(PANEL_DONE, start=2):
        name, ts = f"panel{k}", now - (11 - k) * 1500
        sessions = []
        for j, (who, does) in enumerate(members):
            at = ts + j * 15
            sessions.append((at, "spawn", who, does.split(" ")[0]))
            body = f"[요청] {does} 시작 — tasks/{name}.md"
            crow += w.send(c, at + 10, who, body)
            last = PANEL_LAST.get(who, f"{does} 끝냈습니다. 시험 통과.")
            w.append(w.path(who), [w.title(who, at, f"(가짜) {does}"), w.received(who, at + 11, c, body),
                                   w.tool(who, at + 60, "Read", {"file_path": f"{CWD}/ask_panel/README.md"}),
                                   w.tool(who, at + 300, "Edit", {"file_path": f"{CWD}/ask_panel/{name}_{j}.py"}),
                                   w.tool(who, at + 700, "Bash", {"command": "pytest -q", "description": "시험 돌리기"}),
                                   w.text(who, at + 880, last),
                                   *w.send(who, at + 900, c, f"[완료] {does} — tasks/{name}.md")])
            crow.append(w.received(c, at + 901, who, f"[완료] {does} — tasks/{name}.md"))
            sessions.append((ts + 1000, "cleanup", who, ""))
        crow += [w.tool(c, ts - 60, "Read", {"file_path": f"{CWD}/tasks/{name}.md"}),
                 w.tool(c, ts - 30, "Bash", {"command": "claude --bg ...", "description": f"{name} 작업 세션 띄우기"}),
                 w.tool(c, ts + 1000, "Bash", {"command": "claude stop ...", "description": f"{name} 세션 정리"})]
        (root / "tasks" / f"{name}.md").write_text(_task_md(
            name, title, f"{title} (가짜)", c, [(who, does, "ask_panel/**") for who, does in members], [],
            ["끝"], sorted(sessions, key=lambda s: s[0]), head=["상위: panel"]), encoding="utf-8")   # 예전 꼴 상위: — panel 의 묶음을 따라감
        os.utime(root / "tasks" / f"{name}.md", (ts + 1000, ts + 1000))
    # 진행 중인 panel
    ts = now - 1500
    for who, does in (("panel-api", "모니터 서버 고치기"), ("panel-ui", "개요 화면 다시 짜기")):
        body = f"[요청] {does} — tasks/panel.md"
        crow += w.send(c, ts + 10, who, body)
        w.append(w.path(who), [w.title(who, ts, f"(가짜) {does}"), w.received(who, ts + 11, c, body),
                               w.tool(who, ts + 60, "Read", {"file_path": f"{CWD}/ask_panel/monitor.py"})])
    w.append(w.path("panel-api"), [w.text("panel-api", now - 700, "서버 쪽 고침 끝, 화면 쪽 확인을 기다립니다."),
                                   *w.send("panel-api", now - 690, "panel-ui", "[인계] 사건 API 바뀜 — tasks/panel.md")])
    w.append(w.path("panel-ui"), [w.received("panel-ui", now - 689, "panel-api", "[인계] 사건 API 바뀜 — tasks/panel.md"),
                                  w.tool("panel-ui", now - 90, "Edit", {"file_path": f"{CWD}/ask_panel/static/index.html"})])
    (root / "tasks" / "panel.md").write_text(_task_md(
        "panel", "ask_panel 개요가 지저분한 것: 결함 셋 먼저, 그다음 좌측 task 목록으로 개편", "개요 결함 셋 + 좌측 목록 (가짜)", c,
        [("api", "모니터 서버 고치기", "ask_panel/*.py"), ("ui", "개요 화면 다시 짜기", "ask_panel/static/**")],   # 짧은 이름 표기 (bazaar 는 전체 이름)
        [], ["진행 중"], [(ts, "spawn", "panel-api", "api"), (ts + 15, "spawn", "panel-ui", "ui")], head=["묶음: 신호소"]), encoding="utf-8")
    os.utime(root / "tasks" / "panel.md", (ts, ts))
    # 어느 task 와도 상관없는 소통용 일 — 모든 panel task 에 똑같이 찍히면 안 된다 (결함 1·2)
    crow += [w.tool(c, ts + 20, "Agent", {"description": "panel 개요 화면 평가", "prompt": "tasks/panel.md 화면 평가"},
                    tid="toolu_fake_pc_panel"),
             w.tool(c, now - 650, "Agent", {"description": "허용 목록 점검", "prompt": "(가짜) 서버 허용 목록"},
                    tid="toolu_fake_pc_guard"),
             w.tool(c, now - 600, "Bash", {"command": "for p in ...; do pytest; done", "description": "바꾼 14개 프로젝트 테스트"}),
             w.text(c, now - 560, "(가짜) 백그라운드 세션 정리와 허용 목록 수정을 확인했습니다."),
             w.notification(c, now - 400, "bpanel_bg_1", 'Background command "바꾼 14개 프로젝트 테스트" completed (exit code 0)')]
    w.subagent(c, ts + 22, "afakepc000000000001", "panel 개요 화면 평가", "sonnet", True, "toolu_fake_pc_panel",
               [("Read", {"file_path": f"{CWD}/tasks/panel.md"})])
    w.subagent(c, now - 648, "afakepc000000000002", "허용 목록 점검", "haiku", True, "toolu_fake_pc_guard",
               [("Grep", {"pattern": "LocalOnly"})])
    title = crow[0]
    rest = sorted(crow[1:], key=lambda r: r.get("timestamp", ""))
    w.append(w.path(c), [title, *rest])


PANEL_COORD = "여러 세션 운영 방식과 질문 패널 조율"     # 소통용 하나가 task 9개 (진짜 예: 12개)
# 제목은 진짜 task 첫 줄 길이·모양으로 (진짜 예: "ask_panel \"새 작업\" 버튼: task 없이 소통용 bg 세션을 띄우고, 그 세션이 만든 task 로 옮겨 붙기")
# — 짧은 가짜 제목만 쓰면 목록에서 제목이 길어 못 읽히는 것을 못 잡는다. 하나는 `:` 없이 (이름표가 없을 때 앞 n자로 자르는 길)
PANEL_DONE = [("질문 패널 첫 화면: 질문을 연달아 던지고 답을 한 화면에서 바로 받는다", [("panel2-ui", "질문 탭 화면")]),
              ("질문 탭 다시 만들기 + 작은 결함 (남은 문제 고치기)", [("panel3-api", "질문 API"), ("panel3-ui", "질문 탭 화면 고치기")]),
              ("ask_panel 터미널 칸: 진짜 Claude Code 를 브라우저에서", [("panel4-term", "터미널 칸")]),
              ("허용 목록 이식: 127.0.0.1 서버 전부에 Host·Origin 검사", [("panel5-guard", "허용 목록 이식")]),
              ("요약기 비용 상한과 끄기, 로컬 요약기 고르기", [("panel6-api", "요약기 상한")]),
              ("총보 화살 무게: 메시지 화살이 많을 때 굵기와 색으로 구분", [("panel7-ui", "총보 화살 다듬기")]),
              ("ask_panel \"새 작업\" 버튼: task 없이 소통용 bg 세션을 띄우고, 그 세션이 만든 task 로 옮겨 붙기",
               [("panel8-api", "새 세션 API"), ("panel8-ui", "새 세션 화면")]),
              ("사건 목록 높이: 총보 아래 사건 목록이 화면을 밀어내는 것", [("panel9-ui", "사건 목록 다듬기")])]
# 세션이 영어로 끝 말을 남긴 경우 (결함 3 — 요약이 없으면 화면에 그대로 나왔다)
PANEL_LAST = {"panel3-ui": "I fixed all three screen problems the coordinator found in review and re-ran the browser check."}


class Replayer:
    """가짜 기록에 interval 초마다 사건 하나씩 덧붙인다 (끝없이 돈다)."""

    def __init__(self, root: Path, interval: float = 3.0) -> None:
        self.root, self.interval = Path(root), interval
        self.w = Writer(self.root)
        self.k = 0
        self.states = {BZ_DATA: "blocked", "yt-notes": "done", "유튜브 소통": "idle"}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="askp-fake-replay")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.step()
            except OSError:
                pass

    def step(self) -> None:
        w, now, k = self.w, time.time(), self.k
        r = k // 9 + 1
        i = k % 9
        c, s, d, t, y = BZ_COORD, BZ_SIM, BZ_DATA, "yt-stt", "유튜브 소통"
        if i == 0:
            w.append(w.path(s), [w.tool(s, now, "Bash", {"command": "pytest -q", "description": f"교정 시험 돌리기 ({r}회)"})])
        elif i == 1:
            w.append(w.path(s), [w.text(s, now, f"{r + 3}차 교정: 판 어긋남 {max(20, 88 - r * 7)}건으로 줄었습니다.")])
        elif i == 2:
            body = f"[완료] {r + 3}차 교정 — 어긋남 {max(20, 88 - r * 7)}건 — tasks/bazaar.md"
            w.append(w.path(s), w.send(s, now, c, body))
            w.append(w.path(c), [w.received(c, now + 0.3, s, body)])
        elif i == 3:
            aid = f"afakerun{r:010d}"
            tid = f"toolu_fake_yt_{r}"
            w.append(w.path(t), [w.tool(t, now, "Agent", {"description": f"{r}편 자막 구간 나누기"}, tid=tid)])
            w.subagent(t, now, aid, f"{r}편 자막 구간 나누기", "haiku", False, tid, [])
        elif i == 4:
            aid = f"afakerun{r:010d}"
            w.append(w.sub_dir(t) / f"agent-{aid}.jsonl", [w.tool(t, now, "Read", {"file_path": f"{CWD}/youtube_notes/stt/ep{r}.srt"})])
        elif i == 5:
            aid = f"afakerun{r:010d}"
            w.meta(t, aid, f"{r}편 자막 구간 나누기", "haiku", True, f"toolu_fake_yt_{r}")
            w.append(w.path(t), [w.notification(t, now, aid, f"{r}편 자막 구간 나누기 끝")])
        elif i == 6:
            self.states[BZ_DATA] = "working"
            self.states[c] = "busy"
            write_agents(self.root, agents_rows(now, self.states))
            w.append(w.path(d), [w.received(d, now - 1, c, f"[요청] 기록 형식은 새 형식 기준으로 ({r}회) — tasks/bazaar.md"),
                                 w.tool(d, now, "Edit", {"file_path": f"{BZ_ROOT}/data/convert.py"})])
            w.append(w.path(c), w.send(c, now - 1.5, d, f"[요청] 기록 형식은 새 형식 기준으로 ({r}회) — tasks/bazaar.md"))
        elif i == 7:
            body = f"[막힘] 새 형식에 빠진 칸이 있음 ({r}회) — tasks/bazaar.md"
            w.append(w.path(d), [*w.send(d, now, c, body), w.tool(d, now + 0.2, *PENDING[BZ_DATA])])
            w.append(w.path(c), [w.received(c, now + 0.3, d, body)])
            self.states[BZ_DATA] = "blocked"
            write_agents(self.root, agents_rows(now, self.states))
        elif i == 8:
            w.append(w.path(y), [w.idle(y, now, t, f"{r}편 받아 적기를 마쳤습니다.")])
            w.append(w.path(t), [w.text(t, now, f"{r}편 받아 적기 끝 — 다음 편으로.")])
        # 단계마다 일하는 세션 하나에 도구 호출을 더 붙인다 (화면 시간축의 점이 자라는지 보게)
        who = (s, t)[k % 2]
        w.append(w.path(who), [w.tool(who, now + 0.5, "Read", {"file_path": f"{BZ_ROOT}/sim/part{k}.py" if who == s else f"{CWD}/youtube_notes/stt/part{k}.py"})])
        # 여러 task 를 맡은 소통용: task 와 상관없는 일(백그라운드 명령과 끝 알림)과 panel 일이 섞인다
        pc = PANEL_COORD
        if i == 4:
            w.append(w.path(pc), [w.tool(pc, now, "Bash", {"command": "pytest ...", "description": f"바꾼 프로젝트 테스트 ({r}회)"}),
                                  w.notification(pc, now + 0.2, f"bpanel_bg_r{r}",
                                                 f'Background command "바꾼 프로젝트 테스트 ({r}회)" completed (exit code 0)')])
        elif i == 5:
            w.append(w.path(pc), [w.tool(pc, now, "Read", {"file_path": f"{CWD}/tasks/panel.md"})])
        if k % 3 == 2:
            w.append(w.path("panel-ui"), [w.tool("panel-ui", now + 0.6, "Edit", {"file_path": f"{CWD}/ask_panel/static/index.html"})])
        # 터미널 묶음의 진행 중 서브에이전트 (보기만 — 음표가 자라는지). 첫 세 단계(k 0~2)는 피한다: 요약 상한 시험이
        # 그 세 단계에서 요약할 노드를 둘로 세고 있다 (셋이 되면 상한 0.5 에 막혀 '할 일 없음'이 안 옴)
        if i in (4, 8):
            w.append(w.sub_dir(TERM) / "agent-afaketerm0000000003.jsonl",
                     [w.tool(TERM, now + 0.7, "Read", {"file_path": f"{BZ_ROOT}/data/route_{k}.json"})])
        self.k += 1


_extra_lock = threading.Lock()


def register_extra(root: Path, row: dict) -> None:
    """터미널 칸의 '새 세션'(가짜 claude --bg)이 띄운 세션 — 재생기가 agents.json 을 덮어써도 남게 따로 둔다."""
    p = Path(root) / "extra_agents.json"
    with _extra_lock:
        rows = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        rows.append(row)
        tmp = p.with_suffix(".tmp2")
        tmp.write_text(json.dumps(rows, ensure_ascii=False))
        os.replace(tmp, p)


def fake_agents(root: Path):
    def _read() -> list[dict]:
        rows = json.loads((Path(root) / "agents.json").read_text(encoding="utf-8"))
        extra = Path(root) / "extra_agents.json"
        if extra.exists():
            rows += json.loads(extra.read_text(encoding="utf-8"))
        return rows
    return _read


def fake_jobs() -> dict[str, dict]:
    """bg 상태 파일(session_files.jobs) 가짜 — 정리된 bazaar-page 가 실패로 끝난 모양 (끝난 까닭 줄을 화면에서 보게).
    detail 은 12-13 진짜 상태 파일에서 본 모양을 본뜬 글 (진짜 값 아님)."""
    sid = sid_of(BZ_PAGE)
    out = {sid: {"id": sid[:8], "session_id": sid, "state": "failed", "updated_at": None, "intent": "",
                 "detail": "exit 1 ×3 — API Error: Unable to read managed policy settings (가짜: EIO, stat '/mnt/c/…/managed-settings.json')"}}
    iso = lambda ago: datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace("+00:00", "Z")   # noqa: E731
    # 승인 대기 두 세션 — 기다리기 시작한 시각 (상태 파일 updatedAt 모양)
    for name, ago, intent in ((BZ_DATA, 420, "기록 형식 변환 (가짜)"), ("report-fix", 190, "주간 보고서 고치기 (가짜)")):
        k = sid_of(name)
        out[k] = {"id": k[:8], "session_id": k, "state": "working", "updated_at": iso(ago), "intent": intent,
                  "detail": DETAIL.get(name) or SOLO_BG[name][1]}
    return out


if __name__ == "__main__":
    out = build(Path(sys.argv[1] if len(sys.argv) > 1 else "fake_monitor"))
    print(f"가짜 묶음: {out}")
