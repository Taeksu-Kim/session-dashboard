"""task 파일(`side_projects/tasks/*.md`) 읽기 — multi-session 스킬이 쓰는 모양만 안다.

첫 줄 `# <이름> — <제목>`, `끝 조건:`, `소통용:`, `## 역할` 표, `## 결정`·`## 상태` 목록,
`## 세션` 줄 `- <YYYY-MM-DD HH:MM> 띄움|정리 <이름(역따옴표)> (id <8자>) — <역할> — …`.
모르는 모양은 건너뛴다 (빈 값). LLM 0.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

COORD_ID_RE = re.compile(r"\s*\(id ([0-9a-f]{8})\)\s*$")
SESSION_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) (띄움|정리) `([^`]+)` \(id ([0-9a-f]{8})\)(?: — ([^—\n]+))?")


@dataclass
class SessionLine:
    at: float                       # 로컬 시각 → epoch 초
    action: str                     # "spawn" | "cleanup"
    name: str
    id8: str
    role: str


AGENDA_STATES = ("열림", "답함", "미룸", "소통용이 정함", "취소")
AGENDA_KINDS = ("결정", "승인", "실행", "정리", "제안")
AGENDA_LINE = re.compile(r"^- \[(열림|답함|미룸|소통용이 정함|취소)\] (\S+) · (결정|승인|실행|정리|제안) · (막힘|안 막힘) — (.+)$")
AGENDA_BY = re.compile(r"^(\S+) (\d{2}-\d{2} \d{2}:\d{2})$")
AGENDA_ID = re.compile(r"[0-9A-Za-z가-힣_.-]{1,40}")
OPTION_SPLIT = re.compile(r"\s+(?=\([a-z]\)\s)")
ANSWER_TAIL = re.compile(r"^(.*) (\S+) (\d{2}-\d{2} \d{2}:\d{2})$")


@dataclass
class AgendaItem:
    """`## 안건` 한 줄 (multi-session sessions.md 2 형식). 모양이 안 맞는 줄도 버리지 않고 ok=False 로 남긴다 — 화면이 날것 그대로 보인다
    (안건이 화면에서 빠지는 것이 이 기능이 막으려는 실패라서)."""
    id: str
    state: str = "열림"
    kind: str = ""
    blocking: bool = False
    ask: str = ""
    options: list[str] = field(default_factory=list)   # "(a) …" 하나씩 — 줄에 표시가 없으면 통째로 하나
    rec: str = ""
    by: str = ""
    at: float | None = None
    answer: str = ""
    answer_by: str = ""
    answer_at: float | None = None
    why: str = ""
    raw: str = ""
    ok: bool = True

    def public(self) -> dict:
        return {"id": self.id, "state": self.state, "kind": self.kind, "blocking": self.blocking, "ask": self.ask,
                "options": self.options, "rec": self.rec, "by": self.by, "at": self.at, "answer": self.answer,
                "answer_by": self.answer_by, "answer_at": self.answer_at,
                "why": self.why, "raw": self.raw, "ok": self.ok}


def _md_epoch(s: str, now: float | None = None) -> float | None:
    """`MM-DD HH:MM` → epoch (올해, 하루 넘게 미래면 작년)."""
    now = now or time.time()
    year = time.localtime(now).tm_year
    try:
        at = time.mktime(time.strptime(f"{year}-{s}", "%Y-%m-%d %H:%M"))
    except ValueError:
        return None
    if at - now > 86400:
        at = time.mktime(time.strptime(f"{year - 1}-{s}", "%Y-%m-%d %H:%M"))
    return at


def parse_agenda_line(line: str, body: str = "") -> AgendaItem:
    raw = line[2:].strip() if line.startswith("- ") else line.strip()
    m = AGENDA_LINE.match(line.rstrip())
    if not m:
        rid = re.search(r"\] (\S+)", line)
        return AgendaItem(id=rid.group(1) if rid else "", raw=raw, why=body, ok=False,
                          state=next((s for s in AGENDA_STATES if line.startswith(f"- [{s}]")), "열림"))
    state, iid, kind, block, rest = m.groups()
    answer = ""
    if " → " in rest:
        rest, answer = rest.rsplit(" → ", 1)
    parts = [p.strip() for p in rest.split(" | ")]
    ask, by, at = parts[0], "", None
    tail = AGENDA_BY.match(parts[-1]) if len(parts) > 1 else None
    if tail:
        by, at = tail.group(1), _md_epoch(tail.group(2))
        parts = parts[:-1]
    rec = next((p[len("추천"):].strip() for p in parts[1:] if p.startswith("추천")), "")
    options = [o.strip() for p in parts[1:] if not p.startswith("추천") for o in OPTION_SPLIT.split(p) if o.strip()]
    rec = rec.lstrip(":： ").strip()
    answer, a_by, a_at = answer.strip(), "", None
    am = ANSWER_TAIL.match(answer)
    if am:
        answer, a_by, a_at = am.group(1), am.group(2), _md_epoch(am.group(3))
    return AgendaItem(id=iid, state=state, kind=kind, blocking=block == "막힘", ask=_strip_md(ask) if "`" not in ask else ask,
                      options=options, rec=rec, by=by, at=at, answer=answer, answer_by=a_by, answer_at=a_at, why=body, raw=raw)


def parse_agenda(lines: list[str]) -> list[AgendaItem]:
    """`- [상태] …` 줄 + 그 아래 들여 쓴 줄(왜·고르면)을 한 안건으로. `- `로 시작하지만 상태 칸이 없는 줄도 모양 안 맞음으로 남긴다."""
    out: list[tuple[str, list[str]]] = []
    for ln in lines:
        if ln.startswith("- "):
            out.append((ln, []))
        elif ln.startswith((" ", "\t")) and ln.strip() and out:
            out[-1][1].append(ln.strip())
    items = [parse_agenda_line(ln, " ".join(body)) for ln, body in out]
    for k, a in enumerate(items):
        if not a.ok and not a.id:
            a.id = f"?{k + 1}"          # 모양 안 맞는 줄 — 화면 열쇠만 (task 파일엔 안 씀)
    return items


@dataclass
class TaskInfo:
    name: str                       # 파일 이름 (확장자 뺀 것) — API 키
    title: str
    goal: str
    coordinator: str | None
    roles: list[dict] = field(default_factory=list)       # [{session, does, owns}]
    # 관리 세션의 bg id (8자) — `관리: 이름 (id …)` 또는 `## 상태` 넘김 줄 '→ 이름 (id …)'. 이름은 프로젝트끼리 겹친다
    # (12-20: 관리_세션-h4·-h5 가 유튜브·주식에 둘씩) — 세션은 id 로 알아본다
    coordinator_id: str | None = None
    decisions: list[str] = field(default_factory=list)
    status: list[str] = field(default_factory=list)
    policy: list[dict] = field(default_factory=list)       # ## 정책 — [{label, text, more, src}] 머리 줄마다 (들여 쓴 줄은 more)
    checklist: list[dict] = field(default_factory=list)    # ## 체크리스트 — [{group, items: [{done, text, why}]}]
    sessions: list[SessionLine] = field(default_factory=list)
    agenda: list[AgendaItem] = field(default_factory=list)
    bundle: str | None = None       # 머리 줄 '묶음: <이름>' — 이 일감이 든 묶음(이름 붙은 주제). 없으면 상위: 를 따라간다 (structure.md §3.1)
    parent: str | None = None       # 머리 줄 '상위: <task 또는 묶음 이름>' — 예전 꼴. 묶음: 이 없을 때만 묶음을 정하는 데 쓴다
    autonomy: int | None = None     # '자율: 1|2|3' — 없으면 부모 것을 물려받음 (§3.5)
    related: list[str] = field(default_factory=list)   # '관련: a, b' — 집계에 안 넣는 옆 링크
    path: str = ""
    mtime: float = 0.0

    def members(self) -> dict[str, str]:
        """작업 세션 이름 → id8 (마지막 띄움 기준)."""
        out: dict[str, str] = {}
        for s in self.sessions:
            if s.action == "spawn":
                out[s.name] = s.id8
        return out

    def cleaned(self) -> set[str]:
        last: dict[str, str] = {}
        for s in self.sessions:
            last[s.name] = s.action
        return {n for n, a in last.items() if a == "cleanup"}

    def role_of(self, name: str) -> str:
        # 역할 표의 세션 칸은 전체 이름(ledger-improve-impl)도, task 접두어를 뗀 이름(macro → holdings-us-outlook-macro)도 쓴다
        # (12-13 실제 task 파일 역할 줄 20개 중 6개가 짧은 이름 — 정확히 같을 때만 찾아서 카드에 'macro' 가 또 나왔음)
        for r in self.roles:
            if r["session"] in (name, name.removeprefix(self.name + "-")):
                return r["does"]
        for s in self.sessions:
            if s.name == name and s.role:
                return s.role
        return ""

    def role_label(self, name: str) -> str:
        """화면 교신 칸 역할 칸의 짧은 이름 — '제작'·'기획·패키징'. 역할 표 '맡을 일'이 '제작: …'이면 콜론 앞, 아니면 `## 세션` 줄의 역할 낱말
        (12-20 사용자 "어느세션에서 하고있는지가 좀 더 명확히" — 세션 이름 'YouTube 영상 주제 선정 스킬'이 실제로는 제작이었다). 없으면 ''."""
        short = name.removeprefix(self.name + "-")
        for r in self.roles:
            cell = r["session"]
            if cell in (name, short) or cell.startswith((name + " ", name + "(")):
                d = r["does"]
                if ":" in d[:16]:
                    return d.split(":", 1)[0].strip()
                return re.split(r"[·,(—]", d, maxsplit=1)[0].strip()[:14]
        for s in reversed(self.sessions):
            if s.name == name and s.role:
                return s.role.split(" — ")[0].strip()[:16]
        return ""

    def now(self) -> dict | None:
        """`## 상태` 마지막 항목 — 프로젝트가 지금 어디까지 왔나 (관리 세션이 단계마다 씀). '관리_세션-h4 12-20 03:4x: …' 꼴이면 쓴 쪽·시각을 가른다."""
        if not self.status:
            return None
        x = self.status[-1]
        m = re.match(r"^(?P<by>[^\s:`]+)\s+(?P<when>\d{2}-\d{2}\s+\d{2}:\d[\dx])\s*:\s*(?P<text>.+)", x, re.S) \
            or re.match(r"^(?P<by>)(?P<when>\d{2}-\d{2}\s+\d{2}:\d[\dx])\s+(?P<text>.+)", x, re.S)
        return {"by": m["by"], "when": m["when"], "text": m["text"]} if m else {"by": "", "when": "", "text": x}

    def public(self) -> dict:
        return {"name": self.name, "title": self.title, "goal": self.goal, "coordinator": self.coordinator,
                "roles": self.roles, "decisions": self.decisions, "status": self.status,
                "policy": self.policy, "checklist": self.checklist,
                "sessions": [{"at": s.at, "action": s.action, "name": s.name, "id": s.id8, "role": s.role}
                             for s in self.sessions],
                "agenda": [a.public() for a in self.agenda],
                "bundle": self.bundle, "parent": self.parent, "autonomy": self.autonomy, "related": self.related,
                "path": self.path, "mtime": self.mtime}


def _local_epoch(s: str) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M"))


BOLD = re.compile(r"(?<![/*])\*\*(?=\S)(.+?)(?<=[^/\s*])\*\*")


def _strip_md(s: str) -> str:
    """역따옴표와 굵게(**글**)만 뺀다. 경로 glob 의 `/**` 는 남긴다 (예: `ask_panel/tests/**`)."""
    return BOLD.sub(r"\1", s).replace("`", "").strip()


LABEL_HEAD = 22      # 첫 `:` 앞이 이보다 짧으면 그것을 이름표로
LABEL_CUT = 18       # 아니면 앞 이만큼 (낱말 경계) + …
# 맨 앞 프로젝트 폴더 이름(ask_panel·stock_agent) — 이름표에서 뗀다 (요약기 답·제목 앞부분 둘 다. 진짜 제목 7개가 `ask_panel …` 로 시작, 12-13)
PROJECT_HEAD = re.compile(r"^`?[a-z][a-z0-9]*(?:_[a-z0-9]+)+`?\s+(?:의\s+|을\s+|를\s+)?")


def title_label(title: str, name: str = "") -> str:
    """이름표(Haiku)가 아직 없거나 못 만들 때 쓰는 제목 앞부분 — 목록에 빈칸이 생기지 않게. LLM 0.
    첫 `:` 앞이 짧으면 그것, 아니면 앞 LABEL_CUT 자를 낱말 경계에서 자르고 …"""
    t = _strip_md(title or "").strip()
    if not t or t == name:
        return name or t
    rest = PROJECT_HEAD.sub("", t, count=1)
    if rest != t and any("가" <= ch <= "힣" for ch in rest):
        t = rest
    head = re.split(r"[:：]", t, maxsplit=1)[0].strip()
    if 2 <= len(head) <= LABEL_HEAD and head != t:
        return head
    if len(t) <= LABEL_HEAD:
        return t
    cut = t[:LABEL_CUT]
    if " " in cut[LABEL_CUT // 2:]:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" ,·(—-") + "…"


SRC_RE = re.compile(r"\((사람|초안|가정|기록)[^)]*\)")


def _policy(lines: list[str]) -> list[dict]:
    """## 정책 → 머리 줄(들여 쓰지 않은 줄·'- ' 줄)마다 한 항목. 들여 쓴 줄은 그 항목의 more. src = 처음 나온 (사람…)·(초안…)·(가정…)·(기록…) 표시
    (manage.md: 칸마다 (사람)·(초안 수락)·(기록: 출처)). 화면 '정책' 칸이 항목을 접어 보인다 (12-20 사용자 "정책이나 체크포인트등도 바로 확인")."""
    out: list[dict] = []
    for ln in lines:
        if not ln.strip():
            continue
        if ln.startswith((" ", "\t")) and out:
            out[-1]["more"].append(ln.strip())
            continue
        t = ln[2:].strip() if ln.startswith("- ") else ln.strip()
        lead = re.match(r"^(\([^)]*\))\s*", t)           # '- (사람 12-19 15:5x) 세션 분담: …' — 앞 괄호는 출처
        tag = lead.group(1) if lead else ""
        t = t[lead.end():] if lead else t
        m = re.match(r"^([^:：(（]{1,24}?)\s*(\([^)]*\))?\s*[:：]\s*(.*)$", t)
        label, text = (m.group(1).strip(), (m.group(3) or "").strip()) if m else ("", t)
        tag = tag or (m.group(2) or "" if m else "")
        out.append({"label": label, "text": text, "more": [], "src": "", "tag": tag.strip("()")})
    for p in out:
        m = SRC_RE.search(" ".join(["(" + p["tag"] + ")", p["label"], p["text"]] + p["more"]))
        p["src"] = m.group(1) if m else ""
    return out


def _checklist(lines: list[str]) -> list[dict]:
    """## 체크리스트 → 묶음('착수 전:' 같은 머리 줄)마다 항목 [{done, text, why}] — 'why' 는 ' — ' 뒤 근거 (manage.md 5: 항목마다 근거 칸)."""
    out: list[dict] = []
    for ln in lines:
        s = ln.strip()
        if not s or (s.startswith("(") and s.endswith(")")):
            continue
        m = re.match(r"^- \[( |x|X)\]\s*(.+)$", s) or re.match(r"^- ()(.+)$", s)
        if m:
            if not out:
                out.append({"group": "", "items": []})
            body = m.group(2)
            text, _, why = body.partition(" — ")
            out[-1]["items"].append({"done": m.group(1).lower() == "x", "text": text.strip(), "why": why.strip()})
        elif ln.startswith((" ", "\t")) and out and out[-1]["items"]:
            out[-1]["items"][-1]["why"] = (out[-1]["items"][-1]["why"] + " " + s).strip()
        else:
            g, _, rest = s.partition(":")
            out.append({"group": g.strip(), "items": [], **({"note": rest.strip()} if rest.strip() else {})})
    return [g for g in out if g["items"] or g.get("note")]


