"""가짜 `claude` — 터미널 칸 E2E·캡처용 (`ASKP_FAKE=1`). 진짜 claude 를 부르지 않는다.

  python -m session_dashboard.fake_term attach <id>     raw 모드 에코 화면: 첫 줄에 id·창 크기, 줄마다 "받음: …", 창이 바뀌면 "[크기 c×r]",
                                                `/exit` 이면 끝 (코드 0). SIGHUP 이면 그냥 끝 (진짜 attach 처럼)
  python -m session_dashboard.fake_term --bg -n <이름>  진짜와 같은 모양으로 id 를 찍고 끝. ASKP_FAKE_BUNDLE 이 있으면 가짜 묶음의
                                                extra_agents.json 에 bg 세션 줄을, projects/ 에 기록 파일을 만든다 → 총보에 보임
"""
from __future__ import annotations

import codecs
import json
import os
import signal
import sys
import termios
import time
import tty
import uuid
from pathlib import Path


def _w(s: str) -> None:
    os.write(1, s.encode("utf-8"))


def _typed_log(bg_id: str, line: str) -> None:
    """가짜 묶음이 있으면 받은 줄을 typed.jsonl 에 — 허브 E2E 가 '세션에 실제로 들어갔나'를 본다 (Esc 는 [ESC] 로 남김)."""
    bundle = os.environ.get("ASKP_FAKE_BUNDLE")
    if bundle:
        with open(Path(bundle) / "typed.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": bg_id, "line": line, "at": time.time()}, ensure_ascii=False) + "\n")


PROMPT = "❯\u00a0"                     # 진짜 입력 칸 머리 (12-19 측정) — term.input_draft 가 이걸 찾는다
HINT = "\x1b[2mTry \"…\"\x1b[22m"       # 빈 칸 안내는 흐린 글 (진짜와 같은 모양)


def _draft_path(bg_id: str) -> Path | None:
    """쓰던 글은 세션 쪽에 남는다 — 다른 곳에서 붙어도 같은 글이 보인다 (진짜 bg 세션처럼, 12-19 측정)."""
    bundle = os.environ.get("ASKP_FAKE_BUNDLE")
    return Path(bundle) / f"draft-{bg_id}.txt" if bundle else None


def _draft(bg_id: str, text: str | None = None) -> str:
    p = _draft_path(bg_id)
    if p is None:
        return ""
    if text is not None:
        p.write_text(text, encoding="utf-8")
        return text
    return p.read_text(encoding="utf-8") if p.exists() else ""


# 권한 창이 떠 있으면 입력 칸 대신 고르는 목록이 그려진다 — 시험이 `dialog-<id>` 파일로 켠다 (숫자 키가 선택지를 고르는 화면)
DIALOG = "Do you want to proceed?\r\n  1. Yes\r\n  2. No\r\n"


def _dialog(bg_id: str) -> bool:
    bundle = os.environ.get("ASKP_FAKE_BUNDLE")
    return bool(bundle) and (Path(bundle) / f"dialog-{bg_id}").exists()


def attach(bg_id: str) -> int:
    def size() -> str:
        try:
            c, r = os.get_terminal_size(0)
            return f"{c}×{r}"
        except OSError:
            return "?"

    old = termios.tcgetattr(0)
    tty.setraw(0)
    signal.signal(signal.SIGWINCH, lambda *_: _w(f"\r\n[크기 {size()}]\r\n{PROMPT}"))
    line = _draft(bg_id)
    _w(f"\x1b[2J\x1b[H\x1b[1m가짜 claude attach {bg_id}\x1b[0m — 창 {size()}\r\n"
       f"글을 넣고 Enter → '받음:' 으로 돌려줌 · /exit 끝\r\n" + (DIALOG if _dialog(bg_id) else f"{PROMPT}{line or HINT}"))
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    try:
        while True:
            try:
                b = os.read(0, 4096)
            except OSError:
                return 0
            if not b:
                return 0
            for ch in dec.decode(b):
                if ch == "\r":
                    _w(f"\r\n받음: {line}\r\n")
                    _typed_log(bg_id, line)
                    if line == "/exit":
                        return 0
                    line = ""
                    _w(PROMPT)
                elif ch == "\x7f":
                    if line:
                        line = line[:-1]
                        _w("\b \b")
                elif ch == "\x03":
                    line = ""
                    _w(f"^C\r\n{PROMPT}")
                elif ch == "\x1b":
                    _typed_log(bg_id, "[ESC]")      # 진짜 권한 창에선 거절 (12-15 시범 뒤 확인할 것)
                    _w(f"^[\r\n{PROMPT}")
                elif ord(ch) < 32:
                    continue
                else:
                    if not line:
                        _w(f"\r{PROMPT}\x1b[K")      # 빈 칸 안내(흐린 글)를 지우고 쓴다 — 진짜처럼
                    line += ch
                    _w(ch)
            _draft(bg_id, line)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)


def launch(name: str) -> int:
    sid = str(uuid.uuid4())
    bg_id = sid[:8]
    bundle = os.environ.get("ASKP_FAKE_BUNDLE")
    if bundle:
        from .fake_monitor import CWD, FOLDER, register_extra
        register_extra(Path(bundle), {"pid": os.getpid(), "id": bg_id, "cwd": CWD, "kind": "background",
                                      "startedAt": int(time.time() * 1000), "sessionId": sid, "name": name,
                                      "status": "idle", "state": "blocked"})
        rec = Path(bundle) / "projects" / FOLDER / f"{sid}.jsonl"
        rec.write_text(json.dumps({"type": "ai-title", "aiTitle": f"{name} (가짜 새 세션)", "sessionId": sid},
                                  ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"backgrounded · {bg_id} · {name} (idle — send a prompt to start)")
    print(f"  claude attach {bg_id}    open in this terminal")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "attach":
        return attach(argv[1])
    if len(argv) >= 3 and argv[0] == "--bg" and argv[1] == "-n":
        rest = argv[3:]                         # '새 작업': [--model m] [--permission-mode p] [--append-system-prompt s] [첫 지시]
        while rest[:1] and rest[0] in ("--model", "--effort", "--permission-mode", "--append-system-prompt") and len(rest) >= 2:
            rest = rest[2:]
        if len(rest) <= 1 and not (rest and rest[0].startswith("-")):
            log = os.environ.get("ASKP_FAKE_LAUNCH_LOG")       # 시험이 받은 인자를 본다
            if log:
                with open(log, "a", encoding="utf-8") as f:
                    f.write(json.dumps(argv, ensure_ascii=False) + "\n")
            return launch(argv[2])
    print(f"가짜 claude: 모르는 인자 {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
