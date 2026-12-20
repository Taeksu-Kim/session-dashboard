"""터미널 칸 — 서버 PTY ↔ WebSocket ↔ 브라우저 xterm.js 로 진짜 Claude Code 화면에 붙는다.

붙는 대상은 bg 세션뿐: PTY 로 띄우는 명령은 고정 두 가지다.
  `claude attach <id>`          id = 8자 소문자 16진수 (`claude agents --json` 의 bg id, task 총보에 있는 것만)
  `claude --bg -n <이름>`        "새 세션"·"새 작업" — PTY 가 아니라 한 번 돌려 id 를 받고, 그 id 로 attach
                                 "새 작업"은 [--model sonnet|haiku|opus] [--permission-mode auto|manual] [첫 지시] 를 더할 수 있다
브라우저가 보낸 문자열을 명령줄에 그대로 쓰지 않는다 — id·이름은 아래 정규식으로만 통과, 인자는 리스트로(셸 없음).
탭을 닫거나 끊으면 attach 프로세스(그 프로세스 그룹)만 끝낸다. bg 세션은 계속 돈다 (2026-12-12 실측: SIGHUP 0.01초에 attach 끝, 세션 그대로).

WebSocket 보안은 세 겹: guard.LocalOnly(Host 허용 목록 + Origin 필수·같은 출처) + 이 모듈의 토큰(서버 시작 때 무작위,
화면 HTML 에만 실림) + 대상 id 가 총보에 있는 bg 세션인지. 동시 PTY 상한 MAX_TERMS.
"""
from __future__ import annotations

import fcntl
import hmac
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

ID_RE = re.compile(r"[0-9a-f]{8}")
NAME_RE = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣_.-]{0,39}")
LAUNCH_ID = re.compile(r"claude attach ([0-9a-f]{8})\b|backgrounded\s+\S\s+([0-9a-f]{8})\b")
MAX_TERMS = 4
LAUNCH_TIMEOUT = 60.0
MODELS = ("sonnet", "haiku", "opus")            # '새 작업' 모델 — 이 별칭만 명령줄에 간다 (없으면 세션 기본)
EFFORTS = ("low", "medium", "high", "xhigh")   # '새 작업' effort — 비우면 세션 기본(medium). 관리 세션은 비우면 xhigh (multi-session routing.md: 판단·설계)
MODES = ("auto", "manual")                      # '새 작업' 권한 모드 — 작업 세션(sessions.py)과 같은 auto 가 기본 (모드가 다르면 세션 간 메시지가 승인 대기)
PROMPT_MAX = 4000
DELIVER_READY = 8.0             # 붙은 뒤 화면이 그려지길 기다리는 상한 (시범: 첫 화면까지 약 3~6초)
DELIVER_AFTER = 2.0             # 넣은 뒤 반응을 읽는 시간 (기록용)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-B]|\x1b[=>]|\r")


def _plain(b: bytes) -> str:
    return _ANSI.sub("", b.decode("utf-8", "replace"))


_PROMPT = "❯\u00a0".encode()      # 입력 칸 머리 — ❯ + NBSP (12-19 빈 시험 세션 attach 화면에서 확인)
_TOK = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])|([\r\n])|(\x1b.)|([^\x1b\r\n]+)")


def input_draft(screen: bytes) -> str | None:
    """attach 첫 화면에서 입력 칸에 쓰던 글 — 비었으면 "", 입력 칸을 못 찾으면 None.
    빈 칸은 ❯ 뒤에 흐린 글(ESC[2m)로 'Try "…"' 안내가 오고, 쓰던 글은 흐리지 않은 글로 온다 (12-19 측정 — 다른 곳에서 attach 한 사람이
    Enter 없이 친 글이 이 화면에 그대로 보임). 화면이 넣는 글이 사람이 쓰던 글 뒤에 붙어 섞이지 않게 넣기 전에 본다 (structure.md §4 ③)."""
    i = screen.rfind(_PROMPT)
    if i < 0:
        return None
    rest = screen[i + len(_PROMPT):].decode("utf-8", "replace")
    out, dim = [], False
    for m in _TOK.finditer(rest):
        params, final, nl, esc, text = m.groups()
        if nl or esc:
            break
        if final == "m":
            for x in (params or "0").split(";"):
                if x in ("", "0", "22"):
                    dim = False
                elif x == "2":
                    dim = True
        elif final == "C":
            out.append(" " * int(params or 1)) if not dim else None
        elif final:
            break
        elif text and not dim:
            out.append(text)
    return "".join(out).strip()