def _bullets(lines: list[str]) -> list[str]:
    """`- ` 로 시작하는 줄 + 들여 쓴 이어지는 줄을 한 항목으로."""
    out: list[str] = []
    for ln in lines:
        if ln.startswith("- "):
            out.append(ln[2:].strip())
        elif ln.startswith((" ", "\t")) and ln.strip() and out:
            out[-1] += " " + ln.strip()
    return out


def parse_task(path: Path) -> TaskInfo:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    name = path.stem
    title = ""
    if lines and lines[0].startswith("# "):
        head = lines[0][2:].strip()
        title = head.split(" — ", 1)[1].strip() if " — " in head else head
    goal, coordinator, coordinator_id = "", None, None
    bundle, parent, autonomy, related = None, None, None, []
    sections: dict[str, list[str]] = {}
    cur: str | None = None
    for i, ln in enumerate(lines):
        if ln.startswith("끝 조건:") and not goal:
            parts = [ln[len("끝 조건:"):].strip()]
            for nxt in lines[i + 1:]:              # 끝 조건이 여러 줄로 이어지는 경우 (다음 머리말 전까지)
                if not nxt.strip() or nxt.startswith(("소통용:", "관리:", "프로젝트 폴더:", "#", "- ")) or ":" in nxt[:12]:
                    break
                parts.append(nxt.strip())
            goal = _strip_md(" ".join(parts))
        elif ln.startswith(("관리:", "소통용:")) and coordinator is None:      # 관리 세션 (12-19 이름 바꿈, 옛 '소통용:'도 읽음)
            coordinator = _strip_md(ln.split(":", 1)[1]) or None
            m = COORD_ID_RE.search(coordinator or "")
            if m:
                coordinator, coordinator_id = coordinator[:m.start()].strip() or None, m.group(1)
        elif cur is None and ln.startswith("묶음:") and bundle is None:
            bundle = _strip_md(ln[len("묶음:"):]) or None
        elif cur is None and ln.startswith("상위:") and parent is None:
            parent = _strip_md(ln[len("상위:"):]) or None
        elif cur is None and ln.startswith("자율:") and autonomy is None:
            m = re.match(r"\s*([123])", ln[len("자율:"):])
            autonomy = int(m.group(1)) if m else None
        elif cur is None and ln.startswith("관련:") and not related:
            related = [x for x in (_strip_md(v) for v in re.split(r"[,·]", ln[len("관련:"):])) if x]
        if ln.startswith("## "):
            cur = ln[3:].split("(")[0].strip()
            sections[cur] = []
        elif cur is not None:
            sections[cur].append(ln)
    roles = []
    for ln in sections.get("역할", []):
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[0] in ("세션", "") or set(cells[0]) <= set("-: "):
            continue
        roles.append({"session": _strip_md(cells[0]), "does": _strip_md(cells[1]), "owns": _strip_md(cells[2])})
    sess: list[SessionLine] = []
    for ln in sections.get("세션", []):
        m = SESSION_LINE.match(ln)
        if not m:
            continue
        try:
            at = _local_epoch(m.group(1))
        except ValueError:
            continue
        sess.append(SessionLine(at, "spawn" if m.group(2) == "띄움" else "cleanup", m.group(3), m.group(4),
                                (m.group(5) or "").strip()))
    if coordinator and not coordinator_id:          # 옛 파일 — 넘김 줄에서 (마지막 것)
        for ln in reversed(sections.get("상태", [])):
            m = re.search(rf"→ `?{re.escape(coordinator)}`? \(id ([0-9a-f]{{8}})\)", ln)
            if m:
                coordinator_id = m.group(1)
                break
    return TaskInfo(name=name, title=title or name, goal=goal, coordinator=coordinator, coordinator_id=coordinator_id, roles=roles,
                    decisions=_bullets(sections.get("결정", [])), status=_bullets(sections.get("상태", [])),
                    policy=_policy(sections.get("정책", [])), checklist=_checklist(sections.get("체크리스트", [])),
                    sessions=sess, agenda=parse_agenda(sections.get("안건", [])), bundle=bundle, parent=parent, autonomy=autonomy, related=related,
                    path=str(path), mtime=path.stat().st_mtime)


