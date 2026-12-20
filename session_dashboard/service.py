"""서비스 — 대화 상태의 유일한 주인 (SQLite 한 파일) + 질문마다 실행 스레드 + 이벤트 한 줄기.

화면(SSE)과 메인 세션(API)은 같은 함수를 부른다. 질문은 서로 기다리지 않는다: 스레드 하나가 실행 하나를 끝까지 돌리고,
화면 연결이 끊겨도 계속 돈다. 이벤트는 구독자마다 큐로 나눠 준다.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args

from .backends import DEFAULT_CWD, BackendName, ChatBackend, ContextLevel, Turn

RESTART_ERROR = "서버 재시작으로 중단"
FLUSH_EVERY = 1.0          # 실행 중 글을 DB 에 옮기는 간격 (초) — 재시작해도 그때까지 글은 남는다
MAX_TOOLS = 200            # 답 하나에 남기는 도구 호출 수 (넘으면 오래된 것부터 버림)

SCHEMA = """
create table if not exists thread (
  id text primary key, title text not null, backend text not null, context text not null,
  fork_from text, cwd text not null, claude_session_id text, status text not null, origin text not null,
  created_at real not null, updated_at real not null);
create table if not exists message (
  id text primary key, thread_id text not null references thread(id), role text not null, text text not null,
  status text not null, cost_usd real, error text, note text, created_at real not null,
  tools text, first_at real, ended_at real);
