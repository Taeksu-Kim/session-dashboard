"""task·세션 모니터 — task 파일 + 살아 있는 세션 목록 + 세션 기록(jsonl) 꼬리를 읽어 task 마다 세션 나무와 사건을 만든다.

- 1초마다 파일 크기만 보고 늘어난 끝부분만 읽는다 (처음 볼 때만 끝에서 최근 BACKFILL_LINES 줄). LLM 0.
- 살아 있는 세션 목록은 세션 파일(`session_files.py`)에서 매 tick, bg 상태·끝난 까닭은 bg 상태 파일에서. `claude agents --json` 은 보충으로만 —
  화면(SSE)이 있고 + bg 상태 파일을 못 읽은 세션이 있을 때 + SUPPLEMENT_EVERY 초에 1번 이하 (보통은 0번).
  세션 파일 형식이 다르면 agents 로 넘어가되 같은 간격, 화면에 한 줄 알림. task 폴더(/mnt/d)는 TASKS_EVERY 초마다.
  (예전엔 agents 를 3초마다 실행 → claude 실행마다 reg.exe 2회·/mnt/c 200여 회 접근, C: 끊김의 유력 원인 — 12-13)
- task 와 연결되는 세션만 본다: `소통용:` 이름 = agents 의 name, `## 세션` 줄의 id(8자) = 세션 id 앞 8자. 나머지 세션은 읽지 않는다.
- 상태는 메모리에만 (기록 파일이 원본). 이름 → 세션 id 만 SQLite 에 기억해 둔다 (소통용 세션이 꺼진 뒤에도 기록을 찾게).
- 바뀐 것은 tick 끝에 비교해서 `task`·`node`·`event` 로 내보낸다.
"""
from __future__ import annotations

import itertools
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .records import Item, first_line, iso, parse_line
from .session_files import SessionScan
from .taskfile import TaskInfo, parse_task, title_label
from .terminal import BgSpawn, SkillScanner
from .usage import UsageBook, cwd_project
from . import items as itemsmod

BACKFILL_LINES = 400
BACKFILL_BYTES = 2_000_000
NODE_EVENTS = 300
TASK_EVENTS = 300
API_EVENTS = 100
ACTIVITY = 40
TOOL_TIMES = 500                # 노드마다 도구 호출 시각 (화면이 시간축에 찍음)
TOOL_TIMES_SPAN = 7200.0        # 내보내는 범위: 최근 2시간
DEDUP_WINDOW = 600.0            # 보낸 쪽 SendMessage 와 받은 쪽 cross-session-message 를 한 사건으로
WINDOW_PAD = 600.0              # 소통용의 서브에이전트·알림을 task 에 넣는 시작 = 첫 띄움 10분 전
AGENTS_EVERY = 3.0              # 세션 파일 없이 agents 함수만 받았을 때(가짜 묶음·시험)의 간격 — 진짜 claude 엔 안 쓴다
SUPPLEMENT_EVERY = 60.0         # 진짜 `claude agents` 실행 간격 하한 (보충·형식이 다를 때 넘어간 것 모두)
LIVE_STATES = ("working", "idle", "blocked")
COORD_LOG = 3000                # 소통용 활동 기억 (task 가 새로 생기면 그 task 보기에 다시 거른다)
# 터미널 묶음 — 터미널에서 연 세션이 multi-session 스킬을 부른 자리 하나 = 보기만 하는 task 하나 (terminal.py)
TERM_PREFIX = "terminal-"
SCAN_EVERY = 5.0                # 스킬 호출 훑기 간격 (늘어난 끝만 읽음)
# task 폴더(/mnt/d, drvfs) 읽기 간격 — 예전엔 매 tick(1초) glob + md 마다 stat 으로 초당 19회 D: 접근 (12-13 소통용 측정).
# 화면에 task 파일 변경이 늦게 보이는 상한만 5초로 는다. 새 세션을 띄워 task 파일에 줄을 쓴 직후는 poke 가 바로 읽는다
TASKS_EVERY = 5.0
TERM_QUIET = 1800.0             # 안 끝난 서브에이전트가 이만큼 기록이 없으면 '실행 중'으로 안 센다 (끝 표시 없이 멈춘 것)
USAGE_EVERY = 10.0              # 비용·맥락·만진 파일 읽기 간격 (늘어난 끝만, usage.py)
IDLE_CACHE = 3600.0             # 이만큼 쉬면 캐시가 사라진 것으로 본다 (메인 대화 1시간 TTL — multi-session sessions.md 4)
IDLE_BIG_CTX = 100_000          # 그때 다시 쓸 맥락이 이 이상이면 화면에 알림
TERM_FRESH = 1800.0             # 스킬을 부르고 아직 아무도 안 띄웠어도 이 동안은 진행 중 ('새 작업' 직후 task 와 같은 대접)

SCHEMA = """
create table if not exists monitor_session (name text primary key, session_id text not null, cwd text, seen_at real);
create table if not exists launch_pending (bg_id text primary key, name text not null, prompt text, model text, mode text,
  created_at real not null, session_id text, claimed_task text, claimed_at real, dismissed integer not null default 0);
create table if not exists hub_delivery (at real not null, task text, item text, bg_id text, action text not null,
  ok integer not null, reason text, screen text);
create table if not exists hub_wait_done (session_id text primary key, sig text not null, at real not null);
create table if not exists item_no (code text not null, key text not null, n integer not null, at real not null, primary key (code, key));
create table if not exists item_mark (key text primary key, state text not null, at real not null);
create table if not exists bundle_seen (bundle text primary key, at real not null, cost real);
create table if not exists bundle_def (name text primary key, created_at real not null);
create table if not exists session_bundle (key text primary key, bundle text not null, at real not null);
create table if not exists bundle_hidden (name text primary key, at real not null);
create table if not exists bundle_alias (old text primary key, name text not null, at real not null);
"""
UNSORTED = "\x00u"              # 사람이 '프로젝트 미정'으로 못 박은 세션 (프로젝트 삭제 때) — 규칙(첫 말·지난 task)보다 앞선다
ROLLOVER_CTX = 300_000          # 넘기기 제안 ① 일하는 중 맥락 (docs/design/structure.md §3.2) — 12-20 15만→30만: 따뜻한 동안엔 캐시 읽기가 싸 15만에서 넘기면 관리 세션 기록 셋 중 둘이 오히려 비쌈
ROLLOVER_WAIT_CTX = 250_000     # 사람 답을 기다리러 멈추기 직전 (handoff --waiting) — 넘겨도 새 세션(인계 읽고 약 11만)이 같이 식어 시작+다시 쓰기 ≈ 22만분을 내므로 그 위. 12-20 15만이던 때 h2→h3→h4 를 52분에 세 번 넘김
ROLLOVER_IDLE_CTX = 100_000     # 넘기기 제안 ③ 식기 전 — 이 맥락 이상이 ROLLOVER_IDLE 넘게 쉼
ROLLOVER_IDLE = 2700.0
NOTES_MAX = 30                  # 화면에 보내는 알림·진행함 수
RECENT_KINDS = ("message", "spawn", "cleanup")   # 묶음 '그동안' 줄에 싣는 사건 — 도구 호출·상태 변화는 뺌
RECENT_N = 8
TALK_TICKS = 60                 # 세션마다 교신 총보 줄에 싣는 메시지 수 상한
PENDING_PROMPT = 160            # 화면에 보내는 첫 지시 길이
END_REASON = 160                # 끝난 bg 의 까닭 길이


def is_blocking(w: dict) -> bool:
    """기다림 하나가 막힘인가 — 승인·답 대기 세션은 막힘, task 안건은 줄의 막힘 표시대로. 세션 글 끝의 정할 것·질문(ask)은 대화의 보통 흐름이라
    막힘으로 세지 않는다 (12-19 첫 캡처: 셋 다 막힘으로 세자 정할 것 11 중 7이 빨강 — 빨강이 신호를 잃음)."""
    return w["type"] == "session" or (w["type"] == "agenda" and (bool(w["item"]["blocking"]) or bool(w.get("undelivered"))))


def _wait_sig(row: dict, job: dict) -> str | None:
    """기다리는 것 하나의 표 — 무엇을 기다리나 + 상태 파일 요약. 기다리지 않으면 None. '완료'로 내린 것과 같은 기다림인지 댄다."""
    wf = row.get("waitingFor")
    return f"{wf}\n{first_line(job.get('detail') or row.get('detail') or '', 200)}" if wf else None


@dataclass
class Launch:
    """'새 작업'으로 task 없이 띄운 bg 세션. task 파일의 `소통용:` 이 이 세션을 가리키면 그 task 로 옮겨 간다(claimed).
    잇는 열쇠는 bg id — 이름은 제목이 붙거나 재개하면 바뀔 수 있어서 (multi-session 함정) 띄운 이름·지금 이름·세션 id 를 다 대 본다."""
    bg_id: str
    name: str                       # 띄운 이름 (-n)
    prompt: str | None
    model: str | None
    mode: str | None
    created_at: float
    session_id: str | None = None
    claimed_task: str | None = None
    bundle: str | None = None       # '새 작업' 때 고른 묶음 이름 — 그 세션과, 그 세션이 만든 task(묶음: 이 없을 때)가 든다
    cur_name: str | None = None     # agents 의 지금 이름
    state: str = "gone"
    row: dict | None = None

    def public(self) -> dict:
        p = self.prompt or ""
        return {"id": self.bg_id, "name": self.cur_name or self.name, "launch_name": self.name,
                "prompt": p[:PENDING_PROMPT] + ("…" if len(p) > PENDING_PROMPT else ""), "model": self.model, "mode": self.mode,
                "created_at": self.created_at, "state": self.state, "session_id": self.session_id, "bundle": self.bundle,
                "attach": {"ok": self.row is not None and self.state != "gone", "id": self.bg_id,
                           "why": None if self.row is not None else "gone"}}

_ids = itertools.count(1)


