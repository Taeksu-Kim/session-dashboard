"""세션마다 비용·맥락·만진 파일·대기 중인 선택지 질문 — 세션 기록(jsonl)을 끝까지 한 번, 그 뒤로는 늘어난 끝만 읽는다. LLM·claude 실행 0.

- 비용 = 기록의 `cost-state` 줄 totalCostUSD (Claude Code 가 쓴 API 환산값). 프로세스마다 0부터 다시 세므로 값이 줄면 앞 구간을 더한다.
- 맥락 = 마지막 assistant 줄 usage 의 input + cache_read + cache_creation (다음 요청이 다시 읽을 크기).
- 프로젝트 = 세션이 만진 파일로 귀속 (Edit·Write·NotebookEdit 3점, Read 1점). 12-18 측정: 루트(side_projects)에서 연 세션이 14일 비용의 73% —
  연 폴더로는 프로젝트가 안 갈리고, 만진 파일로 나누면 한 세션의 최다 프로젝트 몫 중앙값 0.96 (history 2026-12-18_dashboard).
- 선택지 질문 = 마지막 AskUserQuestion 호출에 tool_result 가 아직 없으면 그 질문 (화면이 선택지 글을 단추로 그린다).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .records import iso

FILE_TOOLS = {"Edit": 3, "Write": 3, "NotebookEdit": 3, "MultiEdit": 3, "Read": 1}
NOT_PROJECT = {"tasks", "reference"}            # 루트 바로 아래지만 프로젝트가 아닌 공용 폴더 (task 파일·참고 문서)
MARKERS = ("CLAUDE.md", "README.md", ".git", "pyproject.toml", "package.json")
TAIL_MAX = 6000                                 # 세션 꼬리 글 보관 길이 (글 끝 블록·마지막 문단만 보면 됨)
FIRST_READ_MAX = 80_000_000                     # 처음 읽기 상한 (이보다 큰 기록은 끝 쪽만 — 비용 줄은 자주 찍혀 끝에도 있다)


def _is_container(p: Path) -> bool:
    """표시 파일 없이 하위 폴더만 있는 묶음 폴더 (예: games/ 아래 the_bazaar·nine_kings). 없는 경로는 묶음이 아님."""
    try:
        if not p.is_dir() or any((p / m).exists() for m in MARKERS):
            return False
        return any(c.is_dir() and not c.name.startswith(".") for c in p.iterdir())
    except OSError:
        return False


def project_of(path: str, roots: list[Path], _cache: dict | None = None) -> str | None:
    """파일 경로 → 프로젝트 이름 (가장 깊은 뿌리 바로 아래 칸, 묶음 폴더면 한 칸 더). 뿌리 밖·공용 폴더는 None."""
    if not path:
        return None
    p = Path(path)
    best = None
    for r in roots:
        try:
            rel = p.relative_to(r)
        except ValueError:
            continue
        if best is None or len(r.parts) > len(best[0].parts):
            best = (r, rel)
    if best is None:
        return None
    r, rel = best
    parts = rel.parts
    if len(parts) < 2 or parts[0] in NOT_PROJECT:        # 뿌리 바로 아래 파일(CLAUDE.md 등)·공용 폴더
        return None
    key = (r, parts[0])
    cache = _cache if _cache is not None else {}
    if key not in cache:
        cache[key] = _is_container(r / parts[0])
    if cache[key] and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def cwd_project(cwd: str | None, roots: list[Path]) -> str | None:
    """연 폴더 → 프로젝트 (만진 파일이 없을 때만 쓴다). 뿌리 자신이면 그 뿌리 이름."""
    if not cwd:
        return None
    hit = project_of(str(Path(cwd) / "_"), roots)
    if hit:
        return hit
    c = Path(cwd)
    for r in sorted(roots, key=lambda x: -len(x.parts)):
        if c == r:
            return r.name
    return None                                     # 뿌리 밖(/tmp 등) — 화면은 '기타 폴더'로 묶는다


FIRST_REF = re.compile(r"tasks/([\w.\-가-힣]+?)\.md")


@dataclass
class Usage:
    path: Path
    offset: int = 0
    buf: bytes = b""
    cost_done: float = 0.0                  # 앞 프로세스들의 비용 합
    cost_now: float = 0.0                   # 지금 프로세스의 누적
    has_cost: bool = False
    ctx: int = 0
    model: str | None = None
    last_at: float | None = None            # 마지막 assistant 응답 시각 (캐시가 살아 있는지 가늠)
    touch: Counter = field(default_factory=Counter)
    question: dict | None = None
    last_text: str = ""                     # 그중 마지막 글 하나 — 블록이 붙은 보고. 카드 배경은 여기서 먼저 뽑는다 (진행 중 혼잣말 빼고)
    tail_text: str = ""                     # 마지막 사람 말 뒤에 세션이 쓴 글 (끝 TAIL_MAX 자) — 글 끝 블록·글 속 질문을 잡는다 (items.py)
    tail_at: float | None = None            # 그 글의 마지막 시각
    human_at: float | None = None           # 마지막 사람 말 시각 (작업 중 보낸 말 = queued_command 포함)
    # 사람이 말하기 직전 꼬리 글 — 블록이 있었으면 보관해 둔다. 사람이 정할 것과 상관없는 말을 보내도 세션이 새 블록을 쓸 때까지
    # 카드가 남게 (12-20 사용자 "앞의 내용을 관리세션에서 취소하지 않는한은 계속 대시보드에서는 이전 결정 사항등은 남아야"). since = 그 뒤 사람 말들
    held_text: str = ""
    held_at: float | None = None
    human_since: list = field(default_factory=list)
    first_ref: str | None = None            # 첫 사람 말이 가리킨 task 파일 이름 (tasks/<이름>.md) — 무엇을 이어받았나 = 묶음 (structure.md §3.1)
    _first_done: bool = False
    _q_id: str = ""
    _q_msg: str | None = None
    # 결과가 아직 안 온 메인 도구 호출 (id → 화면용 한 줄) — 승인 대기 카드가 "무엇을 허용하나"를 보이게 (12-19 최종 평가 ⑦).
    # 도구 호출 줄은 권한 결정 전에 기록된다 (진짜 기록: 사람이 거절한 13건 모두 tool_use 가 먼저, 간격 중앙 4.8초 — 12-19 측정)
    pending: dict = field(default_factory=dict)
    _p_msg: str | None = None

    @property
    def cost(self) -> float | None:
        return round(self.cost_done + self.cost_now, 4) if self.has_cost else None

    def feed(self, line: str, roots: list[Path], cache: dict) -> None:
        try:
            d = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(d, dict):
            return
        t = d.get("type")
        if t == "cost-state":
            c = d.get("totalCostUSD")
            if isinstance(c, (int, float)):
                if self.has_cost and c + 1e-9 < self.cost_now:     # 새 프로세스 (재개) — 앞 구간을 더해 둔다
                    self.cost_done += self.cost_now
                self.cost_now, self.has_cost = float(c), True
            return
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        if t == "attachment" and isinstance(d.get("attachment"), dict) and d["attachment"].get("type") == "queued_command":
            p = d["attachment"].get("prompt")
            if _human_text(p if isinstance(p, str) else ""):
                self._human(iso(d.get("timestamp")), p)
            return
        if t == "assistant":
            if d.get("isSidechain"):
                return
            if self._q_id and msg.get("id") != self._q_msg:     # 질문 뒤에 다른 메인 응답 = 그 질문은 답 없이 지나감 (재개 등)
                self.question, self._q_id = None, ""
            if self.pending and msg.get("id") != self._p_msg:   # 결과 없이 다음 응답이 옴 = 끊긴 호출 (재개 등) — 남겨 두지 않는다
                self.pending.clear()
            u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            c = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if c:
                self.ctx = c
            if msg.get("model") and not str(msg.get("model")).startswith("<"):
                self.model = msg["model"]
            at = iso(d.get("timestamp"))
            if at and (self.last_at is None or at > self.last_at):
                self.last_at = at
            for x in msg.get("content") or []:
                if isinstance(x, dict) and x.get("type") == "text" and isinstance(x.get("text"), str) and x["text"].strip():
                    self.tail_text = (self.tail_text + "\n\n" + x["text"])[-TAIL_MAX:] if self.tail_text else x["text"][-TAIL_MAX:]
                    self.last_text = x["text"][-TAIL_MAX:]
                    self.tail_at = at or self.tail_at
            for x in msg.get("content") or []:
                if not isinstance(x, dict) or x.get("type") != "tool_use":
                    continue
                inp = x.get("input") if isinstance(x.get("input"), dict) else {}
                w = FILE_TOOLS.get(x.get("name") or "")
                if w:
                    pj = project_of(inp.get("file_path") or inp.get("notebook_path") or "", roots, cache)
                    if pj:
                        self.touch[pj] += w
                if x.get("id") and x.get("name") != "AskUserQuestion":
                    self.pending[x["id"]] = pending_line(x.get("name") or "", inp)
                    self._p_msg = msg.get("id")
                    while len(self.pending) > PENDING_MAX:
                        self.pending.pop(next(iter(self.pending)))
                if x.get("name") == "AskUserQuestion":
                    self.question, self._q_id, self._q_msg = _question(inp), x.get("id") or "", msg.get("id")
                    if self.question is not None:
                        self.question["id"] = self._q_id
        elif t == "user" and not d.get("isSidechain") and not d.get("isMeta") and _human_text(_user_text(msg)):
            if not self._first_done:
                self._first_done = True
                m = FIRST_REF.search(_user_text(msg)[:2000])
                self.first_ref = m.group(1) if m else None
            self._human(iso(d.get("timestamp")), _user_text(msg))
        if t == "user" and self.pending:
            for x in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
                if isinstance(x, dict) and x.get("type") == "tool_result":
                    self.pending.pop(x.get("tool_use_id"), None)
        if t == "user" and self._q_id:
            for x in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
                if isinstance(x, dict) and x.get("type") == "tool_result" and x.get("tool_use_id") == self._q_id:
                    self.question, self._q_id = None, ""

    def _human(self, at: float | None, text: str = "") -> None:
        if self.tail_text:                  # 세션이 답을 쓴 뒤의 첫 사람 말 — 그 답을 보관 (블록 여부는 읽는 쪽이 본다)
            self.held_text, self.held_at, self.human_since = self.tail_text, self.tail_at, []
        self.human_since = (self.human_since + [text[-4000:]])[-20:]
        self.tail_text, self.last_text, self.tail_at = "", "", None
        if at and (self.human_at is None or at > self.human_at):
            self.human_at = at

    def project(self) -> tuple[str | None, float]:
        """(가장 많이 만진 프로젝트, 그 몫). 만진 게 없으면 (None, 0)."""
        if not self.touch:
            return None, 0.0
        top, n = self.touch.most_common(1)[0]
        return top, n / sum(self.touch.values())

    def public(self, now: float) -> dict:
        pj, share = self.project()
        return {"cost": self.cost, "ctx": self.ctx or None, "model": self.model, "last_at": self.last_at,
                "idle": round(now - self.last_at) if self.last_at else None,
                "project": pj, "project_share": round(share, 2), "question": self.question,
                "pending_tools": list(self.pending.values()), "first_ref": self.first_ref}


def _user_text(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(x.get("text") or "" for x in c if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _human_text(s: str) -> bool:
    """사람이 친 말인가 — 도구 결과·시스템 알림·명령 표식(<task-notification>, <command-name>, <system-reminder> …)·다른 세션 메시지는 아님."""
    s = (s or "").strip()
    return bool(s) and not s.startswith("<") and not s.startswith("[Request interrupted")


PENDING_MAX = 4
PENDING_TEXT = 600


def pending_line(name: str, inp: dict) -> dict:
    """도구 호출 하나 → 승인 카드에 보일 것: 무엇을(what) · 어디에(where) · 크기(size). 내용을 지어내지 않는다 — 입력에 있는 글자만."""
    s = lambda v, n=PENDING_TEXT: (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))[:n]
    lines = lambda v: (v.count("\n") + 1) if isinstance(v, str) and v else 0
    if name == "Bash":
        return {"tool": name, "what": s(inp.get("command") or ""), "note": s(inp.get("description") or "", 160), "kind": "cmd"}
    if name in ("Edit", "MultiEdit"):
        eds = inp.get("edits") if isinstance(inp.get("edits"), list) else [inp]
        rm = sum(lines(e.get("old_string")) for e in eds if isinstance(e, dict)); add = sum(lines(e.get("new_string")) for e in eds if isinstance(e, dict))
        first = next((e.get("new_string") for e in eds if isinstance(e, dict) and isinstance(e.get("new_string"), str)), "")
        return {"tool": name, "what": s(inp.get("file_path") or ""), "size": f"-{rm}줄 +{add}줄", "body": s(first, 400), "kind": "file"}
    if name in ("Write", "NotebookEdit"):
        body = inp.get("content") if name == "Write" else inp.get("new_source")
        return {"tool": name, "what": s(inp.get("file_path") or inp.get("notebook_path") or ""), "size": f"{lines(body)}줄", "body": s(body or "", 400), "kind": "file"}
    if name in ("WebFetch", "WebSearch"):
        return {"tool": name, "what": s(inp.get("url") or inp.get("query") or ""), "kind": "web"}
    return {"tool": name, "what": s(inp, 300), "kind": "other"}


def _question(inp: dict) -> dict | None:
    """AskUserQuestion 입력 → 화면용. 질문이 하나이고 한 개 고르기일 때만 단추(번호)로 답할 수 있다 — 아니면 simple=False."""
    qs = inp.get("questions") if isinstance(inp.get("questions"), list) else []
    if not qs or not isinstance(qs[0], dict):
        return None
    q = qs[0]
    opts = [o.get("label") for o in (q.get("options") or []) if isinstance(o, dict) and isinstance(o.get("label"), str)]
    descs = [o.get("description") or "" for o in (q.get("options") or []) if isinstance(o, dict) and isinstance(o.get("label"), str)]
    return {"text": str(q.get("question") or "")[:400], "header": str(q.get("header") or "")[:40],
            "options": [s[:120] for s in opts][:8], "descs": [str(s)[:200] for s in descs][:8],
            "multi": bool(q.get("multiSelect")), "count": len(qs), "simple": len(qs) == 1 and not q.get("multiSelect") and len(opts) >= 2}


class UsageBook:
    """세션 id → Usage. update 는 늘어난 끝만 읽는다 (처음은 전체, 상한 FIRST_READ_MAX)."""

    def __init__(self, roots: list[Path]) -> None:
        self.roots = [Path(r) for r in roots]
        self.book: dict[str, Usage] = {}
        self._cache: dict = {}

    def update(self, sid: str, path: Path | None) -> Usage | None:
        if not sid or path is None:
            return self.book.get(sid)
        u = self.book.get(sid)
        if u is None or u.path != path:
            u = self.book[sid] = Usage(path)
        try:
            size = path.stat().st_size
        except OSError:
            return u
        if size < u.offset:                     # 잘림·바뀜 → 처음부터
            self.book[sid] = u = Usage(path)
        if size == u.offset:
            return u
        start = u.offset if u.offset else max(0, size - FIRST_READ_MAX)
        try:
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return u
        if start and not u.offset and b"\n" in data:
            data = data.split(b"\n", 1)[1]
        u.offset = size
        lines = (u.buf + data).split(b"\n")
        u.buf = lines.pop()
        for ln in lines:
            if ln.strip():
                u.feed(ln.decode("utf-8", "replace"), self.roots, self._cache)
        return u

    def get(self, sid: str | None) -> Usage | None:
        return self.book.get(sid or "")

    def forget(self, keep: set[str]) -> None:
        for k in [k for k in self.book if k not in keep]:
            del self.book[k]
