"""질문 실행기 — 같은 `ChatBackend` 뒤의 구현들 (Claude Code 세션 · 로컬 LLM, 한 화면에서 고른다).

- ClaudeBackend: `claude -p ... --output-format stream-json --include-partial-messages` 를 질문마다 따로 띄운다.
- LocalBackend: 로컬 vLLM(OpenAI 호환) 스트리밍. 대화 기록은 서비스가 SQLite 에서 넘긴다.
- FakeBackend: 화면 개발·테스트용 (`ASKP_FAKE=1`). 글자를 조금씩 흘린다.

실행 하나(Run)가 내는 이벤트 (서비스가 저장·SSE 로 그대로 보냄):
  {"type": "session", "session_id"}  Claude 세션이 실제로 생김 (system/init) — 이어 묻기에 씀
  {"type": "delta", "text"}          새 글 조각
  {"type": "note", "text"}           답 밖의 알림 (예: 로컬 컨텍스트를 줄임)
  {"type": "tool", "id", "name", "brief"}  도구를 쓰기 시작함 (Claude 만). 같은 id 가 다시 오면 brief 를 채운 것 (처음엔 인자 없이 옴)
  {"type": "tool_end", "id", "error"}      그 도구의 결과가 돌아옴 — 도구를 쓰는 동안은 글이 안 나오므로 화면이 "찾는 중"을 보인다
  {"type": "done", "cost_usd"}       끝
  {"type": "error", "error"}         실패 (뒤에 done 없음)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx

from .records import tool_brief
from .where import WORKSPACE

BackendName = Literal["claude", "local"]
ContextLevel = Literal["none", "memo", "full"]
DEFAULT_CWD = str(WORKSPACE)


@dataclass
class Turn:
    text: str                                   # 이번 질문
    context: ContextLevel
    cwd: str
    memo: str | None = None                     # context == "memo" 일 때만 채움
    fork_from: str | None = None                # context == "full" 의 원래 Claude 세션
    claude_session_id: str | None = None        # 이미 생긴 세션 (있으면 --resume)
    history: list[dict] = field(default_factory=list)   # [{"role","content"}] 앞 턴 (로컬용)


class Run(Protocol):
    def events(self) -> Iterator[dict]: ...
    def cancel(self) -> None: ...


class ChatBackend(Protocol):
    name: BackendName
    def available(self) -> tuple[bool, str]: ...
    def start(self, turn: Turn) -> Run: ...


# ── Claude Code ──────────────────────────────────────────────

# 비밀값 폴더는 명시 거부 (거부가 허용보다 우선 — AGENT_PRODUCT 실측)
DENIED = ["Read(~/.config/**)", "Grep(~/.config/**)", "Glob(~/.config/**)"]
# 질문 세션이 볼 수 있는 도구 전부 (읽기 전용). 허용 목록만 좁히면 나머지 도구·MCP 정의가 그대로 실려 질문당 $0.26~0.35 (2026-12-12 실측)
TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
QUESTION_MODEL, QUESTION_EFFORT = "opus", "low"     # 12-13 사용자 설정의 model·effortLevel 값 그대로 고정


def claude_cmd(turn: Turn) -> list[str]:
    """질문 하나의 claude 명령. 경로 없는 Read·Grep·Glob 은 디스크 전체를 허용하므로 cwd 로 묶는다."""
    cwd = turn.cwd.rstrip("/")
    cmd = ["claude", "-p", turn.text, "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
    if turn.claude_session_id:
        cmd += ["--resume", turn.claude_session_id]
    elif turn.context == "full" and turn.fork_from:
        cmd += ["--resume", turn.fork_from, "--fork-session"]
    else:
        cmd += ["--session-id", str(uuid.uuid4())]
    if turn.memo:
        cmd += ["--append-system-prompt", "사용자 메모 (참고용 맥락):\n" + turn.memo]
    # 사용자 설정(~/.claude/settings.json)을 안 물려받는다 — 답마다 사용자 훅(토스트·소리, PowerShell)이 돌고 사용자가 /effort 를 바꾸면
    # 질문 세션까지 따라 바뀌었다. 물려받던 model·effort 는 명시 (12-13 소통용 측정: 프로세스 40→10, PowerShell 1→0, $0.0027→$0.0022)
    cmd += ["--setting-sources", "project,local", "--model", QUESTION_MODEL, "--effort", QUESTION_EFFORT]
    cmd += ["--tools", TOOLS, "--strict-mcp-config",
            "--allowedTools", f"Read({cwd}/**)", f"Grep({cwd}/**)", f"Glob({cwd}/**)", "WebSearch", "WebFetch",
            "--disallowedTools", *DENIED]
    return cmd


def parse_stream(lines: Iterator[str]) -> Iterator[dict]:
    """stream-json 줄 → Run 이벤트. 글은 partial 조각(stream_event)으로만 흘리고, 조각이 없던 assistant 글만 통째로.

    도구 (CLI 2.1.34x 실측 2026-12-12): stream_event content_block_start 의 tool_use{id,name,input:{}} → assistant 의 tool_use(전체 input)
    → user 의 tool_result{tool_use_id,is_error}. 앞의 둘을 같은 id 의 `tool` 로, 마지막을 `tool_end` 로 낸다.
    """
    streamed_in_msg = False          # 이번 assistant 메시지에서 조각을 받았나
    any_text = False                 # 지금까지 낸 글이 있나 (블록 사이 줄바꿈용)
    got_result = False
    for line in lines:
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = d.get("type")
        if t == "system" and d.get("subtype") == "init":
            if d.get("session_id"):
                yield {"type": "session", "session_id": d["session_id"]}
        elif t == "stream_event":
            ev = d.get("event") or {}
            et = ev.get("type")
            if et == "message_start":
                streamed_in_msg = False
            elif et == "content_block_start":
                cb = ev.get("content_block") or {}
                if cb.get("type") == "text" and any_text:
                    yield {"type": "delta", "text": "\n\n"}
                elif cb.get("type") == "tool_use" and cb.get("id"):
                    yield {"type": "tool", "id": cb["id"], "name": cb.get("name") or "?", "brief": ""}
            elif et == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    streamed_in_msg = any_text = True
                    yield {"type": "delta", "text": delta["text"]}
        elif t == "assistant":
            content = (d.get("message") or {}).get("content", [])
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_use" and c.get("id"):
                    yield {"type": "tool", "id": c["id"], "name": c.get("name") or "?",
                           "brief": tool_brief(c.get("name") or "", c.get("input") or {})}
                elif not streamed_in_msg and c.get("type") == "text" and c.get("text", "").strip():
                    yield {"type": "delta", "text": ("\n\n" if any_text else "") + c["text"]}
                    any_text = True
            streamed_in_msg = False
        elif t == "user":
            content = (d.get("message") or {}).get("content")
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id"):
                    yield {"type": "tool_end", "id": c["tool_use_id"], "error": bool(c.get("is_error"))}
        elif t == "result":
            got_result = True
            if d.get("is_error") or d.get("subtype") not in (None, "success"):
                yield {"type": "error", "error": str(d.get("result") or d.get("subtype") or "실패")[:1000]}
            else:
                yield {"type": "done", "cost_usd": d.get("total_cost_usd")}
    if not got_result:
        yield {"type": "_no_result"}


class _ClaudeRun:
    def __init__(self, cmd: list[str], cwd: str) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        # 질문 세션이 사용자 자동 메모리에 쓰지 않게 (시험 질문 "내 이름은 ○○"이 MEMORY.md 에 들어갔다 — 2026-12-12 실측)
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        self.p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
        self.cancelled = False
        self._err: list[str] = []
        # stderr 를 따로 비운다 (안 비우면 파이프가 차서 멈출 수 있다)
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        assert self.p.stderr
        for line in self.p.stderr:
            self._err.append(line)
            del self._err[:-40]

    def events(self) -> Iterator[dict]:
        assert self.p.stdout
        for ev in parse_stream(iter(self.p.stdout)):
            if ev["type"] == "_no_result":
                code = self.p.wait()
                if not self.cancelled:
                    tail = "".join(self._err)[-600:].strip()
                    yield {"type": "error", "error": f"Claude Code 가 결과 없이 끝났습니다 (종료 코드 {code}). {tail}".strip()}
                return
            yield ev
        self.p.wait()

    def cancel(self) -> None:
        self.cancelled = True
        if self.p.poll() is not None:
            return
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        def _kill() -> None:
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        threading.Thread(target=_kill, daemon=True).start()


class ClaudeBackend:
    name: BackendName = "claude"

    def available(self) -> tuple[bool, str]:
        if not shutil.which("claude"):
            return False, "claude 명령이 없습니다. Claude Code 를 설치하고 터미널에서 `claude` 로 로그인한 뒤 서버를 다시 켜세요."
        return True, ""

    def start(self, turn: Turn) -> Run:
        return _ClaudeRun(claude_cmd(turn), turn.cwd)


def list_claude_sessions(files=None) -> list[dict]:
    """가지 칠 수 있는 Claude Code 세션 — 세션 파일에서 (monitor 와 같은 session_files). 파일을 못 쓸 때만 `claude agents --json`
    (claude 실행마다 /mnt/c 의 reg.exe 를 띄워서 — session_files 머리말)."""
    from .session_files import default_files
    scan = (files or default_files())()
    rows = scan.rows
    if not scan.ok:
        if not shutil.which("claude"):
            return []
        try:
            out = subprocess.run(["claude", "agents", "--json"], capture_output=True, text=True, timeout=30,
                                 stdin=subprocess.DEVNULL).stdout
            rows = json.loads(out or "[]")
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return []
    return [{"session_id": r.get("sessionId"), "name": r.get("name") or "", "cwd": r.get("cwd") or "",
             "kind": r.get("kind") or ""} for r in rows if r.get("sessionId")]


# ── 로컬 LLM (vLLM) ──────────────────────────────────────────

LOCAL_MODEL = os.environ.get("ASKP_LLM_MODEL", "qwen3.8-27b-redhat-int4")
CTX_LIMIT = 8192
MAX_TOKENS = 2048
LOCAL_SYSTEM = "한국어로 답한다. 모르면 모른다고 말한다."


def default_llm_url() -> str:
    if os.environ.get("ASKP_LLM_URL"):
        return os.environ["ASKP_LLM_URL"].rstrip("/")
    try:
        ip = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout.split()[0]
    except (OSError, IndexError, subprocess.TimeoutExpired):
        ip = "127.0.0.1"
    return f"http://{ip}:8002/v1"


def _estimate_tokens(messages: list[dict]) -> int:
    # 넉넉하게 잡는다: 한글은 글자당 1토큰 가까이, 영문은 3~4글자당 1토큰
    n = 0
    for m in messages:
        s = m["content"]
        ascii_n = sum(1 for ch in s if ord(ch) < 128)
        n += (len(s) - ascii_n) + ascii_n // 3 + 8
    return n


class _LocalRun:
    def __init__(self, backend: "LocalBackend", turn: Turn) -> None:
        self.b, self.turn = backend, turn
        self.cancelled = False
        self._resp: httpx.Response | None = None

    def _messages(self, drop: int) -> list[dict]:
        sys_text = LOCAL_SYSTEM + (("\n\n사용자 메모 (참고용 맥락):\n" + self.turn.memo) if self.turn.memo else "")
        hist = self.turn.history[drop:]
        return [{"role": "system", "content": sys_text}, *hist, {"role": "user", "content": self.turn.text}]

    def _count(self, messages: list[dict]) -> int:
        try:
            r = httpx.post(self.b.base_url.removesuffix("/v1") + "/tokenize",
                           json={"model": LOCAL_MODEL, "messages": messages}, timeout=5)
            if r.status_code == 200 and "count" in r.json():
                return int(r.json()["count"])
        except (httpx.HTTPError, ValueError):
            pass
        return _estimate_tokens(messages)

    def _fit(self, start_drop: int = 0) -> tuple[list[dict], int]:
        budget = CTX_LIMIT - MAX_TOKENS
        drop = start_drop
        while True:
            msgs = self._messages(drop)
            if drop >= len(self.turn.history) or self._count(msgs) <= budget:
                return msgs, drop
            drop += 2 if drop + 2 <= len(self.turn.history) else 1

    def events(self) -> Iterator[dict]:
        msgs, drop = self._fit()
        for attempt in range(2):
            if drop:
                yield {"type": "note", "text": f"컨텍스트 {CTX_LIMIT:,} 토큰을 넘어 앞 대화 {drop}개를 빼고 보냈습니다."}
            body = {"model": LOCAL_MODEL, "messages": msgs, "stream": True, "temperature": 0.3, "max_tokens": MAX_TOKENS,
                    "chat_template_kwargs": {"enable_thinking": False}}
            try:
                with httpx.stream("POST", self.b.base_url + "/chat/completions", json=body,
                                  timeout=httpx.Timeout(10, read=300)) as r:
                    self._resp = r
                    if r.status_code == 400 and attempt == 0:
                        msg = r.read().decode("utf-8", "replace")
                        if "maximum context length" in msg and drop < len(self.turn.history):
                            msgs, drop = self._fit(drop + 2)
                            continue
                        yield {"type": "error", "error": f"로컬 LLM 거절 (400): {msg[:400]}"}
                        return
                    if r.status_code != 200:
                        yield {"type": "error", "error": f"로컬 LLM 오류 {r.status_code}: {r.read().decode('utf-8', 'replace')[:400]}"}
                        return
                    for line in r.iter_lines():
                        if self.cancelled:
                            return
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            ch = json.loads(data)["choices"][0]
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue
                        piece = (ch.get("delta") or {}).get("content")
                        if piece:
                            yield {"type": "delta", "text": piece}
                yield {"type": "done", "cost_usd": None}
                return
            except httpx.HTTPError as e:
                if self.cancelled:
                    return
                yield {"type": "error", "error": f"로컬 LLM 연결 실패 ({self.b.base_url}): {e}. {LocalBackend.HOWTO}"}
                return

    def cancel(self) -> None:
        self.cancelled = True
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:  # noqa: BLE001 — 닫기 실패는 무시 (이미 닫힘)
                pass


class LocalBackend:
    name: BackendName = "local"
    HOWTO = ("켜는 법: OpenAI 호환 서버(vLLM 등)를 띄우고 ASKP_LLM_URL(기본 http://<이 머신 IP>:8002/v1)·"
              "ASKP_LLM_MODEL 을 맞춘 뒤 서버를 다시 켜세요. 안 쓰면 그대로 두어도 됩니다 — 이 선택지만 잠깁니다.")

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or default_llm_url()).rstrip("/")

    def available(self) -> tuple[bool, str]:
        try:
            r = httpx.get(self.base_url + "/models", timeout=2)
            if r.status_code == 200:
                return True, ""
            return False, f"로컬 LLM 이 응답 {r.status_code} 를 냈습니다 ({self.base_url}). {self.HOWTO}"
        except httpx.HTTPError:
            return False, f"로컬 LLM 이 꺼져 있습니다 ({self.base_url}). {self.HOWTO}"

    def start(self, turn: Turn) -> Run:
        return _LocalRun(self, turn)


# ── 가짜 (화면 개발·테스트) ──────────────────────────────────

class _FakeRun:
    def __init__(self, backend: "FakeBackend", turn: Turn) -> None:
        self.b, self.turn = backend, turn
        self._stop = threading.Event()

    def events(self) -> Iterator[dict]:
        q = self.turn.text
        if self.b.name == "claude":
            yield {"type": "session", "session_id": self.turn.claude_session_id or str(uuid.uuid4())}
        # 질문 안의 표식으로 동작을 고른다: [n=글자수] [delay=초] [error] [tool=이름:초] (여러 번 — 글 전에 차례로 도구를 쓴다)
        n = _marker(q, "n", int, 60 + (sum(map(ord, q)) % 140))
        delay = _marker(q, "delay", float, self.b.delay)
        for i, (tname, secs) in enumerate(re.findall(r"\[tool=(\w+):([0-9.]+)\]", q)):
            tid = f"fake-tool-{uuid.uuid4().hex[:8]}"
            yield {"type": "tool", "id": tid, "name": tname, "brief": ""}
            yield {"type": "tool", "id": tid, "name": tname, "brief": f"가짜 {tname} 인자 {i + 1}"}
            if self._stop.wait(float(secs)):
                return
            yield {"type": "tool_end", "id": tid, "error": False}
        prior = sum(1 for m in self.turn.history if m["role"] == "user")
        ctx = {"none": "맥락 없음", "memo": "메모 맥락", "full": "전체 맥락"}[self.turn.context]
        head = f"[가짜 {self.b.name} · {ctx} · 앞 질문 {prior}개 기억] '{q[:30]}'에 대한 답: "
        body = head + "".join("가나다라마바사아자차카타파하 "[i % 15] for i in range(max(0, n - len(head))))
        step = 4
        for i in range(0, len(body), step):
            if self._stop.wait(delay):
                return
            if "[error]" in q and i >= len(body) // 2:
                yield {"type": "error", "error": "가짜 실행기 오류 ([error] 표식)"}
                return
            yield {"type": "delta", "text": body[i:i + step]}
        yield {"type": "done", "cost_usd": 0.0 if self.b.name == "claude" else None}

    def cancel(self) -> None:
        self._stop.set()


def _marker(text: str, key: str, cast, default):
    m = re.search(rf"\[{key}=([0-9.]+)\]", text)
    return cast(m.group(1)) if m else default


class FakeBackend:
    def __init__(self, name: BackendName, *, ok: bool = True, reason: str = "", delay: float = 0.05) -> None:
        self.name, self.ok, self.reason, self.delay = name, ok, reason, delay
        self.turns: list[Turn] = []       # 테스트가 들여다봄

    def available(self) -> tuple[bool, str]:
        return (True, "") if self.ok else (False, self.reason or f"가짜 {self.name} 꺼짐")

    def start(self, turn: Turn) -> Run:
        self.turns.append(turn)
        return _FakeRun(self, turn)


def fake_backends() -> dict[str, ChatBackend]:
    """ASKP_FAKE=1 용. ASKP_FAKE_LOCAL=off 면 로컬을 꺼진 것으로 (화면 잠금 확인용)."""
    local_ok = os.environ.get("ASKP_FAKE_LOCAL", "on") != "off"
    return {"claude": FakeBackend("claude"),
            "local": FakeBackend("local", ok=local_ok, reason="가짜 로컬 꺼짐 (ASKP_FAKE_LOCAL=off). " + LocalBackend.HOWTO)}


def fake_sessions() -> list[dict]:
    return [{"session_id": "00000000-0000-4000-8000-000000000001", "name": "가짜 세션 (side_projects)",
             "cwd": DEFAULT_CWD, "kind": "interactive"}]


def real_backends() -> dict[str, ChatBackend]:
    return {"claude": ClaudeBackend(), "local": LocalBackend()}