def add_session_line(path: Path, name: str, id8: str, cwd: str, at: float | None = None) -> str:
    """터미널 칸 '새 세션'을 task 파일 `## 세션` 절 끝에 한 줄로 남긴다 — 총보가 이 줄로 세션을 task 에 잇는다
    (multi-session 스킬이 쓰는 줄과 같은 모양이라 소통용의 정리 도구도 그대로 읽는다). 절이 없으면 파일 끝에 만든다.
    읽고 바로 바꿔 쓴다(임시 파일 + 교체) — 다른 세션의 Edit 도구는 파일이 바뀌었으면 다시 읽으라고 멈춘다."""
    line = f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(at or time.time()))} 띄움 `{name}` (id {id8}) — 터미널 — 폴더 {cwd} — ask_panel 화면에서 띄움"
    if not SESSION_LINE.match(line):
        raise ValueError("세션 줄 모양이 아님")
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith("## ") and ln[3:].split("(")[0].strip() == "세션"), None)
    if start is None:
        out = text.rstrip("\n") + f"\n\n## 세션\n{line}\n"
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        last = max((i for i in range(start, end) if lines[i].strip()), default=start)
        lines.insert(last + 1, line)
        out = "\n".join(lines) + "\n"
    tmp = path.with_name(f".{path.name}.askp-tmp")
    tmp.write_text(out, encoding="utf-8")
    os.replace(tmp, path)
    return line