def typed(text: str) -> bytes:
    """사람이 친 한 줄로 — 제어 문자(ESC 등)는 빼고 줄바꿈은 ' / ' (Enter 가 중간에 들어가 일찍 보내지 않게)."""
    t = "".join(ch for ch in text if ch >= " " or ch == "\n")
    return " / ".join(x.strip() for x in t.splitlines() if x.strip()).encode("utf-8")


class TermError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def valid_id(s) -> bool:
    return isinstance(s, str) and ID_RE.fullmatch(s) is not None


def valid_name(s) -> bool:
    return isinstance(s, str) and NAME_RE.fullmatch(s) is not None


def check_prompt(s) -> str | None:
    """첫 지시 — 없으면 None. 명령줄의 마지막 인자로 가므로 '-' 로 시작하면 옵션으로 읽힌다 → 거부 (셸은 없음)."""
    if s is None or (isinstance(s, str) and not s.strip()):
        return None
    if not isinstance(s, str):
        raise TermError(400, "첫 지시는 글이어야 합니다")
    s = s.strip()
    if len(s) > PROMPT_MAX:
        raise TermError(400, f"첫 지시는 {PROMPT_MAX}자까지입니다")
    if "\x00" in s:
        raise TermError(400, "첫 지시에 쓸 수 없는 글자가 있습니다")
    if s.startswith("-"):
        raise TermError(400, "첫 지시는 '-' 로 시작할 수 없습니다 (명령 옵션으로 읽힘) — 앞에 글을 붙이세요")
    return s


def parse_launch(out: str) -> str | None:
    """`claude --bg -n <이름>` 출력에서 id (2.1.346 실측: 'backgrounded · 7ebfdd64 · 이름 (idle — …)' + 'claude attach 7ebfdd64')."""
    m = LAUNCH_ID.search(out)
    return (m.group(1) or m.group(2)) if m else None