create index if not exists message_thread on message(thread_id, created_at);
create table if not exists memo (id integer primary key check (id = 1), text text not null, updated_at real);
"""


class ServiceError(Exception):
    status = 400


class BadRequest(ServiceError):
    status = 400


class NotFound(ServiceError):
    status = 404


class Conflict(ServiceError):
    status = 409


@dataclass
class _Live:
    """실행 중인 답 하나."""
    thread_id: str
    message_id: str
    run: object
    text: str = ""
    cancelled: bool = False
    stopping: bool = False          # 서버 종료로 멈춤 → 재시작과 같은 표시
    flushed_at: float = 0.0
    tools: list[dict] = field(default_factory=list)   # [{id, name, brief, at, end, error}] — end 가 None 이면 지금 쓰는 중
    first_at: float | None = None   # 첫 글자가 온 시각

    def tool_json(self) -> str:
        return json.dumps(self.tools, ensure_ascii=False)


class Service:
    def __init__(self, data_dir: Path, backends: dict[str, ChatBackend], sessions=None) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backends = backends
        self._sessions = sessions
        db_path = self.data_dir / "session_dashboard.sqlite"
        old = self.data_dir / "ask_panel.sqlite"   # 옛 이름(ask_panel) 때의 DB — 새 DB가 없을 때만 이름을 옮겨 이어 쓴다
        if old.exists() and not db_path.exists():
            for suffix in ("", "-wal", "-shm"):
                if Path(f"{old}{suffix}").exists():
                    Path(f"{old}{suffix}").rename(f"{db_path}{suffix}")
        self.db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        # 이전 판 DB 에 없는 열을 더한다 (지우거나 바꾸지 않는다)
        cols = {r[1] for r in self.db.execute("pragma table_info(message)")}
        for col, typ in (("tools", "text"), ("first_at", "real"), ("ended_at", "real")):
            if col not in cols:
                self.db.execute(f"alter table message add column {col} {typ}")
        self.lock = threading.RLock()               # DB·실행 목록·구독자 목록을 함께 지킨다
        self.live: dict[str, _Live] = {}            # thread_id → 실행 중
        self.subs: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self.closing = False
        self._recover()

    # ── 재시작 ────────────────────────────────────────────
    def _recover(self) -> None:
        now = time.time()
        with self.lock:
            self.db.execute("update message set status='error', error=?, ended_at=? where status='streaming'", (RESTART_ERROR, now))
            self.db.execute("update thread set status='idle', updated_at=? where status='running'", (now,))

    # ── 읽기 ──────────────────────────────────────────────
    # DB 연결 하나를 API·실행 스레드·모니터·요약기가 함께 쓴다 → execute 는 전부 self.lock 안 (RLock 이라 겹쳐 잡아도 됨).
    # lock 밖에서 부르면 동시 요청에서 `InterfaceError: bad parameter or other API misuse`·방금 만든 대화 404 (2026-12-12 askp2-ui 재현)
    def _thread(self, tid: str) -> dict:
        with self.lock:
            row = self.db.execute("select * from thread where id=?", (tid,)).fetchone()
        if not row:
            raise NotFound(f"대화 {tid} 가 없습니다")
        return dict(row)

    def _msg_out(self, row: sqlite3.Row | dict) -> dict:
        m = dict(row)
        try:
            m["tools"] = json.loads(m["tools"]) if m.get("tools") else []
        except (TypeError, ValueError):
            m["tools"] = []
        lv = self.live.get(m["thread_id"])
        if lv and lv.message_id == m["id"]:
            m["text"], m["tools"], m["first_at"] = lv.text, [dict(t) for t in lv.tools], lv.first_at
        return m

    def _with_last(self, t: dict) -> dict:
        with self.lock:
            row = self.db.execute("select * from message where thread_id=? order by created_at desc, rowid desc limit 1",
                                  (t["id"],)).fetchone()
        if row:
            m = self._msg_out(row)
            t["last"] = {"role": m["role"], "text": m["text"][:200], "status": m["status"]}
        else:
            t["last"] = None
        return t

    def list_threads(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select * from thread order by updated_at desc").fetchall()
            return [self._with_last(dict(r)) for r in rows]

    def get_thread(self, tid: str) -> dict:
        with self.lock:
            t = self._thread(tid)
            rows = self.db.execute("select * from message where thread_id=? order by created_at, rowid", (tid,)).fetchall()
            return {"thread": t, "messages": [self._msg_out(r) for r in rows]}

    def health(self) -> dict:
        out = {}
        for name in get_args(BackendName):
            b = self.backends.get(name)
            if b is None:
                out[name] = {"ok": False, "reason": "이 서버에 실행기가 없습니다"}
                continue
            ok, reason = b.available()
            out[name] = {"ok": ok, "reason": reason}
        return {"backends": out}

    def sessions(self) -> list[dict]:
        return self._sessions() if self._sessions else []

    def get_memo(self) -> dict:
        with self.lock:
            row = self.db.execute("select text, updated_at from memo where id=1").fetchone()
        return dict(row) if row else {"text": "", "updated_at": None}

    def set_memo(self, text: str) -> dict:
        if not isinstance(text, str):
            raise BadRequest("text 는 문자열이어야 합니다")
        with self.lock:
            self.db.execute("insert into memo(id, text, updated_at) values (1, ?, ?) "
                            "on conflict(id) do update set text=excluded.text, updated_at=excluded.updated_at",
                            (text, time.time()))
        return self.get_memo()

    # ── 질문 ──────────────────────────────────────────────
    def create_thread(self, question: str, backend: str = "claude", context: str = "memo", fork_from: str | None = None,
                      cwd: str | None = None, origin: str = "screen") -> dict:
        question = (question or "").strip() if isinstance(question, str) else ""
        if not question:
            raise BadRequest("질문이 비었습니다")
        if backend not in get_args(BackendName):
            raise BadRequest(f"backend 는 {list(get_args(BackendName))} 중 하나")
        if context not in get_args(ContextLevel):
            raise BadRequest(f"context 는 {list(get_args(ContextLevel))} 중 하나")
        if origin not in ("screen", "api"):
            raise BadRequest("origin 은 screen|api")
        if context == "full" and backend == "local":
            raise BadRequest("로컬은 전체 맥락 없음 — 메모 또는 없음으로 고르세요")
        if context == "full" and not fork_from:
            raise BadRequest("전체 맥락은 가지 칠 Claude 세션(fork_from)이 필요합니다")
        cwd = cwd or DEFAULT_CWD
        if not os.path.isdir(cwd):
            raise BadRequest(f"폴더가 없습니다: {cwd}")
        b = self._backend(backend)
        now = time.time()
        tid = uuid.uuid4().hex
        with self.lock:
            self.db.execute("insert into thread values (?,?,?,?,?,?,?,?,?,?,?)",
                            (tid, question[:40], backend, context, fork_from if context == "full" else None,
                             cwd, None, "idle", origin, now, now))
            self._start(tid, question, b)
            return self._thread_out(tid)

    def add_message(self, tid: str, text: str) -> str:
        text = (text or "").strip() if isinstance(text, str) else ""
        with self.lock:
            t = self._thread(tid)
            if not text:
                raise BadRequest("질문이 비었습니다")
            if tid in self.live:
                raise Conflict("이 대화는 아직 답하는 중입니다 — 끝난 뒤 이어 묻거나 새 질문으로 던지세요")
            b = self._backend(t["backend"])
            return self._start(tid, text, b)

    def cancel(self, tid: str) -> bool:
        with self.lock:
            self._thread(tid)
            lv = self.live.get(tid)
            if not lv or lv.cancelled:
                return False
            lv.cancelled = True
        lv.run.cancel()
        return True

    def _backend(self, name: str) -> ChatBackend:
        b = self.backends.get(name)
        if b is None:
            raise Conflict(f"{name} 실행기가 없습니다")
        ok, reason = b.available()
        if not ok:
            raise Conflict(reason)
        return b

    def _start(self, tid: str, text: str, b: ChatBackend) -> str:
        """lock 안에서 부른다. 사용자 메시지·빈 답 메시지를 쓰고 실행 스레드를 띄운다."""
        t = self._thread(tid)
        history = [{"role": r["role"], "content": r["text"]} for r in self.db.execute(
            "select role, text from message where thread_id=? and (role='user' or status='done') order by created_at, rowid",
            (tid,)).fetchall()]
        # 답이 없는 질문(실패·취소)은 뒤따르는 답이 없으므로 짝이 맞는 것만 남긴다
        paired: list[dict] = []
        for m in history:
            if m["role"] == "assistant" and paired and paired[-1]["role"] == "user":
                paired.append(m)
            elif m["role"] == "user":
                if paired and paired[-1]["role"] == "user":
                    paired.pop()
                paired.append(m)
        if paired and paired[-1]["role"] == "user":
            paired.pop()
        memo = self.get_memo()["text"].strip() if t["context"] == "memo" else ""
        turn = Turn(text=text, context=t["context"], cwd=t["cwd"], memo=memo or None, fork_from=t["fork_from"],
                    claude_session_id=t["claude_session_id"], history=paired)
        now = time.time()
        uid, aid = uuid.uuid4().hex, uuid.uuid4().hex
        ins = "insert into message (id, thread_id, role, text, status, created_at) values (?,?,?,?,?,?)"
        self.db.execute(ins, (uid, tid, "user", text, "done", now))
        self.db.execute(ins, (aid, tid, "assistant", "", "streaming", now + 1e-6))
        self.db.execute("update thread set status='running', updated_at=? where id=?", (now, tid))
        run = b.start(turn)
        self.live[tid] = _Live(tid, aid, run, flushed_at=now)
        self._emit("thread", {"thread": self._thread_out(tid)})
        threading.Thread(target=self._drive, args=(tid,), daemon=True, name=f"askp-{tid[:8]}").start()
        return aid

    def _thread_out(self, tid: str) -> dict:
        return self._with_last(self._thread(tid))

    def _drive(self, tid: str) -> None:
        lv = self.live[tid]
        final, cost, error, note = "cancelled", None, None, None
        try:
            for ev in lv.run.events():
                if lv.cancelled:
                    break
                k = ev["type"]
                if k == "session":
                    with self.lock:
                        self.db.execute("update thread set claude_session_id=? where id=?", (ev["session_id"], tid))
                elif k == "delta":
                    with self.lock:
                        if lv.first_at is None:
                            lv.first_at = time.time()
                        lv.text += ev["text"]
                        self._emit("delta", {"thread_id": tid, "message_id": lv.message_id, "text": ev["text"]})
                        if time.time() - lv.flushed_at >= FLUSH_EVERY:
                            self.db.execute("update message set text=?, tools=?, first_at=? where id=?",
                                            (lv.text, lv.tool_json(), lv.first_at, lv.message_id))
                            lv.flushed_at = time.time()
                elif k in ("tool", "tool_end"):
                    with self.lock:
                        cur = self._tool_event(lv, ev)
                        if cur is not None:
                            self._emit("tool", {"thread_id": tid, "message_id": lv.message_id, "tool": dict(cur)})
                elif k == "note":
                    note = ev["text"]
                    with self.lock:
                        self.db.execute("update message set note=? where id=?", (note, lv.message_id))
                elif k == "done":
                    final, cost = "done", ev.get("cost_usd")
                    break
                elif k == "error":
                    final, error = "error", ev.get("error") or "실패"
                    break
            else:
                if not lv.cancelled:
                    final, error = "error", "실행기가 끝 표시 없이 멈췄습니다"
        except Exception as e:  # noqa: BLE001 — 실행기 예외도 그 답의 실패로 남긴다 (서버는 계속)
            final, error = "error", f"{type(e).__name__}: {e}"
        thread_status = {"done": "idle", "error": "error", "cancelled": "cancelled"}[final]
        if lv.stopping and final != "done":
            final, error, thread_status = "error", RESTART_ERROR, "idle"
        elif lv.cancelled and final != "done":      # 끝 표시와 취소가 엇갈리면 이미 끝난 답을 살린다
            final, error, thread_status = "cancelled", None, "cancelled"
        with self.lock:
            now = time.time()
            for t in lv.tools:          # 멈춤·오류로 끝나면 쓰던 도구도 거기서 끝난 것으로
                if t["end"] is None:
                    t["end"] = now
            self.db.execute("update message set text=?, status=?, cost_usd=?, error=?, tools=?, first_at=?, ended_at=? where id=?",
                            (lv.text, final, cost, error, lv.tool_json(), lv.first_at, now, lv.message_id))
            self.db.execute("update thread set status=?, updated_at=? where id=?", (thread_status, now, tid))
            del self.live[tid]
            if final == "done":
                self._emit("done", {"thread_id": tid, "message_id": lv.message_id, "cost_usd": cost})
            elif final == "error":
                self._emit("error", {"thread_id": tid, "message_id": lv.message_id, "error": error})
            self._emit("thread", {"thread": self._thread_out(tid)})

    @staticmethod
    def _tool_event(lv: _Live, ev: dict) -> dict | None:
        """lock 안에서 부른다. 실행기의 tool·tool_end 를 lv.tools 에 반영하고 바뀐 항목을 돌려준다 (바뀐 게 없으면 None)."""
        cur = next((t for t in reversed(lv.tools) if t["id"] == ev.get("id")), None)
        if ev["type"] == "tool":
            if cur is None:
                cur = {"id": ev.get("id") or uuid.uuid4().hex, "name": ev.get("name") or "?", "brief": ev.get("brief") or "",
                       "at": time.time(), "end": None, "error": False}
                lv.tools.append(cur)
                del lv.tools[:-MAX_TOOLS]
                return cur
            if ev.get("brief") and ev["brief"] != cur["brief"]:
                cur["brief"] = ev["brief"]
                return cur
            return None
        if cur is None or cur["end"] is not None:
            return None
        cur["end"], cur["error"] = time.time(), bool(ev.get("error"))
        return cur

    # ── 이벤트 ────────────────────────────────────────────
    def _emit(self, name: str, data: dict) -> None:
        """lock 안에서 부른다 → 구독 시점의 snapshot 과 이후 delta 가 겹치거나 빠지지 않는다."""
        for loop, q in list(self.subs):
            try:
                loop.call_soon_threadsafe(q.put_nowait, (name, data))
            except RuntimeError:            # 루프가 닫힘 (끊긴 연결)
                self.subs.remove((loop, q))

    def emit(self, name: str, data: dict) -> None:
        """서비스 밖(모니터)에서 같은 SSE 줄기로 내보낼 때."""
        with self.lock:
            self._emit(name, data)

    def viewer_count(self) -> int:
        with self.lock:
            return len(self.subs)

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> tuple[asyncio.Queue, list[tuple[str, dict]]]:
        q: asyncio.Queue = asyncio.Queue()
        with self.lock:
            snap = [("snapshot", {"thread_id": lv.thread_id, "message_id": lv.message_id, "text": lv.text,
                                  "tools": [dict(t) for t in lv.tools], "first_at": lv.first_at})
                    for lv in self.live.values()]
            self.subs.append((loop, q))
        return q, snap

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self.lock:
            self.subs = [s for s in self.subs if s[1] is not q]

    def close_streams(self) -> None:
        """서버 종료 신호 때 부른다 — 열린 SSE 가 끝나야 uvicorn 이 내려간다 (안 그러면 Ctrl+C 로 안 꺼짐)."""
        with self.lock:
            self.closing = True
            for loop, q in list(self.subs):
                try:
                    loop.call_soon_threadsafe(q.put_nowait, None)
                except RuntimeError:
                    pass

    def shutdown(self) -> None:
        with self.lock:
            runs = list(self.live.values())
        for lv in runs:
            lv.stopping = lv.cancelled = True
            lv.run.cancel()