class AgendaError(Exception):
    def __init__(self, status: int, reason: str, item: AgendaItem | None = None) -> None:
        super().__init__(reason)
        self.status, self.reason, self.item = status, reason, item


def clean_answer(s, limit: int = 600) -> str:
    """답 글 — 한 줄로 (줄바꿈은 ' / '), 제어 문자·안건 줄 구분자(' → ', ' | ')는 바꾼다. 비면 ValueError."""
    if not isinstance(s, str):
        raise ValueError("답이 글이 아님")
    t = "".join(ch if ch >= " " or ch in "\n\t" else " " for ch in s).replace("\r", "")
    t = " / ".join(x.strip() for x in t.splitlines() if x.strip()).replace("\t", " ")
    t = t.replace(" → ", " -> ").replace(" | ", " / ").strip()
    if not t:
        raise ValueError("빈 답")
    return t[:limit]


def _agenda_index(lines: list[str], item_id: str) -> int:
    """`## 안건` 절에서 그 번호 줄 하나 — 없으면 404, 둘 이상이면 409 (답 쓰기·다시 읽기가 같은 규칙)."""
    start = next((i for i, ln in enumerate(lines) if ln.startswith("## ") and ln[3:].split("(")[0].strip() == "안건"), None)
    if start is None:
        raise AgendaError(404, "안건 절 없음")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    hit = [i for i in range(start + 1, end) if lines[i].startswith("- [") and re.match(rf"^- \[[^\]]+\] {re.escape(item_id)} ", lines[i])]
    if not hit:
        raise AgendaError(404, f"안건 {item_id} 없음")
    if len(hit) > 1:
        raise AgendaError(409, f"안건 {item_id} 줄이 {len(hit)}개 — task 파일에서 하나로 고쳐야 함")
    return hit[0]


