"""Claude Code 세션 기록(jsonl) 한 줄 → 쓸 것만 뽑는다. 순수 함수 (파일·시계 없음).

쓰는 줄: `assistant`(tool_use·text) · `user`(cross-session-message · idle notice · task-notification, 사람이 쓴 글이 아닌 것만) ·
`ai-title` · `cost-state`(누적 비용). task-notification 은 사건이 아니라 `bgnote` (그 세션 자신의 백그라운드 일 — 활동 줄로만). 아는데 안 쓰는 type 은 건너뛰고, 모르는 type·깨진 줄은 `unknown` 으로 센다 (형식이 바뀌면 숫자가 는다).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

EventKind = Literal["message", "idle", "notice", "spawn", "cleanup", "state", "subagent_start", "subagent_end"]

USED = {"assistant", "user", "ai-title", "cost-state"}
# 2026-12-12 CLI 2.1.345~346 기록에서 본 type 중 안 쓰는 것
IGNORED = {"attachment", "system", "api-request", "api-request-blob", "api-request-shape", "api-request-route",
           "data-flow-records", "mode", "permission-mode", "session-owner", "last-prompt", "atis-latch",
           "queue-operation", "file-history-snapshot", "file-history-delta", "tools-used", "derived-from",
           "summary", "progress", "custom-title", "agent-name", "tag"}

CROSS = re.compile(r'^<cross-session-message\b([^>]*)>\n?(.*?)(?:</cross-session-message>\s*)?$', re.S)
IDLE = re.compile(r'^\[Cross-session idle notice\] "([^"]+)"[^—]*?(is idle now|has exited)', re.S)
REPORT = re.compile(r"«(.*?)»", re.S)
TN_TAG = re.compile(r"<(task-id|status|summary)>(.*?)</\1>", re.S)
REPORT_CHARS = 600


@dataclass
class Item:
    # bgnote = task-notification (백그라운드 명령·서브에이전트 끝 알림) — 그 세션 자신의 일이라 task 사건이 아니다 (활동 줄로만)
    # report = 서브에이전트의 끝 보고 (SubagentHandback 도구의 message 앞부분)
    kind: Literal["tool", "text", "event", "bgnote", "title", "cost", "report", "unknown"]
    at: float | None = None
    name: str = ""                  # tool 이름
    brief: str = ""                 # tool 한 줄 / text
    tool_use_id: str = ""
    ev_kind: str = ""               # event 일 때
    frm: str = ""
    to: str = ""
    task_id: str = ""               # task-notification 의 task-id (서브에이전트 끝 판정)
    cost: float | None = None       # cost-state 의 totalCostUSD (있는 세션만)
    match: str = ""                 # 어느 task 얘기인지 찾을 글 (도구는 인자 앞부분까지) — 여러 task 를 맡은 소통용을 task 별로 나눌 때
    code: bool = False              # tool 한 줄이 설명문이 아니라 날것 인자(명령·패턴·주소) — 화면이 이때만 고정폭으로 쓴다

    def haystack(self) -> str:
        return " ".join(x for x in (self.match or self.brief, self.frm, self.to) if x)


def iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def first_line(s: str, n: int = 200) -> str:
    s = (s or "").strip()
    return s.split("\n", 1)[0][:n]


def _attr(attrs: str, key: str) -> str:
    m = re.search(rf'\b{key}="([^"]*)"', attrs)
    return m.group(1) if m else ""


FILE_VERB = {"Read": "읽기", "Edit": "편집", "Write": "작성", "NotebookEdit": "편집"}


def tool_brief(name: str, inp: dict) -> str:
    """도구 호출 한 줄 = 화면의 "방금" 줄이자 요약기 입력 (LLM 없이 Claude 가 직접 쓴 설명을 쓴다).
    Agent·Bash 는 description (Bash 는 없으면 명령 앞부분), 파일 도구는 "파일명 읽기/편집/작성", SendMessage 는 summary 또는 첫 줄.
    최근 기록 60개 실측(12-13 소통용): Agent description 62/62, Bash description 53%."""
    if not isinstance(inp, dict):
        return ""
    if name == "Bash":
        s = inp.get("description") or inp.get("command") or ""
    elif name in FILE_VERB:
        f = (inp.get("file_path") or inp.get("notebook_path") or "").rsplit("/", 1)[-1]
        s = f"{f} {FILE_VERB[name]}" if f else ""
    elif name in ("Grep", "Glob"):
        s = inp.get("pattern") or ""
    elif name in ("Agent", "Task"):
        s = inp.get("description") or ""
    elif name == "SendMessage":
        s = f"→ {inp.get('to') or inp.get('recipient') or '?'}: {inp.get('summary') or first_line(inp.get('message') or '', 80)}"
    elif name == "Skill":
        s = inp.get("skill") or ""
    elif name in ("WebSearch",):
        s = inp.get("query") or ""
    elif name in ("WebFetch",):
        s = inp.get("url") or ""
    else:
        s = next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
    return first_line(str(s), 120)


def brief_is_code(name: str, inp: dict) -> bool:
    """tool_brief 가 날것 인자인가 (명령·패턴·주소). 설명문(Bash description·Agent description·"파일명 읽기")은 아니다.
    화면은 인자만 고정폭으로 쓴다 — 한국어 설명까지 고정폭이라 "기획 세션 상태 감시"가 띄어 보였음 (12-13 사용자 캡처)."""
    if not isinstance(inp, dict):
        return False
    if name == "Bash":
        return not inp.get("description")
    if name in FILE_VERB or name in ("Agent", "Task", "SendMessage", "Skill", "WebSearch"):
        return False
    return True


def _input_text(inp) -> str:
    """도구 인자의 글 값 앞부분 (Bash 설명엔 없고 명령에만 task 경로가 있는 경우가 흔하다)."""
    if not isinstance(inp, dict):
        return ""
    return " ".join(_cut(v, 400) for v in inp.values() if isinstance(v, str))


def _cut(s: str, n: int) -> str:
    """낱말 중간에서 자르지 않는다 — 'panel5' 가 'panel' 로 잘리면 다른 task 이름이 된다."""
    if len(s) <= n:
        return s
    s = s[:n]
    return s[:s.rindex(" ")] if " " in s else ""


def _user_texts(content) -> list[str]:
    """사람·하네스가 넣은 글만 (tool_result 안의 글은 다른 기록을 읽은 출력일 수 있어 보지 않는다)."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [c.get("text") or "" for c in content if isinstance(c, dict) and c.get("type") == "text"]
    return []