def _clamp(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


class Pty:
    """프로세스 하나 + PTY 마스터 fd. 자식은 새 세션의 리더이고 PTY 를 제어 터미널로 잡는다 (창 크기 → SIGWINCH)."""

    def __init__(self, argv: list[str], cwd: str, env: dict[str, str], cols: int, rows: int) -> None:
        self.argv = argv
        master, slave = os.openpty()
        self._winsize(master, cols, rows)
        try:
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env,
                                         start_new_session=True, close_fds=True,
                                         preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.fd = master
        os.set_blocking(master, False)
        self.cols, self.rows = cols, rows
        self._closed = False
        self._lock = threading.Lock()
        self.tail = b""                 # 최근 출력 (화면 칸이 붙어 있는 동안 deliver 가 입력 칸을 보려고 — 12-20)

    @staticmethod
    def _winsize(fd: int, cols: int, rows: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def resize(self, cols, rows) -> None:
        cols, rows = _clamp(cols, 10, 500, self.cols), _clamp(rows, 2, 300, self.rows)
        if (cols, rows) != (self.cols, self.rows) and not self._closed:
            self.cols, self.rows = cols, rows
            self._winsize(self.fd, cols, rows)

    def write(self, data: bytes) -> None:
        if self._closed or not data:
            return
        view = memoryview(data)
        end = time.time() + 2.0
        while view and time.time() < end:           # 큰 붙여넣기: 마스터 버퍼가 차면 잠깐 기다린다
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                time.sleep(0.01)
            except OSError:
                return

    def read(self) -> bytes | None:
        """읽을 것 / b"" 지금 없음 / None 끝 (자식이 PTY 를 닫음 — EIO)."""
        try:
            b = os.read(self.fd, 65536)
            if b:
                self.tail = (self.tail + b)[-65536:]
            return b
        except BlockingIOError:
            return b""
        except OSError:
            return None

    def exit_code(self) -> int | None:
        return self.proc.poll()

    def close(self) -> int | None:
        """attach 프로세스 그룹만 끝낸다: SIGHUP → (1초) SIGTERM → (1초) SIGKILL. bg 세션 자체는 건드리지 않는다."""
        with self._lock:
            if self._closed:
                return self.proc.returncode
            self._closed = True
        for sig, wait in ((signal.SIGHUP, 1.0), (signal.SIGTERM, 1.0), (signal.SIGKILL, 2.0)):
            if self.proc.poll() is not None:
                break
            try:
                os.killpg(self.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                self.proc.wait(wait)
            except subprocess.TimeoutExpired:
                continue
        try:
            os.close(self.fd)
        except OSError:
            pass
        return self.proc.poll()


class TermManager:
    """claude: 명령 앞부분 (진짜 ['/…/claude'], 가짜 [python, -m, session_dashboard.fake_term]). None 이면 잠김(reason)."""

    def __init__(self, claude: list[str] | None, cwd: Path | str, *, reason: str = "", max_terms: int = MAX_TERMS,
                 env_extra: dict[str, str] | None = None) -> None:
        self.claude = claude
        self.cwd = str(cwd)
        self.reason = reason if claude is None else ""
        self.max_terms = max_terms
        self.env_extra = env_extra or {}
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.live: set[Pty] = set()
        self.launched: dict[str, str] = {}      # 이 서버가 띄운 id → 이름 (총보가 아직 못 읽었어도 붙을 수 있게)
        self.closing = False

    @classmethod
    def real(cls, cwd: Path | str) -> "TermManager":
        exe = shutil.which("claude")
        if not exe:
            return cls(None, cwd, reason="claude 명령이 없습니다 — Claude Code 를 설치하고 로그인한 뒤 서버를 다시 띄우세요")
        return cls([exe], cwd)

    @classmethod
    def fake(cls, cwd: Path | str, bundle: Path | None) -> "TermManager":
        extra = {"ASKP_FAKE_BUNDLE": str(bundle)} if bundle else {}
        return cls([sys.executable, "-m", "session_dashboard.fake_term"], cwd,
                   env_extra={**extra, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})

    def check_token(self, t) -> bool:
        return isinstance(t, str) and hmac.compare_digest(t.encode(), self.token.encode())

    def status(self) -> dict:
        with self.lock:
            live = len(self.live)
        return {"ok": self.claude is not None, "reason": self.reason, "live": live, "max": self.max_terms, "cwd": self.cwd}

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ASKP_")}
        env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": env.get("LANG") or "C.UTF-8"})
        env.update(self.env_extra)
        return env

    def open(self, bg_id: str, cols, rows) -> Pty:
        if self.claude is None:
            raise TermError(503, self.reason)
        if not valid_id(bg_id):
            raise TermError(400, "세션 id 는 8자 16진수여야 합니다")
        cols, rows = _clamp(cols, 10, 500, 100), _clamp(rows, 2, 300, 30)
        with self.lock:
            if self.closing:
                raise TermError(503, "서버가 내려가는 중입니다")
            if len(self.live) >= self.max_terms:
                raise TermError(429, f"동시에 열 수 있는 터미널은 {self.max_terms}개입니다 — 다른 탭의 터미널을 먼저 끊으세요")
            p = Pty([*self.claude, "attach", bg_id], self.cwd, self._env(), cols, rows)
            self.live.add(p)
        return p

    def release(self, p: Pty) -> int | None:
        code = p.close()
        with self.lock:
            self.live.discard(p)
        return code

    def launch(self, name: str, prompt: str | None = None, model: str | None = None, mode: str | None = None,
               system: str | None = None, effort: str | None = None) -> str:
        """`claude --bg -n <이름> [--model m] [--permission-mode p] [첫 지시]` 를 한 번 돌려 새 bg 세션 id 를 받는다
        (프롬프트 없이 띄우면 idle 로 기다림 — 12-12 실측). 모델·모드는 정해 둔 값만, 첫 지시는 check_prompt 를 지난 것만."""
        if self.claude is None:
            raise TermError(503, self.reason)
        if not valid_name(name):
            raise TermError(400, "이름은 글자·숫자로 시작하고 글자·숫자·_ . - 만, 40자까지 (빈칸 없음)")
        if model is not None and model not in MODELS:
            raise TermError(400, f"모델은 {', '.join(MODELS)} 중 하나 (빈 값 = 세션 기본)")
        if effort is not None and effort not in EFFORTS:
            raise TermError(400, f"effort 는 {', '.join(EFFORTS)} 중 하나 (빈 값 = 세션 기본)")
        if mode is not None and mode not in MODES:
            raise TermError(400, f"권한 모드는 {', '.join(MODES)} 중 하나")
        prompt = check_prompt(prompt)
        argv = [*self.claude, "--bg", "-n", name]
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        if mode:
            argv += ["--permission-mode", mode]
        if system:                                  # 화면이 정한 고정 지시(관리 세션) — 사람 글이 아니라 서버가 만든 글만
            if "\x00" in system or len(system) > 8000:
                raise TermError(400, "덧붙일 지시가 너무 깁니다")
            argv += ["--append-system-prompt", system]
        if prompt:
            argv.append(prompt)
        try:
            p = subprocess.run(argv, cwd=self.cwd, env=self._env(), capture_output=True,
                               text=True, timeout=LAUNCH_TIMEOUT, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TermError(502, f"새 세션이 {LAUNCH_TIMEOUT:.0f}초 안에 뜨지 않았습니다") from None
        except OSError as e:
            raise TermError(502, f"새 세션을 띄우지 못했습니다: {e}") from None
        bg_id = parse_launch(p.stdout + "\n" + p.stderr) if p.returncode == 0 else None
        if not bg_id:
            tail = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [""]
            raise TermError(502, f"새 세션을 띄우지 못했습니다 (코드 {p.returncode}): {tail[0][:200]}")
        with self.lock:
            self.launched[bg_id] = name
        return bg_id

    def attached(self, bg_id: str) -> bool:
        """화면의 터미널 칸이 지금 이 세션에 붙어 있나 (보내기와 같은 세션에 두 곳이 동시에 입력하지 않게)."""
        with self.lock:
            return any(p.argv[-1] == bg_id and not p._closed for p in self.live)

    def deliver(self, bg_id: str, chunks: list[bytes], *, ready: float = DELIVER_READY, after: float = DELIVER_AFTER,
                check_draft: bool = False) -> dict:
        """bg 세션에 붙어 입력을 넣고 바로 뗀다 — 안건 답·승인·새 지시 (12-15 시범: 권한 대기에 Enter → 4초 안에 실행,
        턴 끝 대기에 글 + Enter 넣고 바로 떼도 세션이 혼자 처리). 화면이 그려질 때까지(출력이 0.8초 조용) 기다린 뒤 넣는다.
        돌려주는 것: {"ok", "screen"(끝 400자, 제어 문자 뺀 것), "reason"}. 실패해도 예외 대신 ok=False — 부르는 쪽이 task 파일엔 이미 썼다."""
        with self.lock:
            held = next((p for p in self.live if p.argv[-1] == bg_id and not p._closed), None)
        if held is not None:
            # 화면 터미널 칸이 이 세션에 붙어 있음 — 예전엔 거절해 카드 답이 안 들어가고 같은 질문이 다시 떴다 (12-20 주식 관리 세션 7건).
            # 그 연결로 넣는다. 출력은 칸이 읽어 가니 최근 출력 꼬리로 입력 칸을 보고, 쓰던 글이 보일 때만 넣지 않는다
            if check_draft:
                d = input_draft(held.tail)
                if d:
                    return {"ok": False, "screen": _plain(held.tail)[-400:], "draft": d[:80],
                            "reason": f"화면 터미널 칸 입력 칸에 쓰던 글이 있어 넣지 않았습니다 (\"{d[:24]}{'…' if len(d) > 24 else ''}\") — 거기서 보내거나 지운 뒤 다시"}
            for c in chunks:
                held.write(c)
                time.sleep(0.4)
            return {"ok": True, "screen": _plain(held.tail)[-400:], "reason": "화면 터미널 칸으로 넣음"}
        try:
            p = self.open(bg_id, 120, 40)
        except TermError as e:
            return {"ok": False, "screen": "", "reason": e.reason}
        buf = b""
        try:
            end, quiet_since = time.time() + ready, time.time()
            while time.time() < end:
                b = p.read()
                if b is None:
                    return {"ok": False, "screen": _plain(buf), "reason": "attach 가 바로 끝났습니다 — 세션이 없거나 끝났습니다"}
                if b:
                    buf += b
                    quiet_since = time.time()
                elif buf and time.time() - quiet_since > 0.8:
                    break
                else:
                    time.sleep(0.05)
            if check_draft:
                d = input_draft(buf)
                if d is None:       # 입력 칸이 안 보임 = 권한 창·선택지가 떠 있거나 화면 모양이 바뀜 — 글자(숫자)가 선택지를 고를 수 있어 넣지 않는다 (12-19 끝 검토 A6)
                    return {"ok": False, "screen": _plain(buf)[-400:],
                            "reason": "그 세션 화면에서 입력 칸을 못 찾아 넣지 않았습니다 — 권한 창·선택지가 떠 있거나 화면 모양이 바뀌었습니다. 터미널(T)에서 보고 넣으세요"}
                if d:
                    return {"ok": False, "screen": _plain(buf)[-400:], "draft": d[:80],
                            "reason": f"그 세션 입력 칸에 쓰던 글이 있어 넣지 않았습니다 (\"{d[:24]}{'…' if len(d) > 24 else ''}\") — "
                                      "누가 터미널에서 붙어 쓰는 중일 수 있습니다. 거기서 보내거나 지운 뒤 다시"}
            for c in chunks:
                p.write(c)
                time.sleep(0.4)
            end = time.time() + after
            while time.time() < end:
                b = p.read()
                if b is None:
                    break
                buf += b or b""
                if not b:
                    time.sleep(0.05)
            return {"ok": True, "screen": _plain(buf)[-400:], "reason": ""}
        finally:
            self.release(p)

    def close_all(self) -> None:
        with self.lock:
            self.closing = True
            ps = list(self.live)
        for p in ps:
            self.release(p)