def read_agenda(path: Path, item_id: str) -> AgendaItem:
    """task 파일에서 안건 하나를 지금 모양 그대로 (모니터가 다시 읽기 전에도 — 방금 쓴 답을 다시 보낼 때)."""
    if not AGENDA_ID.fullmatch(item_id or ""):
        raise AgendaError(400, "안건 번호 모양이 아님")
    lines = path.read_text(encoding="utf-8").splitlines()
    return parse_agenda_line(lines[_agenda_index(lines, item_id)])


def answer_agenda(path: Path, item_id: str, answer: str, who: str, state: str = "답함", at: float | None = None) -> AgendaItem:
    """안건 줄 끝에 ` → <답> <누가> <MM-DD HH:MM>`, 상태 칸을 바꾼다. 열림이 아니면 바꾸지 않고 409 (같은 답 두 번·이미 정함).
    읽고 바로 바꿔 쓴다(임시 파일 + 교체) — 세션들의 Edit 도구는 파일이 바뀌었으면 다시 읽으라고 멈춘다."""
    if state not in ("답함", "미룸", "취소"):
        raise AgendaError(400, f"바꿀 수 없는 상태: {state}")
    if not AGENDA_ID.fullmatch(item_id or ""):
        raise AgendaError(400, "안건 번호 모양이 아님")
    answer = clean_answer(answer) if state == "답함" else clean_answer(answer or state)
    who = clean_answer(who, 20).replace(" ", "")
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    i = _agenda_index(lines, item_id)
    cur = parse_agenda_line(lines[i])
    if cur.state != "열림":
        raise AgendaError(409, f"이미 {cur.state}" + (f": {cur.answer}" if cur.answer else ""), cur)
    stamp = time.strftime("%m-%d %H:%M", time.localtime(at or time.time()))
    line = lines[i].replace("- [열림]", f"- [{state}]", 1).rstrip() + f" → {answer} {who} {stamp}"
    lines[i] = line
    tmp = path.with_name(f".{path.name}.askp-tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return parse_agenda_line(line)