def claude_agents() -> list[dict]:
    """살아 있는 세션 목록 (`claude agents --json`, 2026-12-12 실측 약 0.1초). 실패는 예외로 — 모니터가 agents_ok=False 로 표시.
    실행마다 정책 확인으로 /mnt/c 의 reg.exe 를 띄운다 — 반복해서 부르지 말 것 (Monitor 의 SUPPLEMENT_EVERY 게이트 뒤에서만)."""
    if not shutil.which("claude"):
        raise FileNotFoundError("claude 명령이 없습니다")
    p = subprocess.run(["claude", "agents", "--json"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError(f"종료 코드 {p.returncode}: {p.stderr[-200:]}")
    return json.loads(p.stdout or "[]")


def cli_version() -> str | None:
    try:
        return subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def project_folder(cwd: str) -> str:
    """Claude Code 가 기록 폴더 이름을 만드는 방식: 영숫자·- 밖은 전부 - (2026-12-12 실측: '/', '_', ' ')."""
    return re.sub(r"[^A-Za-z0-9-]", "-", cwd)


def agent_state(row: dict) -> str:
    st = row.get("state")
    # 막 띄워 첫 입력을 기다리는 bg 세션도 state=blocked 로 나온다 — 승인 대기는 status=waiting + waitingFor 가 붙는다 (2026-12-12 실측)
    if st == "blocked" and row.get("status") == "idle" and not row.get("waitingFor"):
        return "idle"
    if st in ("done", "blocked"):
        return st
    return "idle" if row.get("status") == "idle" else "working"


class Tail:
    """jsonl 하나의 꼬리. 덜 쓴 마지막 줄은 다음 번까지 들고 있는다."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.offset = 0
        self.buf = b""
        self.started = False

    def read(self) -> tuple[list[str], bool]:
        """(새 줄들, 처음 읽기였나)."""
        try:
            size = self.path.stat().st_size
        except OSError:
            return [], False
        if self.started and size < self.offset:        # 잘리거나 다른 파일로 바뀜 → 처음부터
            self.started = False
        if not self.started:
            start = max(0, size - BACKFILL_BYTES)
            with open(self.path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
            if start > 0:
                data = data.split(b"\n", 1)[1] if b"\n" in data else b""
            self.offset, self.started = size, True
            lines = data.split(b"\n")
            self.buf = lines.pop()
            lines = lines[-BACKFILL_LINES:]
            first = True
        else:
            if size == self.offset:
                return [], False
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read(size - self.offset)
            self.offset = size
            lines = (self.buf + data).split(b"\n")
            self.buf = lines.pop()
            first = False
        return [ln.decode("utf-8", "replace") for ln in lines if ln.strip()], first


def first_timestamp(path: Path) -> float | None:
    try:
        with open(path, "rb") as f:
            for _ in range(20):
                ln = f.readline()
                if not ln:
                    return None
                try:
                    at = iso(json.loads(ln).get("timestamp"))
                except (json.JSONDecodeError, AttributeError):
                    continue
                if at:
                    return at
    except OSError:
        return None
    return None


def _iso_epoch(v) -> float | None:
    """상태 파일 updatedAt (ISO 문자열 '2026-12-13T10:08:52.900Z' 또는 ms 숫자) → epoch 초."""
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e12 else float(v)
    if isinstance(v, str) and v:
        try:
            from datetime import datetime
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


@dataclass
class Node:
    key: str
    kind: str                           # coordinator | session | subagent
    name: str
    session_id: str
    parent_key: str | None
    state: str = "gone"
    started_at: float | None = None
    last_tool: dict | None = None
    last_text: str | None = None
    summary: dict | None = None
    cost_usd: float | None = None
    unknown_lines: int = 0
    title: str | None = None
    role: str = ""
    agent_type: str | None = None
    model: str | None = None
    last_at: float | None = None
    events: deque = field(default_factory=lambda: deque(maxlen=NODE_EVENTS))
    activity: deque = field(default_factory=lambda: deque(maxlen=ACTIVITY))
    tool_at: deque = field(default_factory=lambda: deque(maxlen=TOOL_TIMES))
    ended_at: float | None = None       # 서브에이전트 끝 / 세션 정리 시각
    state_since: float | None = None    # 지금 state 가 시작된 시각 (처음 본 상태는 기록으로 어림: 아래 _set_state)
    since_guess: bool = False
    seq: int = 0                        # 실시간으로 들어온 활동 수 — 요약기가 "새 사건이 있나" 를 본다
    known_state: bool = False           # 상태를 한 번이라도 정했나 (첫 결정은 state 사건이 아님)
    live_kind: str | None = None        # agents 의 kind (background | interactive), 목록에 없으면 None
    bg_id: str | None = None            # bg 세션의 attach id (8자)
    view_of: str | None = None          # 소통용의 task 보기면 원래 소통용 노드 key (아래 Monitor._view)
    log: deque | None = None            # 소통용만: (Item, 실시간?) — task 보기를 새로 만들 때 다시 거른다
    spawn_match: str = ""               # 서브에이전트만: 설명 + 띄운 Agent 호출 id (소통용 서브에이전트를 task 에 넣을지)
    spawn_tid: str = ""
    effort: str | None = None           # 서브에이전트만: meta.json 의 effort
    report: str | None = None           # 서브에이전트만: 끝 보고 앞부분 (SubagentHandback)
    job_state: str | None = None        # bg 만: 상태 파일의 state (working·blocked·done·stopped·failed)
    end_reason: str | None = None       # bg 만: failed·stopped 의 까닭 (상태 파일 detail, 영어 그대로)
    job_detail: str | None = None       # bg 만: working 일 때 Claude Code 가 쓴 지금 하는 일 (요약 입력용, 화면엔 안 띄움)

    def attach(self) -> dict:
        """터미널 칸이 이 단에 붙을 수 있나. why: subagent | interactive | gone (붙을 수 없는 까닭, 화면이 문장으로 바꿈)."""
        if self.kind == "subagent":
            return {"ok": False, "id": None, "why": "subagent"}
        if self.bg_id and self.state != "gone":
            return {"ok": True, "id": self.bg_id, "why": None}
        return {"ok": False, "id": None, "why": "interactive" if self.live_kind == "interactive" else "gone"}

    def public(self) -> dict:
        return {"key": self.key, "kind": self.kind, "name": self.name, "session_id": self.session_id,
                "parent_key": self.parent_key, "state": self.state, "started_at": self.started_at,
                "last_tool": self.last_tool, "last_text": self.last_text, "summary": self.summary,
                "cost_usd": self.cost_usd, "unknown_lines": self.unknown_lines, "title": self.title, "role": self.role,
                "agent_type": self.agent_type, "model": self.model, "last_at": self.last_at,
                "tool_times": self.tool_times(), "ended_at": self.ended_at, "state_since": self.state_since,
                "effort": self.effort, "report": self.report, "job_state": self.job_state, "end_reason": self.end_reason,
                "attach": self.attach()}

    def tool_times(self) -> list[float]:
        cut = time.time() - TOOL_TIMES_SPAN
        return sorted(t for t in self.tool_at if t >= cut)


@dataclass
class _Sub:
    agent_id: str
    key: str
    tail: Tail
    meta: Path
    meta_mtime: float = 0.0
    finished: bool = False
    pending_end: tuple[float, bool] | None = None


@dataclass
class _Watch:
    session_id: str
    key: str
    path: Path | None
    tail: Tail | None
    subs: dict[str, _Sub] = field(default_factory=dict)
    first_done: bool = False            # 처음 읽기를 끝냄 → 그 뒤에 생긴 서브에이전트는 실시간


@dataclass
class _Term:
    """터미널 묶음 하나 — 그 세션의 스킬 호출 at 부터 다음 호출(until) 전까지 띄운 서브에이전트·bg 세션."""
    session_id: str
    path: Path
    at: float
    until: float | None
    spawns: list[BgSpawn]

    def holds(self, at: float | None) -> bool:
        return at is not None and self.at <= at and (self.until is None or at < self.until)


@dataclass
class _Task:
    info: TaskInfo
    source: str = "file"                # file (task 파일) | terminal (터미널 세션의 스킬 호출 — 보기만)
    term: _Term | None = None
    coord_key: str | None = None
    session_keys: list[str] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    window_start: float | None = None
    events: list[dict] = field(default_factory=list)
    file_events: list[dict] = field(default_factory=list)
    pattern: re.Pattern | None = None   # 이 task 얘기인가 — task 이름·작업 세션 이름 (소통용 활동을 거를 때)

    def mentions(self, text: str) -> bool:
        return bool(self.pattern and text and self.pattern.search(text))


class Monitor:
    def __init__(self, tasks_dir: Path, projects_dir: Path, agents: Callable[[], list[dict]],
                 emit: Callable[[str, dict], None], db: sqlite3.Connection | None = None,
                 db_lock: threading.RLock | None = None, poll: float = 1.0, scanner: SkillScanner | None | bool = True,
                 sessions: Callable[[], SessionScan] | None = None, has_viewers: Callable[[], bool] | None = None,
                 project_roots: list[Path] | None = None) -> None:
        """sessions 가 있으면 목록은 세션 파일에서, agents 는 드문 보충. 없으면(가짜 묶음·시험) agents 가 목록 — agents_every 마다."""
        self.tasks_dir, self.projects_dir = Path(tasks_dir), Path(projects_dir)
        self.sessions_fn, self.has_viewers = sessions, has_viewers
        self.supplement_every = SUPPLEMENT_EVERY
        self.sessions_source = "files" if sessions else "agents"     # 지금 목록을 어디서 만드나
        self.sessions_note = ""                                      # 화면에 한 줄 (세션 파일을 못 쓸 때)
        self.agents_calls = 0                                        # agents 함수를 실제로 부른 횟수 (서버 켠 뒤)
        self.agents_last_at: float | None = None
        self._supp_rows: list[dict] = []
        self._supp_at = 0.0
        self._fallback_rows = False                                  # 형식이 깨져 넘어간 뒤 agents 로 목록을 받았나
        self.jobs: dict[str, dict] = {}                              # 세션 id → bg 상태 파일 (session_files.jobs)
        # 터미널 묶음 훑기 — True 면 projects_dir 를 훑는다, False/None 이면 끔
        self.scanner = SkillScanner(self.projects_dir) if scanner is True else (scanner or None)
        self.scan_every = SCAN_EVERY
        self._scan_at = 0.0
        self.tasks_every = TASKS_EVERY
        self._tasks_at = 0.0
        self._scan_lock = threading.Lock()
        self._term_snapshot: list = []
        self.scan_error = ""
        self.agents_fn, self.emit, self.poll = agents, emit, poll
        self.db, self.db_lock = db, db_lock or threading.RLock()
        # 사람이 '완료'로 내린 기다림 (세션 id → 그때 기다리던 내용). 그 세션이 기다림에서 벗어나면 지운다 — 새로 기다리면 다시 올라온다
        self.wait_done: dict[str, str] = {}
        self.item_nos: dict[tuple[str, str], int] = {}     # (묶음 코드, 항목 키) → 번호 — 화면이 붙임 (세션이 세지 않음)
        self.item_marks: dict[str, str] = {}               # 항목 키 → done(완료로 내림) | ack(알림 확인)
        self.seen: dict[str, dict] = {}                    # 묶음 키 → {at, cost} 사람이 마지막으로 본 때
        self.assign: dict[str, str] = {}                   # 세션 id(또는 'bg:<id>') → 사람이 넣은 묶음 이름 ('안 묶임'에서 한 번 눌러)
        self.bundle_defs: dict[str, float] = {}            # 사람이 만든 묶음 이름 → 만든 시각 (세션·task 가 아직 없어도 보이게)
        self.bundle_hidden: dict[str, float] = {}          # 사람이 지운 묶음(프로젝트) 이름 → 지운 시각. 다시 살아 있는 세션·진행 중 task 가 붙으면 풀린다
        self.bundle_alias: dict[str, str] = {}             # 옛 프로젝트 이름 → 지금 이름 (이름 바꾸기). task 파일·세션이 옛 이름을 써도 canon 이 지금 이름으로
        self._tb: dict[str, str] = {}                      # task 이름 → 묶음 이름 (hub 마다 다시 셈)
        if self.db is not None:
            with self.db_lock:
                self.db.executescript(SCHEMA)
                if "bundle" not in {r[1] for r in self.db.execute("pragma table_info(launch_pending)").fetchall()}:
                    self.db.execute("alter table launch_pending add column bundle text")
                self.assign = dict(self.db.execute("select key, bundle from session_bundle").fetchall())
                self.bundle_defs = dict(self.db.execute("select name, created_at from bundle_def").fetchall())
                self.bundle_hidden = dict(self.db.execute("select name, at from bundle_hidden").fetchall())
                self.bundle_alias = dict(self.db.execute("select old, name from bundle_alias").fetchall())
                self.wait_done = dict(self.db.execute("select session_id, sig from hub_wait_done").fetchall())
                self.item_nos = {(c, k): n for c, k, n in self.db.execute("select code, key, n from item_no").fetchall()}
                self.item_marks = dict(self.db.execute("select key, state from item_mark").fetchall())
                self.seen = {b: {"at": at, "cost": c} for b, at, c in self.db.execute("select bundle, at, cost from bundle_seen").fetchall()}
        self.lock = threading.RLock()
        self.tasks: dict[str, _Task] = {}
        self.nodes: dict[str, Node] = {}
        self.watches: dict[str, _Watch] = {}           # session_id → 꼬리
        self.tool_parent: dict[str, str] = {}          # Agent tool_use id → 띄운 노드 key
        self.tool_match: dict[str, str] = {}           # Agent tool_use id → 그 호출의 글 (설명·지시)
        self.views: dict[str, Node] = {}               # 소통용의 task 보기 key → 노드
        self.agent_ids: set[str] = set()
        self.agents_rows: list[dict] = []
        self.agents_ok: bool | None = None
        self.agents_error = ""
        self._agents_at = 0.0
        self._recorded: dict[str, tuple[str, str | None]] = {}   # monitor_session 에 이미 쓴 (세션 id, cwd)
        self.agents_every = AGENTS_EVERY
        self._glob_cache: dict[str, Path | None] = {}
        self._last_rows: dict[str, dict] = {}
        self._last_nodes: dict[tuple[str, str], dict] = {}
        self._last_event_ids: dict[str, set[int]] = {}
        self._realtime_ids: set[int] = set()
        self.ticks = 0
        self.launches: dict[str, Launch] = {}          # bg id → '새 작업' 세션 (옮겨 간 것 포함 — 이름이 바뀐 소통용을 id 로 찾게)
        self._last_pending: list[dict] | None = None
        if self.db is not None:
            with self.db_lock:
                rows = self.db.execute("select bg_id, name, prompt, model, mode, created_at, session_id, claimed_task, bundle "
                                       "from launch_pending where dismissed=0").fetchall()
            for r in rows:
                self.launches[r[0]] = Launch(*r)
        self.summary_loader: Callable[[str], dict | None] | None = None
        self.labels: dict[str, dict] = {}              # task 이름 → {title, text, model} (요약기가 채움, 화면용 이름표)
        # 세션마다 비용·맥락·만진 파일 (usage.py) — 프로젝트 = 만진 파일이 가장 많은 곳. 뿌리 기본값 = task 폴더의 부모와 그 부모
        self.project_roots = [Path(r) for r in project_roots] if project_roots else [self.tasks_dir.parent, self.tasks_dir.parent.parent]
        self.usage = UsageBook(self.project_roots)
        self.usage_lock = threading.Lock()
        self.usage_every = USAGE_EVERY
        self._usage_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ── 돌리기 ────────────────────────────────────────────
    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="askp-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — 읽기 한 번 실패로 모니터가 죽지 않게 (다음 tick 에 다시)
                self.agents_error = f"모니터 tick 실패: {type(e).__name__}: {e}"
            self._stop.wait(self.poll)

    def _scan_terms(self) -> None:
        """스킬 호출 훑기 — 모니터 lock 밖에서 (처음 한 번은 몇 초 걸릴 수 있어 API 를 막지 않게). poke 와 겹치면 한쪽만."""
        if self.scanner is None or time.time() - self._scan_at < self.scan_every or not self._scan_lock.acquire(blocking=False):
            return
        try:
            self._scan_at = time.time()
            self.scanner.scan()
            self._term_snapshot = self.scanner.sessions()
            self.scan_error = ""
        except Exception as e:  # noqa: BLE001 — 훑기 실패로 task 모니터가 멈추지 않게
            self.scan_error = f"터미널 세션 훑기 실패: {type(e).__name__}: {e}"
        finally:
            self._scan_lock.release()

    def tick(self) -> None:
        self._scan_terms()
        with self.lock:
            if time.time() - self._tasks_at >= self.tasks_every:
                self._tasks_at = time.time()
                self._scan_tasks()
            if self.tasks or self._waiting() or self._term_snapshot:
                if self.sessions_fn is not None:
                    self._refresh_sessions()
                elif time.time() - self._agents_at >= self.agents_every:
                    self._refresh_agents()
            self._link()
            self._claim()
            self._read_all()
            self._settle_guesses()
            self._sync_views()
            for t in self.tasks.values():
                self._rebuild_events(t)
            out = self._diff()
            self.ticks += 1
        for name, data in out:
            self.emit(name, data)
        if time.time() - self._usage_at >= self.usage_every:
            self._usage_at = time.time()
            self._refresh_usage()

    def _refresh_usage(self) -> None:
        """살아 있는 세션 + task 의 세션(끝난 작업 세션 포함 — 묶음 비용)의 기록 끝을 읽는다. 큰 기록의 첫 읽기가 길 수 있어 큰 잠금 밖에서."""
        with self.lock:
            want: dict[str, tuple[str | None, Path | None]] = {}
            for r in self.agents_rows:
                if r.get("sessionId"):
                    w = self.watches.get(r["sessionId"])
                    want[r["sessionId"]] = (r.get("cwd"), w.path if w else None)
            for t in self.tasks.values():
                for k in ([t.coord_key] if t.coord_key else []) + t.session_keys:
                    n = self.nodes.get(k)
                    if n is not None and n.session_id and n.session_id not in want:
                        w = self.watches.get(n.session_id)
                        want[n.session_id] = (None, w.path if w else None)
            paths = {sid: p or self._find_file(sid, cwd) for sid, (cwd, p) in want.items()}
        for sid, p in paths.items():
            with self.usage_lock:
                self.usage.update(sid, p)
        with self.usage_lock:
            self.usage.forget(set(paths))

    def _usage_of(self, sid: str | None, cwd: str | None, now: float) -> dict:
        """세션 하나의 비용·맥락·쉼·프로젝트(만진 파일, 없으면 연 폴더)·선택지 질문. usage_lock 안에서 부른다."""
        u = self.usage.get(sid)
        d = u.public(now) if u else {"cost": None, "ctx": None, "model": None, "last_at": None, "idle": None,
                                     "project": None, "project_share": 0.0, "question": None,
                                     "pending_tools": [], "first_ref": None}
        d["project_by"] = "files" if d["project"] else "cwd"
        if not d["project"]:
            d["project"] = cwd_project(cwd, self.project_roots)
        d["idle_big"] = bool(d["idle"] is not None and d["idle"] >= IDLE_CACHE and (d["ctx"] or 0) >= IDLE_BIG_CTX)
        return d

    # ── task 파일 ─────────────────────────────────────────
    def _scan_tasks(self) -> None:
        seen = set()
        for p in sorted(self.tasks_dir.glob("*.md")) if self.tasks_dir.is_dir() else []:
            seen.add(p.stem)
            t = self.tasks.get(p.stem)
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if t and t.info.mtime == mtime:
                continue
            try:
                info = parse_task(p)
            except (OSError, UnicodeDecodeError):
                continue
            if t and t.source == "file":
                t.info = info
            else:
                self.tasks[p.stem] = _Task(info)
        for gone in {n for n, t in self.tasks.items() if t.source == "file"} - seen:
            del self.tasks[gone]

    # ── 살아 있는 세션 ────────────────────────────────────
    def _call_agents(self) -> list[dict] | None:
        """agents 함수를 한 번 부른다 (부른 시각·횟수를 센다). 실패면 None + agents_ok=False."""
        self._agents_at = self.agents_last_at = time.time()
        self.agents_calls += 1
        try:
            rows = self.agents_fn()
            if not isinstance(rows, list):
                raise ValueError("목록이 아님")
        except Exception as e:  # noqa: BLE001 — claude 가 없거나 출력이 깨져도 기록 읽기는 계속
            self.agents_ok, self.agents_error = False, f"claude agents --json 실패: {type(e).__name__}: {e}"
            return None
        return [r for r in rows if isinstance(r, dict) and r.get("sessionId")]

    def _refresh_agents(self) -> None:
        rows = self._call_agents()
        if rows is not None:
            self.agents_ok, self.agents_error = True, ""
            self._set_rows(rows)

    def _refresh_sessions(self) -> None:
        """세션 파일로 목록을 만든다 (매 tick). agents 는 게이트를 지날 때만: 화면이 있고 + SUPPLEMENT_EVERY 가 지났고 +
        (파일이 멀쩡하면) 백그라운드 세션이 있을 때."""
        if hasattr(self.sessions_fn, "keep_ids"):
            self.sessions_fn.keep_ids = self.keep_ids()
        try:
            scan = self.sessions_fn()
        except Exception as e:  # noqa: BLE001 — 읽기가 터지면 형식이 다를 때와 같이 agents 로 넘어간다
            scan = SessionScan([], ok=False, problem=f"세션 파일 읽기 실패: {type(e).__name__}: {e}")
        now = time.time()
        due = now - self._agents_at >= self.supplement_every and (self.has_viewers is None or self.has_viewers())
        self.jobs = scan.jobs
        if scan.ok:
            self.sessions_source, self.sessions_note = "files", ""
            self._fallback_rows = False
            # 보충은 bg 상태 파일을 못 읽은 세션이 있을 때만 — 상태는 그 파일에 있다 (예전엔 bg 가 있기만 하면 60초마다 claude 실행)
            if due and scan.no_state:
                rows = self._call_agents()
                if rows is not None:
                    self._supp_rows, self._supp_at = rows, now
            self.agents_ok, self.agents_error = True, ""
            self._set_rows(self._merge(scan.rows, now))
            return
        self.sessions_source = "agents"
        self.sessions_note = (f"세션 파일을 못 읽어 `claude agents` 로 {int(self.supplement_every)}초마다(화면이 열려 있을 때만) "
                              f"봅니다 — {scan.problem}")
        if due:
            rows = self._call_agents()
            if rows is not None:
                self.agents_ok, self.agents_error = True, ""
                self._set_rows(rows)
                self._fallback_rows = True
        elif not self._fallback_rows:
            # 아직 agents 를 한 번도 못 부름(화면 없음) — 빈 목록으로 상태를 정하면 전부 '정리됨'이 됐다가 첫 호출에 '정리됨 → 일하는 중'
            # 같은 가짜 상태 사건이 생긴다 (12-13 캡처에서 발견). 목록을 모르는 것으로 두어 상태를 건드리지 않는다.
            self.agents_ok, self.agents_error = False, "세션 목록 아직 없음 (화면이 열리면 claude agents 로 읽음)"

    def _merge(self, rows: list[dict], now: float) -> list[dict]:
        """파일 목록 + 최근 보충(agents) 결과. 파일에서 못 읽은 bg 상태만 채운다 — 살아 있음·이름·상태는 파일이 더 새것이라 파일 쪽."""
        if not self._supp_rows or now - self._supp_at > 2 * self.supplement_every:
            return rows
        supp = {r["sessionId"]: r for r in self._supp_rows}
        out = []
        for r in rows:
            s = supp.get(r["sessionId"])
            if s and r.get("kind") == "background" and "state" not in r and s.get("state"):
                r = {**r, "state": s["state"]}
            out.append(r)
        return out

    def _set_rows(self, rows: list[dict]) -> None:
        self.agents_rows = rows
        if self.db is not None:
            # 바뀐 줄만 쓴다 — 매번 전부 쓰면 줄마다 커밋(fsync)이라 agents 한 번에 88ms, tick 이 그만큼 늘어 짧은 상태(working 0.15초)를
            # 못 보고 지나쳤다 (12-13 측정: 가짜 묶음 12줄, 시험 test_live_events_over_sse 6회 중 2회 실패)
            changed = [r for r in self.agents_rows if r.get("name")
                       and self._recorded.get(r["name"]) != (r["sessionId"], r.get("cwd"))]
            with self.db_lock:
                for r in changed:
                    self._recorded[r["name"]] = (r["sessionId"], r.get("cwd"))
                    self.db.execute("insert into monitor_session values (?,?,?,?) on conflict(name) do update set "
                                        "session_id=excluded.session_id, cwd=excluded.cwd, seen_at=excluded.seen_at",
                                        (r["name"], r["sessionId"], r.get("cwd"), time.time()))

    def _row_by(self, key: str, value) -> dict | None:
        for r in self.agents_rows:
            if key == "id8" and (r.get("id") == value or r["sessionId"].startswith(value)):
                return r
            if key != "id8" and r.get(key) == value:
                return r
        return None

    def _recall(self, name: str) -> tuple[str, str | None] | None:
        if self.db is None:
            return None
        with self.db_lock:
            row = self.db.execute("select session_id, cwd from monitor_session where name=?", (name,)).fetchone()
        return (row[0], row[1]) if row else None

    def _find_file(self, prefix: str, cwd: str | None) -> Path | None:
        if cwd:
            folder = self.projects_dir / project_folder(cwd)
            hits = sorted(folder.glob(f"{prefix}*.jsonl")) if folder.is_dir() else []
            if hits:
                return hits[0]
        if prefix in self._glob_cache and self._glob_cache[prefix] is not None:
            return self._glob_cache[prefix]
        hits = sorted(self.projects_dir.glob(f"*/{prefix}*.jsonl")) if self.projects_dir.is_dir() else []
        self._glob_cache[prefix] = hits[0] if hits else None
        return self._glob_cache[prefix]

    def _ensure_node(self, sid: str | None, name: str, kind: str, parent: str | None, role: str) -> Node:
        key = f"s:{sid}" if sid else f"n:{name}"
        n = self.nodes.get(key)
        if n is None:
            n = Node(key, kind, name, sid or "", parent)
            if self.summary_loader:
                n.summary = self.summary_loader(key)
            self.nodes[key] = n
        n.kind, n.name, n.parent_key, n.role = kind, name, parent, role or n.role
        return n

    def _set_state(self, n: Node, state: str, at: float | None = None) -> None:
        if n.known_state and n.state != state:
            now = at or time.time()
            n.events.append(self._event(now, "state", n.name, "", f"{n.state} → {state}", realtime=True))
            n.state_since = now
        elif not n.known_state:
            n.since_guess = True        # 기록을 읽은 뒤 _settle_guesses 에서 정한다
        n.state, n.known_state = state, True

    def _settle_guesses(self) -> None:
        """처음 본 상태의 시작은 모른다 → 일하는 중이면 시작 시각, 멈춘 상태면 마지막 기록 시각(정리됐으면 정리 시각)으로 어림."""
        for n in self.nodes.values():
            if n.since_guess:
                n.since_guess = False
                n.state_since = n.started_at if n.state == "working" else (n.ended_at or n.last_at or n.started_at)

    def keep_ids(self, now: float | None = None) -> set[str]:
        """끝났어도(done) 목록에 둘 bg id — task 파일의 관리 세션 전부 + 최근 7일 안에 고친 task 파일에서 띄우고 정리하지 않은 작업 세션.
        done 이 되면 프로세스가 내려가 예약(--to)·말하기·T 로 못 깨웠다 (12-20 stock-daily: 작업 세션 stock-daily-report, 관리_세션-h5).
        attach 하면 대화 그대로 다시 뜬다. 정리(cleanup) 줄이 있거나 오래된 task 의 세션은 넣지 않는다 — 끝난 일꾼이 목록에 쌓이지 않게."""
        now = now or time.time()
        out: set[str] = set()
        for t in self.tasks.values():
            if t.source != "file":
                continue
            i = self.coord_id(t.info)
            if i:
                out.add(i)
            if now - (t.info.mtime or 0) > 7 * 86400:
                continue
            last: dict[str, str] = {}
            for sl in t.info.sessions:
                last[sl.id8] = sl.action
            out |= {i for i, act in last.items() if act == "spawn"}
        return out

    def _coord_latest(self, now: float) -> dict[str, float]:
        """관리 세션 bg id → 그 세션이 관리하는 task 파일 중 가장 최근 수정 시각 (tick 마다 한 번 셈)."""
        if getattr(self, "_cl_at", None) != now:
            m: dict[str, float] = {}
            for x in self.tasks.values():
                if x.source == "file":
                    i = self.coord_id(x.info)
                    if i:
                        m[i] = max(m.get(i, 0.0), x.info.mtime or 0.0)
            self._cl_at, self._cl = now, m
        return self._cl

    def coord_id(self, info) -> str | None:
        """task 파일 관리 세션의 bg id — 적힌 id, 없으면 그 이름의 bg job 중 가장 최근 것 (이름이 겹쳐도 지난 세션을 잡지 않게).
        세션은 id 로 알아본다: 이름은 프로젝트끼리 겹치고(12-20 관리_세션-h5 둘), 프로세스는 턴이 끝나면 사라진다."""
        if not info.coordinator:
            return None
        if info.coordinator_id:
            return info.coordinator_id
        js = [j for j in self.jobs.values() if j.get("name") == info.coordinator]
        return max(js, key=lambda j: str(j.get("updated_at") or ""))["id"] if js else None

    def _row_for_name(self, name: str) -> dict | None:
        """소통용 이름 → agents 줄. 이름이 바뀐 세션도 찾는다: 예전에 본 그 이름의 세션 id, 또는 그 이름으로 띄운 '새 작업'의 bg id."""
        row = self._row_by("name", name)
        if row is None:
            rec = self._recall(name)
            row = self._row_by("sessionId", rec[0]) if rec else None
        if row is None:
            bid = next((L.bg_id for L in self.launches.values() if L.name == name), None)
            row = self._row_by("id", bid) if bid else None
        return row

    def _member(self, t: _Task, name: str, id8: str | None, kind: str, parent: str | None) -> Node:
        row = self._row_by("id8", id8) if id8 else self._row_for_name(name)
        sid, cwd = (row["sessionId"], row.get("cwd")) if row else (None, None)
        path = None
        if sid:
            path = self._find_file(sid, cwd)
        elif id8:
            path = self._find_file(id8, None)
            sid = path.stem if path else None
        else:
            rec = self._recall(name)
            if rec:
                sid = rec[0]
                path = self._find_file(sid, rec[1])
        n = self._ensure_node(sid, name, kind, parent, t.info.role_of(name) if kind == "session" else "소통용")
        if row:
            n.started_at = (row.get("startedAt") or 0) / 1000 or n.started_at
        if self.agents_ok is not False:          # agents 를 못 읽으면 상태는 그대로 둔다
            self._set_state(n, agent_state(row) if row else "gone")
            n.live_kind = row.get("kind") if row else None
            bid = row.get("id") if row and row.get("kind") == "background" else None
            n.bg_id = bid if isinstance(bid, str) and len(bid) == 8 else None
        self._apply_job(n)
        if sid and sid not in self.watches:
            self.watches[sid] = _Watch(sid, n.key, path, Tail(path) if path else None)
        elif sid and self.watches[sid].path is None and path:
            w = self.watches[sid]
            w.path, w.tail = path, Tail(path)
        return n

    def _apply_job(self, n: Node) -> None:
        """bg 상태 파일에서: 끝난 까닭(failed·stopped 의 detail, 영어 그대로 — C: 끊김 같은 일이 화면에서 바로 보이게),
        지금 하는 일(working 의 detail — 화면엔 안 띄우고 요약 입력으로만), 맡은 일 칸이 비었으면 첫 지시(intent) 첫 줄."""
        j = self.jobs.get(n.session_id) if n.session_id else None
        n.job_state = j["state"] if j else None
        detail = (j or {}).get("detail") or ""
        n.end_reason = first_line(detail, END_REASON) if j and j["state"] in ("failed", "stopped") and detail != j["state"] else None
        n.job_detail = first_line(detail, 200) if j and j["state"] == "working" and detail else None
        if j and not n.role and j.get("intent"):
            n.role = first_line(j["intent"], 80)

    def _link(self) -> None:
        for t in [t for t in self.tasks.values() if t.source == "file"]:
            info = t.info
            coord = self._member(t, info.coordinator, self.coord_id(info), "coordinator", None) if info.coordinator else None
            t.coord_key = coord.key if coord else None
            t.session_keys = []
            for name, id8 in info.members().items():
                if info.coordinator and name == info.coordinator:
                    continue
                n = self._member(t, name, id8, "session", t.coord_key)
                n.ended_at = next((s.at for s in reversed(info.sessions) if s.name == name and s.action == "cleanup"), None) \
                    if name in info.cleaned() else None
                if n.started_at is None:
                    n.started_at = next((s.at for s in info.sessions if s.name == name and s.action == "spawn"), None)
                t.session_keys.append(n.key)
            t.names = set(info.members()) | ({info.coordinator} if info.coordinator else set())
            toks = sorted({info.name, *(m for m in info.members() if m != info.coordinator)}, key=len, reverse=True)
            pat = re.compile(r"(?<![0-9A-Za-z가-힣_])(?:" + "|".join(map(re.escape, toks)) + r")(?![0-9A-Za-z가-힣_])")
            if t.pattern is None or t.pattern.pattern != pat.pattern:
                t.pattern = pat
                self.views.pop(f"{t.coord_key}@{info.name}", None)      # 거르는 말이 바뀜 → 보기를 다시 만든다
            if coord:
                self._view(t, coord)
            spawns = [s.at for s in info.sessions if s.action == "spawn"]
            t.window_start = (min(spawns) - WINDOW_PAD) if spawns else None
            fe = []
            for s in info.sessions:
                kind = "spawn" if s.action == "spawn" else "cleanup"
                text = (s.role or "띄움") if kind == "spawn" else "정리"
                fe.append({"id": _stable_id(info.name, s), "at": s.at, "task": info.name, "kind": kind,
                           "from": info.coordinator or "", "to": s.name, "text": text})
            t.file_events = fe
        self._sync_terms()

    # ── 터미널 묶음 (보기만) ───────────────────────────────
    def _sync_terms(self) -> None:
        """스킬 호출마다 터미널 묶음 task 를 만들고 없앤다. 그 세션이 task 의 소통용이 되면(나중에 task 파일을 씀) 그 task 쪽으로 옮겨 가
        여기선 뺀다 — 두 번 나오지 않게. bg 세션(agents kind=background)·'새 작업'으로 띄운 세션도 터미널 세션이 아니라 뺀다."""
        files = [t for t in self.tasks.values() if t.source == "file"]
        taken = {self.nodes[k].session_id for t in files for k in ([t.coord_key] if t.coord_key else []) + t.session_keys
                 if k in self.nodes and self.nodes[k].session_id}
        taken |= {L.session_id for L in self.launches.values() if L.session_id}
        want: dict[str, tuple] = {}
        for sid, path, calls, spawns, first in self._term_snapshot:
            row = self._row_by("sessionId", sid)
            if sid in taken or (row and row.get("kind") == "background"):
                continue
            for i, c in enumerate(calls):
                until = calls[i + 1].at if i + 1 < len(calls) else None
                name = f"{TERM_PREFIX}{sid[:8]}-{i + 1}"
                if name in self.tasks and self.tasks[name].source == "file":
                    continue
                want[name] = (sid, path, c, until, [s for s in spawns if s.at >= c.at and (until is None or s.at < until)], first)
        for name in [n for n, t in self.tasks.items() if t.source == "terminal" and n not in want]:
            del self.tasks[name]
        for name, (sid, path, c, until, spawns, first) in want.items():
            src = c.args.strip() or first
            title = first_line(src, 160) or "터미널에서 연 세션"
            # 목표 줄은 제목이 잘렸을 때만 (한 줄짜리 args 면 제목과 같은 글이 task 머리에 두 번 나왔다)
            goal = src.strip() if src.strip() != title else ""
            t = self.tasks.get(name)
            if t is None or t.info.title != title:
                t = self.tasks[name] = _Task(TaskInfo(name, title, goal, None, path="", mtime=c.at), source="terminal")
            t.term = _Term(sid, path, c.at, until, spawns)
            self._link_term(t)

    def _link_term(self, t: _Task) -> None:
        tm = t.term
        row = self._row_by("sessionId", tm.session_id)
        old = self.nodes.get(f"s:{tm.session_id}")
        name = (row.get("name") if row else None) or (old.title if old and old.title else None) or f"터미널 세션 {tm.session_id[:8]}"
        n = self._ensure_node(tm.session_id, name, "terminal", None, "터미널에서 연 세션")
        if row:
            n.started_at = (row.get("startedAt") or 0) / 1000 or n.started_at
        if self.agents_ok is not False:
            self._set_state(n, agent_state(row) if row else "gone")
            n.live_kind = row.get("kind") if row else None
        n.bg_id = None                       # 대화형 세션 — 붙을 수 없다 (붙기 검사도 터미널 묶음은 안 봄)
        if tm.session_id not in self.watches:
            self.watches[tm.session_id] = _Watch(tm.session_id, n.key, tm.path, Tail(tm.path))
        t.coord_key, t.session_keys = None, [n.key]
        for s in tm.spawns:                  # 그 세션이 Bash 로 직접 띄운 bg 세션 (이름으로 이음)
            m = self._member(t, s.name, None, "session", n.key)
            m.role = m.role or "bg 세션"
            if m.started_at is None:
                m.started_at = s.at
            if m.key not in t.session_keys:
                t.session_keys.append(m.key)
        t.names, t.pattern, t.window_start, t.file_events = set(), None, None, []

    # ── 소통용의 task 보기 ────────────────────────────────
    # 소통용 하나가 task 여러 개를 맡으면(진짜 기록: 12개) 그 세션의 도구 시각·한 줄 요약·마지막 글이 모든 task 에 똑같이 찍혔다 (askp5 결함 1).
    # task 마다 "그 task 이름이나 그 task 작업 세션 이름을 언급한 활동"만 담은 보기 노드를 따로 두고, 총보·개요·요약은 그 보기를 쓴다.
    def _view(self, t: _Task, coord: Node) -> Node:
        key = f"{coord.key}@{t.info.name}"
        v = self.views.get(key)
        if v is None:
            v = Node(key, "coordinator", coord.name, coord.session_id, None, view_of=coord.key)
            if self.summary_loader:
                v.summary = self.summary_loader(key)
            self.views[key] = v
            for it, _rt in coord.log or ():
                if t.mentions(it.haystack()):
                    self._apply(v, [it], realtime=False)
        v.name, v.role, v.session_id = coord.name, "소통용", coord.session_id
        return v

    def _views_of(self, coord_key: str) -> list[tuple[_Task, Node]]:
        return [(t, self.views[f"{coord_key}@{name}"]) for name, t in self.tasks.items()
                if t.coord_key == coord_key and f"{coord_key}@{name}" in self.views]

    def _sync_views(self) -> None:
        """상태·시작·끝·붙기는 원래 소통용 그대로 (세션 하나의 사실). 비용·제목은 세션 전체 것이라 보기엔 싣지 않는다."""
        live = {f"{t.coord_key}@{name}" for name, t in self.tasks.items() if t.coord_key}
        for key in list(self.views):
            if key not in live:
                del self.views[key]
                continue
            v, c = self.views[key], self.nodes.get(self.views[key].view_of or "")
            if c is None:
                continue
            v.state, v.state_since, v.known_state = c.state, c.state_since, c.known_state
            v.started_at, v.ended_at, v.live_kind, v.bg_id = c.started_at, c.ended_at, c.live_kind, c.bg_id
            v.job_state, v.end_reason = c.job_state, c.end_reason

    def _tree(self, t: _Task) -> list[Node]:
        """화면에 내보내는 나무 — 소통용 자리에 그 task 보기, 소통용 바로 아래 서브에이전트는 보기에 달린다."""
        return [self.views.get(f"{k}@{t.info.name}", self.nodes[k]) if k == t.coord_key else self.nodes[k]
                for k in self._task_keys(t)]

    def _pub(self, t: _Task, n: Node) -> dict:
        p = n.public()
        if t.coord_key and p["parent_key"] == t.coord_key:
            p["parent_key"] = f"{t.coord_key}@{t.info.name}" if f"{t.coord_key}@{t.info.name}" in self.views else t.coord_key
        if t.source != "file" and p["attach"]["ok"]:      # 터미널 묶음은 보기만 — 그 묶음의 bg 세션도 여기서는 안 붙는다
            p["attach"] = {"ok": False, "id": None, "why": "readonly"}
        return p

    # ── 기록 읽기 ─────────────────────────────────────────
    def _event(self, at: float | None, kind: str, frm: str, to: str, text: str, realtime: bool) -> dict:
        ev = {"id": next(_ids), "at": at or time.time(), "kind": kind, "from": frm, "to": to, "text": first_line(text)}
        if realtime:
            self._realtime_ids.add(ev["id"])
        return ev

    def _resolve_to(self, to: str) -> str:
        m = re.match(r"uds:.*/(\d+)\.sock$", to or "")
        if m:
            r = self._row_by("pid", int(m.group(1)))
            return r.get("name") if r and r.get("name") else f"세션 pid {m.group(1)}"
        return to

    def _apply(self, n: Node, items: list[Item], realtime: bool) -> None:
        views = self._views_of(n.key) if n.kind == "coordinator" and not n.view_of else []
        for it in items:
            if it.kind == "unknown":
                n.unknown_lines += 1
                continue
            if n.kind == "coordinator" and not n.view_of and it.kind in ("tool", "text", "event", "bgnote"):
                if n.log is None:
                    n.log = deque(maxlen=COORD_LOG)
                n.log.append((it, realtime))
                for t, v in views:
                    if t.mentions(it.haystack()):
                        self._apply(v, [it], realtime)
            if it.at:
                n.last_at = max(n.last_at or 0, it.at)
            if it.kind == "title":
                n.title = it.brief
            elif it.kind == "cost":
                n.cost_usd = it.cost
            elif it.kind == "tool":
                n.last_tool = {"name": it.name, "brief": it.brief, "at": it.at, "code": it.code}
                if it.at:
                    n.tool_at.append(it.at)
                if it.name in ("Agent", "Task") and it.tool_use_id and not n.view_of:
                    self.tool_parent[it.tool_use_id] = n.key
                    self.tool_match[it.tool_use_id] = it.match or it.brief
                n.activity.append(f"{_hm(it.at)} 도구 {it.name}: {it.brief}")
            elif it.kind == "text":
                n.last_text = first_line(it.brief, 200)
                n.activity.append(f"{_hm(it.at)} 글: {it.brief[:300]}")
            elif it.kind == "event":
                if it.task_id and it.task_id in self.agent_ids:      # 서브에이전트 끝은 meta 로 센다
                    continue
                to = self._resolve_to(it.to)
                n.events.append(self._event(it.at, it.ev_kind, it.frm, to, it.brief, realtime))
                n.activity.append(f"{_hm(it.at)} {it.ev_kind} {it.frm or ''}→{to}: {it.brief[:300]}")
            elif it.kind == "bgnote":           # 사건이 아님 — 요약기가 읽는 활동 줄로만
                n.activity.append(f"{_hm(it.at)} 알림: {it.brief[:300]}")
            elif it.kind == "report":
                n.report = it.brief
                n.activity.append(f"{_hm(it.at)} 끝 보고: {it.brief[:300]}")
            if realtime and it.kind in ("tool", "text", "event"):
                n.seq += 1

    def _read_all(self) -> None:
        wanted = {k for t in self.tasks.values() for k in ([t.coord_key] if t.coord_key else []) + t.session_keys}
        for sid, w in self.watches.items():
            if w.key not in wanted:
                continue
            n = self.nodes[w.key]
            if w.path:                   # 서브에이전트 id 를 먼저 알아 둔다 (그 끝 알림을 따로 세지 않게)
                d = w.path.parent / w.session_id / "subagents"
                if d.is_dir():
                    self.agent_ids.update(p.name[len("agent-"):-len(".meta.json")] for p in d.glob("agent-*.meta.json"))
            if w.tail:
                lines, first = w.tail.read()
                for ln in lines:
                    self._apply(n, parse_line(ln, n.name), realtime=not first)
                if n.started_at is None and w.path:
                    n.started_at = first_timestamp(w.path)
            if w.path:
                self._read_subs(w, n)
            w.first_done = True

    def _read_subs(self, w: _Watch, parent: Node) -> None:
        d = w.path.parent / w.session_id / "subagents"
        if not d.is_dir():
            return
        for meta in sorted(d.glob("agent-*.meta.json")):
            aid = meta.name[len("agent-"):-len(".meta.json")]
            s = w.subs.get(aid)
            try:
                mt = meta.stat().st_mtime
            except OSError:
                continue
            if s is None:
                s = _Sub(aid, f"a:{aid}", Tail(d / f"agent-{aid}.jsonl"), meta)
                w.subs[aid] = s
                self.agent_ids.add(aid)
            if mt != s.meta_mtime:
                s.meta_mtime = mt
                try:
                    m = json.loads(meta.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    m = {}
                n = self.nodes.get(s.key)
                new = n is None
                pkey = self.tool_parent.get(m.get("toolUseId") or "", parent.key)
                if new:
                    n = Node(s.key, "subagent", m.get("description") or aid, w.session_id, pkey)
                    if self.summary_loader:
                        n.summary = self.summary_loader(s.key)
                    n.started_at = first_timestamp(s.tail.path) or mt
                    self.nodes[s.key] = n
                    n.events.append(self._event(n.started_at, "subagent_start", parent.name, n.name,
                                                f"{m.get('agentType') or '서브에이전트'} · {m.get('model') or ''}".strip(" ·"),
                                                realtime=w.first_done))
                n.parent_key = pkey
                n.spawn_match, n.spawn_tid = m.get("description") or "", m.get("toolUseId") or ""
                n.name = m.get("description") or n.name
                n.agent_type, n.model, n.effort = m.get("agentType"), m.get("model"), m.get("effort")
                fin = bool(m.get("finished"))
                if fin and not s.finished:
                    s.pending_end = (mt, w.first_done and not new)
                s.finished = fin
            n = self.nodes[s.key]
            lines, first = s.tail.read()
            for ln in lines:
                self._apply(n, parse_line(ln, n.name), realtime=not first)
            if s.pending_end:
                mt, realtime = s.pending_end
                s.pending_end = None        # 처음 볼 때 이미 끝난 것은 마지막 기록 시각을 끝 시각으로
                end = mt if realtime else (n.last_at or mt)
                n.ended_at = end
                n.events.append(self._event(end, "subagent_end", n.name, parent.name, "끝남", realtime=realtime))
            st = "done" if s.finished else ("gone" if parent.state == "gone" else "working")
            if st != n.state or n.state_since is None:
                n.state_since = n.ended_at if st == "done" else (n.started_at if not n.known_state else time.time())
            n.state, n.known_state = st, True

    # ── task 별 모으기 ────────────────────────────────────
    def _task_keys(self, t: _Task) -> list[str]:
        """나무 순서: 소통용 → 작업 세션 → 서브에이전트 (띄운 순)."""
        roots = ([t.coord_key] if t.coord_key else []) + t.session_keys
        keys = list(roots)
        subs = [n for n in self.nodes.values() if n.kind == "subagent"]
        for n in sorted(subs, key=lambda x: x.started_at or 0):
            root, top = self._root(n)
            if t.term is not None and t.session_keys and root == t.session_keys[0]:
                if t.term.holds(top.started_at):
                    keys.append(n.key)  # 터미널 세션의 서브에이전트는 이 스킬 호출 뒤(다음 호출 전)에 띄운 것만
            elif root in t.session_keys:
                keys.append(n.key)
            elif root == t.coord_key and t.window_start is not None and (n.started_at or 0) >= t.window_start \
                    and t.mentions(f"{top.spawn_match} {self.tool_match.get(top.spawn_tid, '')}"):
                keys.append(n.key)      # 소통용 서브에이전트는 이 task 얘기로 띄운 것만 (결함 1과 같은 모양)
        return keys

    def _root(self, n: Node) -> tuple[str, Node]:
        """(맨 위 세션 key, 그 세션 바로 아래 서브에이전트)."""
        seen = 0
        while n.parent_key and n.parent_key in self.nodes and self.nodes[n.parent_key].kind == "subagent" and seen < 20:
            n, seen = self.nodes[n.parent_key], seen + 1
        return n.parent_key or n.key, n

    def _accept(self, t: _Task, n: Node, ev: dict) -> bool:
        if t.term is not None and t.session_keys and n.key == t.session_keys[0]:
            return t.term.holds(ev["at"])   # 터미널 세션 자신의 사건은 이 묶음 시간 안의 것만 (대화 전체가 아님)
        if n.key != t.coord_key:
            return True             # 작업 세션·그 아래 서브에이전트·(창 안의) 소통용 서브에이전트의 사건은 전부
        if ev["kind"] in ("message", "idle") or ev["from"]:
            return ev["from"] in t.names - {n.name} or ev["to"] in t.names - {n.name}
        # 보낸 이 없는 소통용 사건 — 이 task 얘기인 것만 (예전엔 task 창 안이면 다 넣어 시스템 알림이 모든 task 에 찍혔다)
        return t.window_start is not None and ev["at"] >= t.window_start and t.mentions(ev["text"])

    def _rebuild_events(self, t: _Task) -> None:
        evs = list(t.file_events)
        for k in self._task_keys(t):
            n = self.nodes[k]
            evs += [e for e in n.events if self._accept(t, n, e)]
        evs.sort(key=lambda e: (e["at"], e["id"]))
        out: list[dict] = []
        recent: dict[tuple, float] = {}
        for e in evs:
            if e["kind"] == "message":
                dk = (e["from"], e["text"][:100])
                if dk in recent and e["at"] - recent[dk] <= DEDUP_WINDOW:
                    continue
                recent[dk] = e["at"]
            out.append({**e, "task": t.info.name})
        t.events = out[-TASK_EVENTS:]

    def _row(self, t: _Task) -> dict:
        keys = ([t.coord_key] if t.coord_key else []) + t.session_keys
        # 소통용은 그 task 보기 — 원래 노드의 last_at 을 쓰면 소통용이 다른 task 를 하는 동안 끝난 task 가 모두 '최근'이 된다
        roots = [self.views.get(f"{k}@{t.info.name}", self.nodes[k]) if k == t.coord_key else self.nodes[k] for k in keys]
        last = t.events[-1] if t.events else None
        lasts = [n.last_at or 0 for n in roots]
        if t.term is not None and t.term.until is not None and lasts:
            # 다음 스킬 호출이 있는 묶음 — 터미널 세션의 마지막 기록은 대화 전체 것이라 그 호출 시각까지만 (12-13 진짜 기록: 00:19 에 끝난 묶음이 07:45 로)
            lasts[0] = min(lasts[0], t.term.until)
        upd = max([t.info.mtime] + ([last["at"]] if last else []) + lasts)
        lab = self.labels.get(t.info.name)
        fresh = lab is not None and lab.get("title") == t.info.title and lab.get("text")   # 제목이 바뀌면 옛 이름표는 안 씀
        term = self._term_row(t, roots) if t.term is not None else {}
        return {"name": t.info.name, "title": t.info.title, "goal": t.info.goal, "coordinator": t.info.coordinator,
                "source": t.source, "readonly": t.source != "file", **term,
                "label": lab["text"] if fresh else title_label(t.info.title, t.info.name),
                "label_model": lab["model"] if fresh else None,
                "sessions_live": sum(1 for n in roots if n.state in LIVE_STATES),
                "sessions_total": len(roots),
                "working": sum(1 for n in roots if n.state == "working"),
                "blocked": sum(1 for n in roots if n.state == "blocked"),
                "subagents_live": sum(1 for k in self._task_keys(t) if self.nodes[k].kind == "subagent"
                                      and self.nodes[k].state == "working"),
                "last_event": {"at": last["at"], "kind": last["kind"], "text": last["text"], "from": last["from"], "to": last["to"]}
                              if last else None,
                # 최근 교신 — 메시지·띄움·정리만 (도구 호출·상태 변화는 뺀다). 첫 화면 '그동안' 줄 (12-19)
                "recent": [{"at": e["at"], "kind": e["kind"], "from": e["from"], "to": e["to"], "text": e["text"][:140]}
                           for e in [e for e in t.events if e["kind"] in RECENT_KINDS][-RECENT_N:]],
                "parent": t.info.parent, "autonomy": t.info.autonomy, "related": t.info.related,
                "decisions": t.info.decisions[-5:], "decisions_n": len(t.info.decisions),
                # 세션 사슬 — 역할별(소통·작업), 띄운 순. 앞 회차는 끝남으로 접혀 보인다 (§3.2)
                "now": t.info.now(), "policy_n": len(t.info.policy), "checklist_n": sum(len(g["items"]) for g in t.info.checklist),
                "chain": [{"name": n.name, "role": "관리" if k == t.coord_key else "작업",
                           "label": "관리" if k == t.coord_key else (t.info.role_label(n.name) or "작업"), "state": n.state, "sid": n.session_id,
                           "bg": n.bg_id, "started_at": n.started_at, "ended_at": n.ended_at, "last_at": n.last_at,
                           "state_since": n.state_since, "talk": self._talk(t, n.name)}
                          for k, n in zip(keys, roots)],
                "updated_at": upd}

    @staticmethod
    def _talk(t: _Task, name: str) -> dict:
        """이 세션이 묶음 안에서 주고받은 메시지 — 받은 수·보낸 수·마지막 한 줄 (첫 화면 흐름 열이 '누가 누구와 무엇을'에 답하게, 12-19 검토).
        서브에이전트가 보낸 것은 세지 않는다 — 세션끼리의 교신만."""
        got = sent = 0
        last = None
        ticks: list[list] = []                   # 교신 총보 줄 — [시각, "o"|"i"] 최근 TALK_TICKS 개 (화면이 시간 창으로 자름)
        for e in t.events:
            if e["kind"] != "message":
                continue
            if e["to"] == name:
                got += 1
            elif e["from"] == name:
                sent += 1
            else:
                continue
            last = e
            ticks.append([e["at"], "o" if e["from"] == name else "i"])
        if last is None:
            return {"got": 0, "sent": 0, "last": None, "ticks": []}
        out = last["from"] == name
        return {"got": got, "sent": sent, "ticks": ticks[-TALK_TICKS:],
                "last": {"at": last["at"], "dir": "out" if out else "in", "peer": last["to"] if out else last["from"], "text": last["text"][:140]}}

    def _term_row(self, t: _Task, roots: list[Node]) -> dict:
        """터미널 묶음의 진행 판정 — 기존 task 와 같은 규칙: 일꾼(서브에이전트·bg 세션)이 하나라도 살아 있으면 진행 중, 터미널 세션만 남으면 끝남.
        안 끝난 서브에이전트라도 TERM_QUIET 동안 기록이 없으면 일꾼으로 안 센다 (끝 표시 없이 멈춘 것 — 대화형 세션은 agents 로 알 길이 없다)."""
        now = time.time()
        subs = [self.nodes[k] for k in self._task_keys(t) if self.nodes[k].kind == "subagent"]
        quiet = lambda n: (now - (n.last_at or n.started_at or now)) > TERM_QUIET   # noqa: E731
        live_subs = [n for n in subs if n.state == "working" and not quiet(n)]
        bgs = roots[1:]
        live_bg = [n for n in bgs if n.state in LIVE_STATES]
        root = roots[0] if roots else None
        return {"session_id": t.term.session_id, "called_at": t.term.at, "until": t.term.until,
                "workers_live": len(live_subs) + len(live_bg), "workers_total": len(subs) + len(bgs),
                "subagents_total": len(subs), "subagents_working": len(live_subs), "bg_total": len(bgs), "bg_live": len(live_bg),
                "subagents_done": sum(1 for n in subs if n.state == "done"),
                "subagents_quiet": sum(1 for n in subs if n.state == "working" and quiet(n)),
                "quiet_keys": [n.key for n in subs if n.state == "working" and quiet(n)],
                "fresh": bool(root and root.state in LIVE_STATES and not subs and not bgs and now - t.term.at < TERM_FRESH)}

    # ── '새 작업' — task 없이 띄운 소통용 후보 ─────────────────
    def _waiting(self) -> bool:
        return any(L.claimed_task is None for L in self.launches.values())

    def _claim(self) -> None:
        """agents 줄로 '새 작업' 세션의 지금 이름·상태를 맞추고, 어느 task 의 `소통용:` 이 그 세션이면 그 task 로 옮긴다.
        대는 것: 띄운 이름 / 지금 이름 / 그 task 소통용 노드의 세션 id (= 이름이 어떻게 바뀌었든 id 로 이어진 것)."""
        for L in self.launches.values():
            if self.agents_ok is not False:
                row = self._row_by("id", L.bg_id)
                L.row = row
                L.state = agent_state(row) if row else "gone"
                if row:
                    L.cur_name, L.session_id = row.get("name") or L.cur_name, row.get("sessionId") or L.session_id
            if L.claimed_task is not None:
                continue
            for t in self.tasks.values():
                c = t.info.coordinator
                coord = self.nodes.get(t.coord_key) if t.coord_key else None
                if c and (c == L.name or (L.cur_name and c == L.cur_name) or
                          (L.session_id and coord is not None and coord.session_id == L.session_id)):
                    L.claimed_task = t.info.name
                    if self.db is not None:
                        with self.db_lock:
                            self.db.execute("update launch_pending set claimed_task=?, claimed_at=?, session_id=? where bg_id=?",
                                            (L.claimed_task, time.time(), L.session_id, L.bg_id))
                    break

    def _pending_public(self) -> list[dict]:
        return [L.public() for L in sorted(self.launches.values(), key=lambda L: -L.created_at) if L.claimed_task is None]

    def pending(self) -> list[dict]:
        with self.lock:
            return self._pending_public()

    def add_launch(self, bg_id: str, name: str, prompt: str | None, model: str | None, mode: str | None,
                   bundle: str | None = None) -> dict:
        """'새 작업'으로 띄운 직후 — SQLite 에 남겨 재시작 뒤에도 '시작 중'에 보인다. bundle = 고른 묶음 이름 (새 이름이면 만든다)."""
        bundle = self.canon(bundle) if bundle else bundle
        L = Launch(bg_id, name, prompt, model, mode, time.time(), bundle=bundle)
        if bundle:
            self.create_bundle(bundle)
        if self.db is not None:
            with self.db_lock:
                self.db.execute("insert or replace into launch_pending (bg_id, name, prompt, model, mode, created_at, bundle) "
                                "values (?,?,?,?,?,?,?)", (bg_id, name, prompt, model, mode, L.created_at, bundle))
        with self.lock:
            self.launches[bg_id] = L
        return L.public()

    # ── 묶음 — 이름 붙은 주제 (docs/design/structure.md §3.1, 12-19 재정의) ──────
    def canon(self, name: str) -> str:
        """프로젝트 이름의 지금 이름 — 이름을 바꾼 뒤에도 옛 이름(task 파일 '묶음:' 줄, 세션이 고른 이름)이 같은 프로젝트로 간다."""
        for _ in range(16):
            nx = self.bundle_alias.get(name)
            if nx is None or nx == name:
                return name
            name = nx
        return name

    def rename_bundle(self, old: str, new: str) -> dict:
        """프로젝트 이름 바꾸기 (12-19 "나중에 바꿔도 알아서 돌아갈 수 있게"). 화면 쪽 기록(만든 이름·넣은 세션·새 작업·본 때·항목 번호)은
        새 이름으로 옮기고, 옛 이름은 별칭으로 남겨 task 파일·세션이 쓰는 옛 이름도 새 이름으로 읽는다 — task 파일은 고치지 않는다.
        새 이름이 이미 있는 프로젝트면 합친다. 다른 프로젝트의 옛 이름은 쓸 수 없다 (그 옛 이름을 적은 task 가 엉뚱한 곳으로 가니까)."""
        old = self.canon(old)
        h = self.hub()
        if not any(x["key"] == "b:" + old for x in h["bundles"]):
            return {"ok": False, "reason": "그런 프로젝트가 없습니다"}
        if new == old:
            return {"ok": True, "name": new, "merged": False}
        tgt = self.bundle_alias.get(new)
        if tgt is not None and self.canon(new) != old:
            return {"ok": False, "reason": f"'{new}' 이름은 '{self.canon(new)}' 프로젝트의 예전 이름이라 쓸 수 없습니다 — 다른 이름을 고르세요"}
        merged = any(x["key"] == "b:" + new for x in h["bundles"])
        now = time.time()
        ok, nk = "b:" + old, "b:" + new
        with self.lock:
            if old in self.bundle_defs:
                at = self.bundle_defs.pop(old)
                self.bundle_defs[new] = min(at, self.bundle_defs.get(new, at))
            for k, v in list(self.assign.items()):
                if v == old:
                    self.assign[k] = new
            for L in self.launches.values():
                if L.bundle == old:
                    L.bundle = new
            self.bundle_hidden.pop(new, None)
            self.bundle_alias.pop(new, None)                       # 되돌려 바꿈(B→A 뒤 A→B): A 는 다시 진짜 이름
            for k, v in list(self.bundle_alias.items()):
                if v == old:
                    self.bundle_alias[k] = new
            self.bundle_alias[old] = new
            if ok in self.seen:
                sv = self.seen.pop(ok)
                if nk not in self.seen or (sv.get("at") or 0) > (self.seen[nk].get("at") or 0):
                    self.seen[nk] = sv
            # 항목 번호: 옛 코드 번호를 새 코드로 — 합칠 때 겹치는 번호는 뒤로 민다
            used = {n for (c, _k), n in self.item_nos.items() if c == new}
            moved = []
            for (c, k), n in sorted(self.item_nos.items(), key=lambda kv: kv[1]):
                if c != old:
                    continue
                del self.item_nos[(c, k)]
                if (new, k) in self.item_nos:
                    continue
                if n in used:
                    n = 1 + max(used | {0})
                used.add(n)
                self.item_nos[(new, k)] = n
                moved.append((new, k, n, now))
        if self.db is not None:
            with self.db_lock:
                self.db.execute("delete from bundle_def where name = ?", (old,))
                if new in self.bundle_defs:
                    self.db.execute("insert or replace into bundle_def values (?,?)", (new, self.bundle_defs[new]))
                self.db.execute("update session_bundle set bundle = ? where bundle = ?", (new, old))
                self.db.execute("update launch_pending set bundle = ? where bundle = ?", (new, old))
                self.db.execute("delete from bundle_hidden where name = ?", (new,))
                self.db.execute("delete from bundle_alias where old = ?", (new,))
                self.db.execute("update bundle_alias set name = ? where name = ?", (new, old))
                self.db.execute("insert or replace into bundle_alias values (?,?,?)", (old, new, now))
                self.db.execute("delete from bundle_seen where bundle = ?", (ok,))
                if nk in self.seen:
                    self.db.execute("insert or replace into bundle_seen values (?,?,?)", (nk, self.seen[nk]["at"], self.seen[nk].get("cost")))
                self.db.execute("delete from item_no where code = ?", (old,))
                self.db.executemany("insert or replace into item_no values (?,?,?,?)", moved)
        return {"ok": True, "name": new, "merged": merged}

    def _unhide(self, name: str) -> None:
        """지운 프로젝트 이름을 다시 쓰면(새로 만들기·세션 넣기·살아 있는 세션) 다시 보인다."""
        with self.lock:
            if self.bundle_hidden.pop(name, None) is None:
                return
        if self.db is not None:
            with self.db_lock:
                self.db.execute("delete from bundle_hidden where name = ?", (name,))

    def create_bundle(self, name: str) -> bool:
        """사람이 묶음 이름을 만든다 (세션·task 가 아직 없어도 나무에 보이고 고를 수 있게). 이미 있으면 False. 옛 이름이면 지금 이름으로."""
        name = self.canon(name)
        self._unhide(name)
        with self.lock:
            if name in self.bundle_defs:
                return False
            self.bundle_defs[name] = time.time()
        if self.db is not None:
            with self.db_lock:
                self.db.execute("insert or ignore into bundle_def values (?,?)", (name, self.bundle_defs[name]))
        return True

    def delete_bundle(self, name: str) -> dict:
        """프로젝트(이름 붙은 묶음)를 지운다 — 나무·고르기 목록에서 빼고, 사람이 넣어 둔 세션은 '프로젝트 미정'으로 되돌린다.
        task 파일은 건드리지 않는다(기록). 정할 것이 남았거나 진행 중 일감·사람이 넣지 않은 살아 있는 세션이 있으면 지우지 않고 까닭을 돌려준다.
        뒤에 그 이름으로 살아 있는 세션·진행 중 task 가 생기면 다시 보인다 (_bundles)."""
        name = self.canon(name)
        h = self.hub()
        n = next((x for x in h["bundles"] if x["key"] == "b:" + name), None)
        if n is None:
            return {"ok": False, "reason": "그런 프로젝트가 없습니다"}
        nodes = {x["key"]: x for x in h["bundles"]}
        def sub(k):
            yield nodes[k]
            for c in nodes[k]["children"]:
                yield from sub(c)
        allk = list(sub(n["key"]))
        with self.lock:
            mine = {k for k, v in self.assign.items() if v == name}
        live = {sx["session_id"]: sx for sx in h["sessions"]}
        # 규칙(첫 말·지난 task·새 작업)으로 이 프로젝트에 든 세션도 미정으로 못 박는다 (12-19 사용자 캡처: '정해진 세션 1개' 로 거절돼 못 지움)
        held = [live[s] for x in allk if x["kind"] != "task" for s in x["sessions"] if s in live and s not in mine and f"bg:{live[s].get('id')}" not in mine]
        busy = [x["name"] for x in allk if x["kind"] == "task" and x.get("active")]
        keys = {x["key"] for x in allk}
        agenda = sum(1 for w in h["waiting"] if w.get("type") == "agenda" and self._bundle_of(w) in keys)
        why = ([f"진행 중 일감 {len(busy)}개 ({', '.join(busy[:3])})"] if busy else []) + ([f"task 파일 안건 {agenda}개"] if agenda else [])
        if why:
            return {"ok": False, "reason": " · ".join(why) + " — 일감이 끝나거나 안건을 닫은 뒤 지울 수 있습니다 (세션은 지울 때 미정으로 옮겨짐)"}
        now = time.time()
        with self.lock:
            self.bundle_defs.pop(name, None)
            for k in mine:
                self.assign.pop(k, None)
            for sx in held:
                self.assign[sx["session_id"]] = UNSORTED
            for L in self.launches.values():
                if L.bundle == name:
                    L.bundle = None
            self.bundle_hidden[name] = now
        if self.db is not None:
            with self.db_lock:
                self.db.execute("delete from bundle_def where name = ?", (name,))
                self.db.execute("delete from session_bundle where bundle = ?", (name,))
                self.db.executemany("insert or replace into session_bundle values (?,?,?)", [(sx["session_id"], UNSORTED, now) for sx in held])
                self.db.execute("insert or replace into bundle_hidden values (?,?)", (name, now))
                try:
                    self.db.execute("update launch_pending set bundle = null where bundle = ?", (name,))
                except Exception:       # 옛 DB 에 칸이 없으면 그대로
                    pass
        return {"ok": True, "moved": len(mine) + len(held), "tasks": sum(1 for x in allk if x["kind"] == "task")}

    def assign_session(self, session_id: str | None, bg_id: str | None, bundle: str | None) -> str:
        """세션을 묶음에 넣는다 (사람이 '안 묶임'에서 한 번 누름). bundle 이 없으면 넣은 것을 뺀다. 세션에는 아무것도 보내지 않는다."""
        key = session_id or (f"bg:{bg_id}" if bg_id else "")
        if not key:
            raise ValueError("세션 id 가 없습니다")
        if bundle:
            bundle = self.canon(bundle)
            self.create_bundle(bundle)
            self._unhide(bundle)
        with self.lock:
            if bundle:
                self.assign[key] = bundle
            else:
                self.assign.pop(key, None)
        if self.db is not None:
            with self.db_lock:
                if bundle:
                    self.db.execute("insert or replace into session_bundle values (?,?,?)", (key, bundle, time.time()))
                else:
                    self.db.execute("delete from session_bundle where key = ?", (key,))
        return key

    def _task_bundles(self) -> dict[str, str]:
        """task 이름 → 묶음 이름. 순서: 머리 줄 '묶음:' > '상위:'(task 이름이면 그 task 의 묶음) > '새 작업' 때 고른 이름 >
        그 task 소통용 세션을 사람이 넣은 묶음 > 그 소통용의 첫 말이 가리킨 task 의 묶음 > 없으면 task 자기 이름(= 그 task 하나가 맨 위 묶음)."""
        ts = {t.info.name: t for t in self.tasks.values()}
        launch_b = {L.claimed_task: L.bundle for L in self.launches.values() if L.claimed_task and L.bundle}
        out: dict[str, str] = {}
        def res(n: str, seen: frozenset) -> str:
            if n in out:
                return out[n]
            t = ts[n]
            v = t.info.bundle or t.info.parent
            if v and v in ts and v not in seen and v != n:
                r = res(v, seen | {n})
            elif v and v not in ts:
                r = v
            else:
                r = launch_b.get(n)
                # 소통용 — task 파일의 소통용 노드, 터미널 묶음이면 스킬을 부른 대화형 세션
                csid = self.nodes[t.coord_key].session_id if t.coord_key and t.coord_key in self.nodes else (t.term.session_id if t.term else None)
                if not r and csid:
                    r = self.assign.get(csid)
                    r = None if r == UNSORTED else r      # 미정으로 못 박은 세션은 task 묶음 이름이 되지 않는다
                    u = self.usage.get(csid)
                    ref = u.first_ref if u is not None else None
                    if not r and ref and ref in ts and ref != n and ref not in seen:
                        rr = res(ref, seen | {n})
                        r = rr if rr != ref else None       # 이름 없는 task 를 가리키면 묶음 이름으로 쓰지 않는다
                r = r or n
            out[n] = r
            return r
        for n in ts:
            res(n, frozenset())
        return {n: (self.canon(r) if r != n else r) for n, r in out.items()}     # task 파일의 옛 프로젝트 이름 → 지금 이름

    def _bkey_task(self, task: str) -> str:
        """task 가 가리키는 묶음 키 — 이름 있는 묶음이면 b:, task 하나짜리면 t:."""
        b = self._tb.get(task, task)
        return f"b:{b}" if b != task else f"t:{task}"

    def _session_bundle(self, sx: dict, sid_tasks: dict[str, set], recent_task: dict[str, str]) -> str:
        """세션 하나의 묶음 키. 진행 중 task 둘 이상의 묶음에 걸친 소통 세션 = 지휘(h:), 진행 중 task 의 세션 = 그 task(t:),
        그 밖은 사람이 넣은 묶음 > '새 작업' 때 고른 묶음 > 첫 말이 가리킨 task 의 묶음 > 소통용이던 지난 task 의 이름 있는 묶음 > 안 묶임(u:).
        메시지·폴더·제목으로는 묶지 않는다 (12-19 실측: 메시지로 합치면 섞임 39%, 폴더 94%)."""
        sid, bg = sx["session_id"], sx.get("id")
        if len({self._tb.get(x, x) for x in sid_tasks.get(sid, ())}) > 1:
            sx["hub"] = True
            return "h:"
        if sx.get("task"):
            return f"t:{sx['task']}"
        b = self.assign.get(sid) or (self.assign.get(f"bg:{bg}") if bg else None)
        if b == UNSORTED:
            return "u:"
        if not b:
            b = next((L.bundle for L in self.launches.values() if L.bundle and ((bg and L.bg_id == bg) or (sid and L.session_id == sid))), None)
        if b:
            return f"b:{b}"
        ref = sx.get("first_ref")
        if ref and ref in self._tb:
            return self._bkey_task(ref)
        last = recent_task.get(sid)
        if last and self._tb.get(last, last) != last:
            return f"b:{self._tb[last]}"
        return "u:"

    def bundle_names(self) -> list[str]:
        """고를 수 있는 묶음 이름 — 사람이 만든 것, task 머리 줄에 적힌 것, 세션을 넣은 것."""
        with self.lock:
            names = set(self.bundle_defs) | (set(self.assign.values()) - {UNSORTED}) | {L.bundle for L in self.launches.values() if L.bundle}
            names |= {b for t, b in self._tb.items() if b != t}
            names -= set(self.bundle_hidden)
        return sorted(names)

    def dismiss(self, bg_id: str) -> bool:
        """'시작 중'에서 뺀다 (세션은 건드리지 않음)."""
        with self.lock:
            L = self.launches.get(bg_id)
            if L is None or L.claimed_task is not None:
                return False
            del self.launches[bg_id]
        if self.db is not None:
            with self.db_lock:
                self.db.execute("update launch_pending set dismissed=1 where bg_id=?", (bg_id,))
        return True

    def _diff(self) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        pend = self._pending_public()
        if pend != self._last_pending:
            if self._last_pending is not None:
                out.append(("pending", {"pending": pend}))
            self._last_pending = pend
        for name, t in self.tasks.items():
            for n in self._tree(t):
                k, pub = n.key, self._pub(t, n)
                if self._last_nodes.get((name, k)) != pub:
                    if (name, k) in self._last_nodes or self.ticks > 0:
                        out.append(("node", {"task": name, "node": pub}))
                    self._last_nodes[(name, k)] = pub
            prev = self._last_event_ids.get(name)
            ids = {e["id"] for e in t.events}
            if prev is not None:
                out += [("event", e) for e in t.events if e["id"] not in prev and
                        (e["id"] in self._realtime_ids or e["kind"] in ("spawn", "cleanup"))]
            self._last_event_ids[name] = ids
            row = self._row(t)
            if self._last_rows.get(name) != row:
                if name in self._last_rows or self.ticks > 0:
                    out.append(("task", {"task": row}))
                self._last_rows[name] = row
        for name in set(self._last_rows) - set(self.tasks):
            del self._last_rows[name]
            out.append(("task", {"task": {"name": name, "removed": True}}))
        return out

    # ── 읽기 API ─────────────────────────────────────────
    def list_tasks(self) -> list[dict]:
        with self.lock:
            return sorted((self._row(t) for t in self.tasks.values()), key=lambda r: -r["updated_at"])

    def get_task(self, name: str) -> dict | None:
        with self.lock:
            t = self.tasks.get(name)
            if not t:
                return None
            return {"task": {**t.info.public(), **self._row(t)},
                    "tree": [self._pub(t, n) for n in self._tree(t)],
                    "events": t.events[-API_EVENTS:]}

    def node(self, key: str) -> Node | None:
        """화면에 보이는 노드 (소통용은 task 보기 key)."""
        with self.lock:
            return next((n for t in self.tasks.values() for n in self._tree(t) if n.key == key), None)

    def poke(self) -> None:
        """지금 바로 세션 목록·task 파일을 다시 읽는다 (터미널 칸이 새 세션을 띄운 직후).
        세션 파일 방식이면 매 tick 읽으니 agents 게이트는 그대로 둔다 — 띄울 때마다 claude 를 실행하지 않게.
        task 폴더는 5초 간격을 건너뛰고 바로 (방금 task 파일에 세션 줄을 썼다)."""
        with self.lock:
            self._tasks_at = 0.0
            if self.sessions_fn is None:
                self._agents_at = 0.0
        self.tick()

    # ── 허브 — 세션 전체·안건 (2026-12-15) ──────────────────────
    def _agenda_target(self, t: _Task, a) -> tuple[str | None, str | None]:
        """안건을 낸 세션 → (이름, bg id). by 가 main 이면 소통용, 아니면 `<task>-<by>` 또는 역할 표 짧은 이름."""
        if a.by in ("main", "소통용", ""):
            name = t.info.coordinator
        else:
            members = t.info.members()
            name = next((n for n in (f"{t.info.name}-{a.by}", a.by) if n in members), None) or \
                next((n for n in members if n.endswith(f"-{a.by}")), None)
        if not name:
            return None, None
        row = self._row_for_name(name)
        bg = row.get("id") if row and row.get("kind") == "background" else None
        return name, bg

    def hub(self) -> dict:
        """첫 화면: 나를 기다리는 것(열린 안건 + 승인 대기 세션) / 프로젝트 판(그 프로젝트의 멀티세션 묶음 + 개별 세션 + 비용) /
        멀티세션 묶음(task) / 묶음 밖 개별 세션. LLM·claude 실행 0. 프로젝트 = 세션이 만진 파일이 가장 많은 곳 (usage.py)."""
        now = time.time()
        failed = self.undelivered()
        with self.lock, self.usage_lock:
            waiting, clusters = [], []
            for t in self.tasks.values():
                row = self._row(t)
                items = t.info.agenda
                open_ = [a for a in items if a.state == "열림"]
                closed = sorted((a for a in items if a.state != "열림" and a.ok), key=lambda a: -(a.answer_at or a.at or 0))
                und = sum(1 for a in items if a.state != "열림" and (t.info.name, a.id) in failed and self._agenda_target(t, a)[1]) \
                    if t.source == "file" else 0
                row.update(agenda_open=len(open_) + und, agenda_blocking=sum(1 for a in open_ if a.blocking) + und,     # 못 넣은 답도 기다림·막힘으로
                           agenda_total=len(items), agenda_recent=[a.public() for a in closed[:6]])
                row.update(self._cluster_usage(t, now, row))
                clusters.append(row)
                for a in open_:
                    name, bg = self._agenda_target(t, a) if t.source == "file" else (None, None)
                    waiting.append({"type": "agenda", "task": t.info.name, "task_label": row["label"], "item": a.public(),
                                    "target": name, "target_bg": bg, "since": a.at, "project": row["project"],
                                    "answerable": t.source == "file" and a.ok})
                # 답은 task 파일에 적었지만 세션에 못 넣은 것 — 세션은 아직 기다린다. 다시 넣거나 사람이 직접 전했다고 내릴 때까지 남긴다
                # (12-19 최종 평가 2회차 ⑦: 못 넣었는데 수가 줄고 '정할 것 없음'이 떠서 끝난 것처럼 읽힘). 막힘으로 센다
                for a in items:
                    f = failed.get((t.info.name, a.id))
                    if f is None or a.state == "열림" or t.source != "file":
                        continue
                    name, bg = self._agenda_target(t, a)
                    if not bg:          # 받을 세션이 끝났으면 기다리는 쪽이 없다
                        continue
                    waiting.append({"type": "agenda", "task": t.info.name, "task_label": row["label"], "item": a.public(),
                                    "target": name, "target_bg": bg, "since": f["at"], "project": row["project"],
                                    "answerable": True, "undelivered": f})
            # 세션의 묶음 = 진행 중(또는 안건이 열린) 묶음만 — 끝난 묶음에만 속한 살아 있는 세션(예: 지난 스킬 호출의 터미널 세션,
            # 정리된 묶음의 소통용)은 개별 세션으로 그 프로젝트 판에 놓는다 (12-18 진짜 기록: 묶음 46개 모두 끝남 → 살아 있는 세션 6개가 어디에도 안 보임)
            live_tasks = {c["name"] for c in clusters if c["active"]}
            owner: dict[str, str] = {}
            for t in self.tasks.values():
                if t.info.name not in live_tasks:
                    continue
                for n in self._tree(t):
                    if n.session_id and n.state != "gone":
                        owner.setdefault(n.session_id, t.info.name)
            sessions = []
            for r in self.agents_rows:
                sid = r.get("sessionId") or ""
                j = self.jobs.get(sid) or {}
                bg = r.get("id") if r.get("kind") == "background" else None
                u = self._usage_of(sid, r.get("cwd"), now)
                sessions.append({
                    "since": _iso_epoch(j.get("updated_at")) if r.get("waitingFor") else None,
                    "session_id": sid, "id": bg, "name": r.get("name") or (sid[:8] if sid else "?"), "kind": r.get("kind"),
                    "status": r.get("status"), "waiting_for": r.get("waitingFor"), "state": r.get("state") or j.get("state"),
                    "asleep": bool(r.get("asleep")),          # 프로세스 없는 bg (감독이 내려감) — 붙거나 답하면 다시 뜸 (session_files.ASLEEP_STATES)
                    "detail": first_line(j.get("detail") or r.get("detail") or "", 200),
                    "intent": first_line(j.get("intent") or "", 160), "cwd": r.get("cwd"),
                    "started_at": (r["startedAt"] / 1000) if isinstance(r.get("startedAt"), (int, float)) else None,
                    "task": owner.get(sid), **u,
                    # 선택지 질문은 답을 기다릴 때만 (지난 질문이 남아 단추가 되지 않게)
                    "question": u["question"] if r.get("waitingFor") and r.get("waitingFor") != "permission prompt" else None,
                    # 승인 대기면 결과가 아직 안 온 도구 호출 — 카드가 무엇을 허용하는지 보이게 (12-19 최종 평가 ⑦)
                    "pending_tools": u["pending_tools"] if r.get("waitingFor") == "permission prompt" else [],
                    # 일하는 중이면 '쉼' 표시 안 함 — 마지막 메인 응답이 오래돼도 긴 도구·서브에이전트를 기다리는 중 (12-18 검토)
                    "idle_big": u["idle_big"] and r.get("status") != "busy"})
            for sx, r in zip(sessions, self.agents_rows):
                sig = _wait_sig(r, self.jobs.get(sx["session_id"]) or {})
                done = self.wait_done.get(sx["session_id"])
                if done is not None and sig is not None and done == sig:
                    sx["wait_done"], sx["waiting_for"], sx["question"], sx["since"] = sx["waiting_for"], None, None, None
                elif done is not None and sig is None:          # 기다림에서 벗어남 — 다음에 같은 내용으로 기다려도 다시 보이게
                    self._forget_wait_done(sx["session_id"])
            by_sid = {sx["session_id"]: sx for sx in sessions}
            cl_by = {c["name"]: c for c in clusters}
            # 묶음 — task → 묶음 이름, 세션 → 묶음 키 (지휘·task·이름 있는 묶음·안 묶임)
            self._tb = self._task_bundles()
            sid_tasks: dict[str, set] = {}
            recent_task: dict[str, str] = {}
            for t in sorted(self.tasks.values(), key=lambda t: t.info.mtime):
                live_t = t.info.name in live_tasks
                for n in self._tree(t):
                    if n.session_id:
                        if live_t and n.state != "gone":
                            sid_tasks.setdefault(n.session_id, set()).add(t.info.name)
                        if (t.coord_key and n.key == t.coord_key) or (t.term and n.session_id == t.term.session_id):
                            recent_task[n.session_id] = t.info.name
            for sx in sessions:
                sx["bundle"] = self._session_bundle(sx, sid_tasks, recent_task)
            for sx in sessions:
                if sx["task"] and sx["task"] in cl_by:            # 묶음 안 세션은 묶음의 프로젝트에 놓인다 (소통용이 여러 묶음을 맡아도 한 곳)
                    sx["project"] = cl_by[sx["task"]]["project"]
                if sx["waiting_for"]:
                    waiting.append({"type": "session", "task": sx["task"], "session": sx, "since": sx["since"], "project": sx["project"],
                                    "bundle": sx["bundle"], "answerable": bool(sx["id"])})
            notes = self._tail_items(sessions, waiting, now)
            # 안건 카드에도 그 안건을 낸 세션이 마지막에 한 말 (카드만 보고 정할 수 있게 — 12-19 평가 ⑦)
            sid_of = {sx["name"]: sx["session_id"] for sx in sessions}
            for w in waiting:
                if w["type"] == "agenda" and w.get("target") in sid_of:
                    w["source_sid"] = sid_of[w["target"]]
                    u = self.usage.get(sid_of[w["target"]])
                    if u is not None and u.tail_text:
                        w["context"] = itemsmod.context_of(u.tail_text)
        # 막힌 안건·승인 대기 먼저, 그다음 오래 기다린 순 (시각 없는 것은 뒤)
        def rank(w):
            return (0 if is_blocking(w) else 1, w["since"] or now)
        waiting.sort(key=rank)
        clusters.sort(key=lambda r: (-(r["agenda_blocking"] > 0), -(r["sessions_live"] > 0), -r["updated_at"]))
        solo = [sx for sx in sessions if not sx["task"]]
        projects = self._projects(clusters, solo, waiting, by_sid)
        for c in clusters:
            for k in ("_cost", "_live", "_work"):
                c.pop(k, None)
        bundles = self._bundles(clusters, sessions, projects, waiting, notes)
        self._number(waiting + notes, bundles)
        return {"now": now, "waiting": waiting, "notes": notes, "clusters": clusters, "solo": solo, "sessions": sessions, "projects": projects,
                "bundles": bundles, "bundle_names": self.bundle_names(), "seen": dict(self.seen), "aliases": dict(self.bundle_alias),
                "cost_total": self._cost_total, "idle_cache": IDLE_CACHE, "idle_big_ctx": IDLE_BIG_CTX,
                "rollover": {"ctx": ROLLOVER_CTX, "wait_ctx": ROLLOVER_WAIT_CTX, "idle_ctx": ROLLOVER_IDLE_CTX, "idle": ROLLOVER_IDLE}}

    # ── 항목 · 묶음 나무 (docs/design/structure.md §3) ───────────────
    @staticmethod
    def _bundle_of(w: dict) -> str:
        """항목의 묶음 키 — 정해 둔 것, 없으면 task, 없으면 그 세션의 묶음."""
        if w.get("bundle"):
            return w["bundle"]
        if w.get("task"):
            return f"t:{w['task']}"
        return (w.get("session") or {}).get("bundle") or "u:"

    def _tail_items(self, sessions: list[dict], waiting: list[dict], now: float) -> list[dict]:
        """살아 있는 세션의 꼬리 글(마지막 사람 말 뒤) → 정할 것(블록)·글 속 질문은 waiting 에 type 'ask', 알림·진행함은 돌려준다.
        일하는 중인 세션의 글 속 질문은 아직 말이 끝나지 않은 것이라 안 잡는다. 완료로 내린 것·확인한 알림은 뺀다. usage_lock 안에서 부른다."""
        notes: list[dict] = []
        for sx in sessions:
            u = self.usage.get(sx["session_id"])
            if u is None:
                continue
            # 보관한 정할 것 — 꼬리에 정할 것 블록이 없고 (아직 답을 안 썼거나 일하는 중이면) 사람이 말하기 전 블록을 그대로 둔다.
            # 사람이 보낸 말에 제목이 든 것(= 답함)만 뺀다. 세션이 일을 마치고 블록 없이 답했으면 규칙대로 끝난 것 (CLAUDE.md 글 끝 블록)
            held = []
            tail_dec = u.tail_text and any(b["kind"] == "decide" for b in itemsmod.blocks(u.tail_text))
            if not tail_dec and u.held_text and (not u.tail_text or sx.get("status") == "busy"):
                said = "\n".join(u.human_since)
                held = [b for b in itemsmod.blocks(u.held_text) if b["kind"] == "decide" and b["title"] not in said]
            if held:
                hb = {"task": sx.get("task"), "project": sx.get("project"), "bundle": sx.get("bundle") or "u:", "since": u.held_at,
                      "session": {k: sx.get(k) for k in ("session_id", "id", "name", "kind", "status", "task", "ctx", "idle", "bundle")},
                      "answerable": bool(sx.get("id")), "held": True, "context": itemsmod.context_of(u.held_text)}
                for b in held:
                    key = "dc:" + itemsmod.key_of(sx["session_id"], b["title"])
                    if self.item_marks.get(key) != "done":
                        waiting.append({"type": "ask", "key": key, "ask": b, "src": "block", **hb,
                                        "background": itemsmod.background_of(u.held_text, b, more=u.held_text)})
            if not u.tail_text:
                continue
            bundle = sx.get("bundle") or "u:"
            base = {"task": sx.get("task"), "project": sx.get("project"), "bundle": bundle, "since": u.tail_at,
                    "session": {k: sx.get(k) for k in ("session_id", "id", "name", "kind", "status", "task", "ctx", "idle", "bundle")},
                    "answerable": bool(sx.get("id"))}
            bl = itemsmod.blocks(u.tail_text)
            base["context"] = itemsmod.context_of(u.tail_text)
            for b in bl:
                if b["kind"] == "decide":
                    key = "dc:" + itemsmod.key_of(sx["session_id"], b["title"])
                    if self.item_marks.get(key) != "done":
                        waiting.append({"type": "ask", "key": key, "ask": b, "src": "block", **base,
                                        "background": itemsmod.background_of(u.last_text or u.tail_text, b, more=u.tail_text)})
                else:
                    key = ("nt:" if b["kind"] == "note" else "dd:") + itemsmod.key_of(sx["session_id"], b["title"])
                    if self.item_marks.get(key) not in ("done", "ack"):
                        notes.append({"type": b["kind"], "key": key, "note": b, **base})
            if not any(b["kind"] == "decide" for b in bl) and sx.get("status") != "busy" and not sx.get("waiting_for"):
                qs = itemsmod.text_questions(u.tail_text)
                if qs:
                    key = "tq:" + itemsmod.key_of(sx["session_id"], "\n".join(qs))
                    if self.item_marks.get(key) != "done":
                        ask = {"kind": "text", "title": qs[-1], "questions": qs, "options": [], "rec": None, "why": ""}
                        waiting.append({"type": "ask", "key": key, "ask": ask, "src": "text", **base,
                                        "background": itemsmod.background_of(u.last_text or u.tail_text, ask, more=u.tail_text)})
        notes.sort(key=lambda n: -(n["since"] or 0))
        return notes[:NOTES_MAX]

    def _number(self, items: list[dict], bundles: list[dict]) -> None:
        """항목마다 키·묶음·번호 (묶음 코드별로 처음 본 순서). 번호는 DB 에 남아 재시작해도 같다."""
        code_of = {b["key"]: b["code"] for b in bundles}
        new = []
        for w in items:
            if "key" not in w:
                if w["type"] == "agenda":
                    w["key"] = f"ag:{w['task']}:{w['item']['id']}"
                else:
                    sx = w["session"]
                    w["key"] = "w:" + itemsmod.key_of(sx["session_id"], str(sx.get("waiting_for")), sx.get("detail") or "")
            w["bundle"] = self._bundle_of(w)
            code = code_of.get(w["bundle"]) or (w.get("task") or w.get("project") or "기타")
            n = self.item_nos.get((code, w["key"]))
            if n is None:
                n = 1 + max((v for (c, _k), v in self.item_nos.items() if c == code), default=0)
                self.item_nos[(code, w["key"])] = n
                new.append((code, w["key"], n, time.time()))
            w["no"], w["code"] = n, code
        if new and self.db is not None:
            with self.db_lock:
                self.db.executemany("insert or ignore into item_no values (?,?,?,?)", new)

    def _bundles(self, clusters: list[dict], sessions: list[dict], projects: list[dict], waiting: list[dict], notes: list[dict]) -> list[dict]:
        """묶음 나무 — 묶음(이름 붙은 주제, b:) > 일감(task 파일, t:). 폴더로 나누지 않는다 — 폴더는 묶음의 꼬리표(folders).
        이름이 안 정해진 task 는 그 task 하나가 맨 위. 세션은 _session_bundle 대로: 진행 중 task 아래 / 지휘(h:) / 이름 있는 묶음 / 안 묶임(u:).
        숫자는 아래까지 합친 것 (세션 비용은 세션마다 한 번). 12-19 재정의 — docs/design/structure.md §3.1."""
        nodes: dict[str, dict] = {}
        def node(key, name, parent, kind, **kw):
            nodes.setdefault(key, {"key": key, "name": name, "parent": parent, "kind": kind, "code": kw.pop("code", name),
                                   "children": [], "goal": "", "autonomy": None, "active": True, "sessions": [], **kw})
            return nodes[key]
        def topic(name: str) -> dict:
            return node("b:" + name, name, None, "topic", code=name, created_at=self.bundle_defs.get(name))
        # 지운 프로젝트: 살아 있는 세션이나 진행 중 일감이 다시 붙으면 풀고, 아니면 그 아래 일감까지 나무에서 뺀다
        if self.bundle_hidden:
            back = {self._tb.get(c["name"], c["name"]) for c in clusters if c.get("active")} | \
                   {sx["bundle"][2:] for sx in sessions if (sx.get("bundle") or "").startswith("b:")}
            for nm in back & set(self.bundle_hidden):
                self._unhide(nm)
        hidden = set(self.bundle_hidden)
        for nm in self.bundle_defs:
            if nm not in hidden:
                topic(nm)
        for c in clusters:
            b = self._tb.get(c["name"], c["name"])
            if b in hidden and b != c["name"]:
                continue
            parent = None if b == c["name"] else topic(b)["key"]
            n = node("t:" + c["name"], c["label"], parent, "task", code=c["name"])
            n.update(goal=c.get("goal") or "", autonomy=c.get("autonomy"), active=bool(c.get("active")), title=c.get("title"),
                     decisions=c.get("decisions") or [], decisions_n=c.get("decisions_n") or 0, chain=c.get("chain") or [], recent=c.get("recent") or [], now=c.get("now"), policy_n=c.get("policy_n") or 0, checklist_n=c.get("checklist_n") or 0,
                     related=c.get("related") or [], last_event=c.get("last_event"), updated_at=c.get("updated_at"), folder=c.get("project"))
        special = {"u:": ("프로젝트 미정", "unsorted", "미정"), "h:": ("지휘", "hub", "지휘")}
        for sx in sessions:
            k = sx.get("bundle") or "u:"
            if k not in nodes:
                if k in special:
                    nm, kind, code = special[k]
                    node(k, nm, None, kind, code=code)
                elif k.startswith("b:"):
                    topic(k[2:])
                else:
                    node(k, k[2:], None, "task", code=k[2:])
            nodes[k]["sessions"].append(sx["session_id"])
        for n in nodes.values():
            if n["parent"] in nodes:
                nodes[n["parent"]]["children"].append(n["key"])
        by_sid = {sx["session_id"]: sx for sx in sessions}
        def roll(k: str) -> tuple[set, dict]:
            n = nodes[k]
            sids = set(n["sessions"]) | {x["sid"] for x in n.get("chain") or [] if x.get("sid") and x["state"] != "gone"}
            cnt = {"decide": 0, "blocking": 0, "notes": 0, "new": 0}
            for w in waiting:
                if self._bundle_of(w) == k:
                    cnt["decide"] += 1
                    cnt["blocking"] += 1 if is_blocking(w) else 0
            cnt["notes"] = sum(1 for x in notes if x["bundle"] == k)
            for ch in n["children"]:
                s2, c2 = roll(ch)
                sids |= s2
                for kk in cnt:
                    cnt[kk] += c2[kk]
            live = [by_sid[s] for s in sids if s in by_sid]
            costs = {s: self.usage.get(s).cost for s in sids if self.usage.get(s) is not None and self.usage.get(s).cost is not None}
            n.update(counts=cnt, sessions_live=len(live), working=sum(1 for x in live if x.get("status") == "busy" or x.get("state") == "working"),
                     cost=round(sum(costs.values()), 4) if costs else None,
                     idle_big=sum(1 for x in live if x.get("idle_big")),
                     rollover=[x["name"] for x in live if (x.get("ctx") or 0) >= ROLLOVER_CTX
                               or ((x.get("ctx") or 0) >= ROLLOVER_IDLE_CTX and (x.get("idle") or 0) >= ROLLOVER_IDLE)])
            return sids, cnt
        for k, n in nodes.items():
            if n["parent"] is None:
                roll(k)
        def inherit(k: str, a: int | None) -> None:
            n = nodes[k]
            n["autonomy_eff"] = n["autonomy"] or a
            for ch in n["children"]:
                inherit(ch, n["autonomy_eff"])
        for k, n in nodes.items():
            if n["parent"] is None:
                inherit(k, None)
        # 진행 여부·꼬리표 — 일감은 서버 active 또는 살아 있는 세션이 붙어 있으면, 묶음은 아래 하나라도 진행 중이거나 살아 있는 세션이 있으면
        by_sid = {sx["session_id"]: sx for sx in sessions}
        for n in nodes.values():
            if n["kind"] == "task" and not n["active"]:
                n["active"] = any(s in by_sid for s in n["sessions"])
        for n in nodes.values():
            if n["kind"] != "task":
                kids = [nodes[c] for c in n["children"]]
                n["active"] = bool(n.get("sessions_live")) or any(k["active"] for k in kids)
                n["updated_at"] = max([k.get("updated_at") or 0 for k in kids] + [n.get("created_at") or 0]) or None
                fold: dict[str, int] = {}
                for k in kids:
                    if k.get("folder"):
                        fold[k["folder"]] = fold.get(k["folder"], 0) + 1
                for s in n["sessions"]:
                    pj = (by_sid.get(s) or {}).get("project")
                    if pj:
                        fold[pj] = fold.get(pj, 0) + 1
                n["folders"] = [f for f, _ in sorted(fold.items(), key=lambda x: -x[1])][:3]
        return list(nodes.values())

    def source_of(self, sid: str) -> dict | None:
        """카드의 '원문' — 그 세션이 마지막 사람 말 뒤에 쓴 글 (꼬리, 최대 TAIL_MAX). 없으면 None."""
        with self.usage_lock:
            u = self.usage.get(sid)
            if u is None:
                return None
            if not u.tail_text and u.held_text:      # 보관한 카드의 원문 = 사람이 말하기 전 글
                return {"text": u.held_text, "at": u.held_at, "human_at": u.human_at, "held": True}
            return {"text": u.tail_text or "", "at": u.tail_at, "human_at": u.human_at}

    def mark_item(self, key: str, state: str | None) -> None:
        """항목 표시 — done(완료로 내림)·ack(알림 확인)·None(다시 올리기). 세션에는 아무것도 보내지 않는다."""
        with self.lock:
            if state is None:
                self.item_marks.pop(key, None)
            else:
                self.item_marks[key] = state
        if self.db is not None:
            with self.db_lock:
                if state is None:
                    self.db.execute("delete from item_mark where key = ?", (key,))
                else:
                    self.db.execute("insert or replace into item_mark values (?,?,?)", (key, state, time.time()))

    def mark_seen(self, bundle: str, cost: float | None) -> dict | None:
        """묶음을 사람이 봤다 — 앞의 본 때를 돌려준다 (화면의 '마지막으로 본 뒤' 기준)."""
        with self.lock:
            prev = self.seen.get(bundle)
            self.seen[bundle] = {"at": time.time(), "cost": cost}
        if self.db is not None:
            with self.db_lock:
                self.db.execute("insert or replace into bundle_seen values (?,?,?)", (bundle, self.seen[bundle]["at"], cost))
        return prev

    def _cluster_usage(self, t: _Task, now: float, row: dict) -> dict:
        """묶음의 프로젝트(작업 세션들이 만진 파일 합 → 없으면 소통용 → 없으면 소통용 폴더)와 비용.
        cost_workers = 작업 세션(끝난 것 포함) 비용 합 — 나눠서 든 돈. 소통용은 여러 묶음을 맡을 수 있어 따로 (cost_coord)."""
        from collections import Counter
        votes: Counter = Counter()
        # 터미널 묶음은 터미널 세션이 소통용 자리 — 그 대화 전체 비용을 '작업 세션(나눠서 든 돈)'에 넣지 않는다 (12-18 검토)
        ck = t.coord_key or (t.session_keys[0] if t.term is not None and t.session_keys else None)
        coord = self.nodes.get(ck) if ck else None
        workers = [self.nodes[k] for k in t.session_keys if k in self.nodes and k != ck]
        cw, n_cost = 0.0, 0
        sids: dict[str, float] = {}                 # 세션 id → 비용 — 판·머리 합은 세션마다 한 번 (소통용 하나가 묶음 여럿을 맡음)
        for n in workers:
            u = self.usage.get(n.session_id)
            if u is None:
                continue
            votes.update(u.touch)
            if u.cost is not None:
                cw += u.cost
                n_cost += 1
                sids[n.session_id] = u.cost
        cu = self.usage.get(coord.session_id) if coord is not None else None
        if cu is not None and cu.cost is not None:
            sids[coord.session_id] = cu.cost
        by = "files"
        if not votes and cu is not None:
            votes.update(cu.touch)
        if votes:
            project = votes.most_common(1)[0][0]
        else:
            by = "cwd"
            cwd = next((r.get("cwd") for r in self.agents_rows if coord is not None and r.get("sessionId") == coord.session_id), None)
            if cwd is None and coord is not None:
                rec = self._recall(coord.name)
                cwd = rec[1] if rec else None
            project = cwd_project(cwd, self.project_roots)
        # 진행 중 = 화면 isActive 와 같은 규칙: 막힘 / 일꾼이 살아 있음(터미널 묶음은 _term_row 의 조용한 서브에이전트 뺀 수) / 막 만든 묶음
        if t.term is not None:
            active = bool(row.get("blocked")) or (row.get("workers_live") or 0) > 0 or bool(row.get("fresh"))
        else:
            # bg 관리 세션이 있고(살아 있든 잠들었든 — 프로세스는 턴이 끝나면 내려감) task 파일이 7일 안에 바뀌었으면 진행 중.
            # 전엔 '세션 하나뿐 + 살아 있음'만 쳐서, 관리 세션이 잠들거나 작업 세션을 띄웠다 끝내면 '끝난 것'으로 접혀
            # T·말하기가 갈 관리 세션이 사라졌다 (12-20 바자르 work-1219-1551 잠듦, 주식 관리_세션-h9 일하는 중). 7일 = keep_ids 와 같은 창
            # 관리 세션 하나가 task 여럿을 맡았으면(옛 소통용) 가장 최근에 바뀐 task 하나만 — 지난 task 가 다 살아나지 않게
            coord_on = (coord is not None and bool(coord.bg_id) and coord.state not in ("gone", "failed")
                        and now - (t.info.mtime or 0) <= 7 * 86400
                        and (t.info.mtime or 0) >= self._coord_latest(now).get(coord.bg_id, 0))
            active = (bool(row.get("blocked")) or any(n.state in LIVE_STATES for n in workers) or coord_on
                      or (row["sessions_total"] == 1 and row["sessions_live"] == 1 and bool(t.info.coordinator)))
        members = [n for n in [coord, *workers] if n is not None and n.session_id]
        return {"project": project, "project_by": by, "active": active, "_cost": sids,
                "_live": {n.session_id for n in members if n.state in LIVE_STATES}, "_work": {n.session_id for n in members if n.state == "working"},
                "cost_workers": round(cw, 4) if n_cost else None, "cost_workers_n": n_cost,
                "cost_coord": cu.cost if cu is not None else None, "ctx_coord": (cu.ctx or None) if cu is not None else None,
                # 일하는 중인 소통용엔 '쉼' 표시를 안 한다 (긴 도구·서브에이전트를 기다리는 중 — 사람이 할 일이 없음)
                "idle_coord": round(now - cu.last_at) if cu is not None and cu.last_at and coord.state != "working" else None}

    def _projects(self, clusters: list[dict], solo: list[dict], waiting: list[dict], by_sid: dict[str, dict]) -> list[dict]:
        """프로젝트 판 — 진행 중 묶음과 개별 세션을 프로젝트로 모은다. 비용은 그 판에 놓인 세션들의 누적 (세션 하나는 한 판에만)."""
        # 판 = 진행 중 묶음만 (왼쪽 목록·개요의 isActive 와 같은 규칙). 안건만 열린 끝난 묶음은 '끝난 묶음'에, 그 소통용은 개별 세션으로 판에
        # — 안건 열림까지 넣었더니 목록은 끝남·개요는 판으로 갈렸다 (12-18 끝 검토 → browser_check)
        live = [c for c in clusters if c["active"]]
        out: dict[str, dict] = {}
        def board(key: str | None) -> dict:
            k = key or ""
            if k not in out:
                out[k] = {"key": k, "name": key or "기타 폴더", "clusters": [], "solo": [], "waiting": 0, "blocking": 0,
                          "sessions_live": 0, "working": 0, "cost": None, "_cost": {}, "_live": set(), "_work": set(), "idle_big": 0}
            return out[k]
        # 세션 하나는 판 하나에만 — 세션 목록의 project(= 그 세션이 든 첫 진행 중 묶음의 프로젝트)가 집. 소통용 하나가 다른 프로젝트의
        # 묶음까지 맡으면 판마다 다시 세던 결함 (12-18 검토: 머리 $58 / 판 합 $108). 목록에 없는 세션(끝난 작업 세션)은 묶음의 판
        home = lambda sid, c: (by_sid[sid]["project"] if sid in by_sid else c["project"])    # noqa: E731
        for c in live:
            board(c["project"])["clusters"].append(c["name"])
            for sid in c.get("_live") or set():
                board(home(sid, c))["_live"].add(sid)
            for sid in c.get("_work") or set():
                board(home(sid, c))["_work"].add(sid)
            for sid, v in (c.get("_cost") or {}).items():
                board(home(sid, c))["_cost"][sid] = v
        for sx in solo:
            b = board(sx["project"])
            b["solo"].append(sx["session_id"])
            b["_live"].add(sx["session_id"])
            if sx.get("status") == "busy":
                b["_work"].add(sx["session_id"])
            if sx.get("cost") is not None:
                b["_cost"][sx["session_id"]] = sx["cost"]
        for w in waiting:
            b = board(w.get("project"))
            b["waiting"] += 1
            b["blocking"] += 1 if is_blocking(w) else 0
        everything: dict[str, float] = {}
        for b in out.values():
            b["idle_big"] = sum(1 for sid in b["_live"] if (by_sid.get(sid) or {}).get("idle_big"))   # 판에 놓인 세션만 (판을 새로 만들지 않음)
            everything.update(b["_cost"])
            b["cost"] = round(sum(b["_cost"].values()), 4) if b["_cost"] else None
            b["sessions_live"], b["working"] = len(b.pop("_live")), len(b.pop("_work"))
            del b["_cost"]
        self._cost_total = round(sum(everything.values()), 4) if everything else None
        return sorted(out.values(), key=lambda b: (-b["blocking"], -b["waiting"], -(b["working"] > 0), -(b["cost"] or 0), b["name"]))

    def mark_wait_done(self, sid: str, expect: str | None, undo: bool = False) -> tuple[str, str | None]:
        """사람이 기다림 하나를 '완료'로 내림 — 직접 처리했거나 상황이 바뀌어 끝남. 세션에는 아무것도 보내지 않는다.
        ("ok" | "missing" | "changed", 지금 기다리는 내용). expect = 화면이 보여 준 내용 — 다르면 다른 것을 내리지 않게 막는다."""
        with self.lock:
            r = next((r for r in self.agents_rows if r.get("sessionId") == sid), None)
            if r is None:
                return "missing", None
            if undo:
                self._forget_wait_done(sid)
                return "ok", None
            sig = _wait_sig(r, self.jobs.get(sid) or {})
            now_detail = first_line((self.jobs.get(sid) or {}).get("detail") or r.get("detail") or "", 200)
            if sig is None or (expect is not None and expect != now_detail):
                return "changed", now_detail if sig is not None else None
            self.wait_done[sid] = sig
            if self.db is not None:
                with self.db_lock:
                    self.db.execute("insert or replace into hub_wait_done values (?,?,?)", (sid, sig, time.time()))
            return "ok", now_detail

    def _forget_wait_done(self, sid: str) -> None:
        if self.wait_done.pop(sid, None) is not None and self.db is not None:
            with self.db_lock:
                self.db.execute("delete from hub_wait_done where session_id = ?", (sid,))

    def bg_known(self, bg_id: str) -> dict | None:
        """살아 있는 bg 세션 줄 (task 밖 개별 세션 포함) — 화면의 승인·지시 버튼이 붙을 수 있는 대상.
        wait_detail = 허브가 보여 준 기다리는 내용과 같은 글 (승인 전에 바뀌었나 대 본다)."""
        with self.lock:
            r = next((dict(r) for r in self.agents_rows if r.get("kind") == "background" and r.get("id") == bg_id), None)
            if r is None:
                return None
            j = self.jobs.get(r.get("sessionId") or "") or {}
            r["wait_detail"] = first_line(j.get("detail") or r.get("detail") or "", 200)
            sid = r.get("sessionId") or ""
            w = self.watches.get(sid) if sid else None
            path = w.path if w else (self._find_file(sid, r.get("cwd")) if sid else None)
        # 선택지 질문은 누르기 직전 기록 끝을 다시 읽어 댄다 — 10초마다 읽는 장부 사본이면 그 사이 바뀐 질문에 옛 번호가 갈 수 있다 (12-18 검토)
        with self.usage_lock:
            u = self.usage.update(sid, path) if sid else None
            r["question"] = u.question if u is not None else None
        return r

    def agenda_item(self, task: str, item_id: str) -> tuple[Path | None, object | None, str | None, str | None]:
        """(task 파일, 안건, 낸 세션 이름, 그 세션 bg id)."""
        with self.lock:
            t = self.tasks.get(task)
            if t is None or t.source != "file":
                return None, None, None, None
            a = next((x for x in t.info.agenda if x.id == item_id), None)
            name, bg = self._agenda_target(t, a) if a else (None, None)
            return Path(t.info.path), a, name, bg

    def log_delivery(self, task: str | None, item: str | None, bg_id: str | None, action: str, res: dict) -> None:
        if self.db is None:
            return
        with self.db_lock:
            self.db.execute("insert into hub_delivery values (?,?,?,?,?,?,?,?)",
                            (time.time(), task, item, bg_id, action, 1 if res.get("ok") else 0, res.get("reason") or "",
                             (res.get("screen") or "")[-400:]))

    def undelivered(self) -> dict:
        """(task, 안건) → 마지막 넣기가 실패한 것 {at, reason}. bg 세션에 넣어 보려 한 것만 (대화형 세션은 원래 task 파일로 읽는다).
        사람이 '직접 전함'으로 내리면 성공 줄이 마지막이 되어 빠진다."""
        if self.db is None:
            return {}
        with self.db_lock:
            rows = self.db.execute("select task, item, ok, reason, max(at) from hub_delivery where bg_id is not null and item is not null "
                                   "and action like 'agenda:%' group by task, item").fetchall()
        return {(r[0], r[1]): {"at": r[4], "reason": r[3]} for r in rows if not r[2]}

    def last_delivery(self, task: str, item: str) -> dict | None:
        """안건 하나에 마지막으로 넣어 본 결과 (다시 보내기가 이미 넣은 답을 두 번 넣지 않게)."""
        if self.db is None:
            return None
        with self.db_lock:
            r = self.db.execute("select at, ok, reason from hub_delivery where task = ? and item = ? and bg_id is not null order by at desc limit 1",
                                (task, item)).fetchone()
        return {"at": r[0], "ok": bool(r[1]), "reason": r[2]} if r else None

    def deliveries(self, limit: int = 30) -> list[dict]:
        if self.db is None:
            return []
        with self.db_lock:
            rows = self.db.execute("select at, task, item, bg_id, action, ok, reason from hub_delivery order by at desc limit ?",
                                   (limit,)).fetchall()
        return [{"at": r[0], "task": r[1], "item": r[2], "bg_id": r[3], "action": r[4], "ok": bool(r[5]), "reason": r[6]}
                for r in rows]

    def sessions_status(self) -> dict:
        """화면·health 용: 목록을 어디서 만드나, 알림 한 줄, agents 를 몇 번 불렀나."""
        with self.lock:
            return {"source": self.sessions_source, "note": self.sessions_note, "agents_calls": self.agents_calls,
                    "agents_last_at": self.agents_last_at,
                    "agents_every": self.supplement_every if self.sessions_fn else self.agents_every}

    def attachable(self, bg_id: str) -> bool:
        """터미널 칸이 붙어도 되는 id 인가 — task 총보에 있는 단 중 붙을 수 있는 bg 세션, 그리고 어느 묶음에도 없는 살아 있는 개별 bg 세션
        (승인·지시 단추가 이미 붙는 범위와 같게. 12-19 첫 화면 카드의 '터미널'이 개별 세션에서 거부됨).
        터미널 묶음(터미널에서 연 세션이 띄운 것)의 세션은 그대로 보기만 — 그 묶음의 주인은 그 터미널이다."""
        with self.lock:
            L = self.launches.get(bg_id)
            if L is not None and L.claimed_task is None and L.public()["attach"]["ok"]:
                return True                                     # '시작 중' — 아직 task 가 없는 새 작업 세션
            if any(n.attach()["id"] == bg_id for t in self.tasks.values() if t.source == "file" for n in self._tree(t)):
                return True
            row = next((r for r in self.agents_rows if r.get("kind") == "background" and r.get("id") == bg_id), None)
            if row is None:
                return False
            sid = row.get("sessionId")
            return not any(self.nodes[k].session_id == sid for t in self.tasks.values() if t.source != "file" for k in self._task_keys(t))

    def names_in_use(self) -> set[str]:
        with self.lock:
            return {r.get("name") for r in self.agents_rows if r.get("name")} | \
                   {n for t in self.tasks.values() for n in t.info.members()} | \
                   {t.info.coordinator for t in self.tasks.values() if t.info.coordinator} | \
                   {L.name for L in self.launches.values() if L.claimed_task is None}   # 옛 task 소통용 이름이면 띄우자마자 그 task 로 붙어 버린다

    def task_path(self, name: str) -> Path | None:
        with self.lock:
            t = self.tasks.get(name)
            return Path(t.info.path) if t and t.source == "file" else None     # 터미널 묶음엔 새 세션 줄을 쓸 task 파일이 없다

    def task_titles(self) -> dict[str, str]:
        """task 이름 → 제목 (이름표를 만들 때)."""
        with self.lock:
            return {name: t.info.title for name, t in self.tasks.items()}

    def task_nodes(self) -> list[tuple[Node, str]]:
        """화면에 보이는 노드마다 (노드, 그 노드가 든 task 제목) — 요약기가 '맡은 일'로 싣는다. 같은 노드가 여러 task 면 처음 것."""
        with self.lock:
            seen: dict[str, tuple[Node, str]] = {}
            for t in self.tasks.values():
                for n in self._tree(t):
                    seen.setdefault(n.key, (n, t.info.title))
            return list(seen.values())

    def unknown_total(self) -> int:
        with self.lock:
            return sum(n.unknown_lines for n in self.nodes.values())


def _hm(at: float | None) -> str:
    return time.strftime("%H:%M", time.localtime(at)) if at else "--:--"


def _stable_id(task: str, s) -> int:
    """task 파일 사건은 다시 읽어도 같은 id (음수 — 기록 사건 id 와 겹치지 않게)."""
    import zlib
    return -zlib.crc32(f"{task}|{s.at}|{s.action}|{s.name}|{s.id8}".encode())