def parse_line(line: str, self_name: str) -> list[Item]:
    try:
        d = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return [Item("unknown")] if line.strip() else []
    if not isinstance(d, dict):
        return [Item("unknown")]
    t = d.get("type")
    if t in IGNORED:
        return []
    if t not in USED:
        return [Item("unknown")]
    at = iso(d.get("timestamp"))
    if t == "cost-state":
        c = d.get("totalCostUSD")
        return [Item("cost", at, cost=float(c))] if isinstance(c, (int, float)) else []
    if t == "ai-title":
        return [Item("title", at, brief=first_line(d.get("aiTitle") or "", 120))]
    msg = d.get("message") or {}
    out: list[Item] = []
    if t == "assistant":
        for c in msg.get("content") or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                name, inp = c.get("name") or "?", c.get("input") or {}
                out.append(Item("tool", at, name=name, brief=tool_brief(name, inp), tool_use_id=c.get("id") or "",
                                match=_input_text(inp), code=brief_is_code(name, inp)))
                if name == "SubagentHandback" and isinstance(inp, dict) and isinstance(inp.get("message"), str):
                    out.append(Item("report", at, brief=inp["message"].strip()[:REPORT_CHARS]))   # 12-13 CLI 2.1.346 서브에이전트 기록 끝
                if name == "SendMessage" and isinstance(inp, dict):
                    body = inp.get("message") or inp.get("content") or ""
                    if isinstance(body, str) and body.strip():       # 빈 글 + notify_when_idle = 알림 구독 (사건 아님)
                        out.append(Item("event", at, ev_kind="message", frm=self_name,
                                        to=str(inp.get("to") or inp.get("recipient") or ""), brief=first_line(body)))
            elif c.get("type") == "text" and (c.get("text") or "").strip():
                out.append(Item("text", at, brief=c["text"].strip()[:400]))
        return out
    # user
    origin = d.get("origin") if isinstance(d.get("origin"), dict) else {}
    for s in _user_texts(msg.get("content")):
        s2 = s.lstrip()
        if s2.startswith("<cross-session-message"):
            m = CROSS.match(s2)
            frm = origin.get("name") or (_attr(m.group(1), "from-name") if m else "") or "?"
            body = origin.get("body") or (m.group(2) if m else "")
            out.append(Item("event", at, ev_kind="message", frm=frm, to=self_name, brief=first_line(body)))
        elif s2.startswith("[Cross-session idle notice]"):
            m = IDLE.match(s2)
            who = m.group(1) if m else "?"
            if m and m.group(2) == "has exited":
                out.append(Item("event", at, ev_kind="notice", frm=who, to=self_name, brief=f"{who} 세션이 끝남"))
            else:
                r = REPORT.search(s2)
                out.append(Item("event", at, ev_kind="idle", frm=who, to=self_name,
                                brief=first_line(r.group(1) if r else "멈춤 (차례 끝)")))
        elif s2.startswith("<task-notification>"):
            tags = dict(TN_TAG.findall(s2))
            out.append(Item("bgnote", at, task_id=tags.get("task-id", ""),
                            brief=first_line(tags.get("summary") or f"백그라운드 작업 {tags.get('status', '끝')}")))
    return out
