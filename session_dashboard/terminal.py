"""터미널에서 연 세션이 multi-session 스킬을 부른 자리 찾기 — 세션 기록(jsonl)을 늘어난 만큼만 훑는다. LLM 0.

모니터는 task 파일에 적힌 세션만 본다. 터미널에서 연 대화형 세션이 multi-session 스킬을 부르고 task 파일 없이 서브에이전트로 일을 나누면
화면에 아무것도 안 나왔다 (12-13 바자르 세션 c2128b4c: 담당자 다섯·통합전략 여섯). 그래서 스킬 호출 자체를 찾는다.

- 찾는 줄: assistant `tool_use` 중 `name == "Skill"` 이고 `input.skill == "multi-session"` **정확히 일치**.
  ✗ 문자열 "multi-session" 이 든 줄을 다 잡으면 skill-craft 호출의 args 에 그 낱말이 있는 세션이 엉뚱하게 잡힌다 (12-12 e6ccdc8c 두 건).
- bg 세션(줄에 `sessionKind: "bg"` — 12-13 CLI 2.1.346 실측)은 터미널 세션이 아니라 뺀다.
- 같은 세션이 Bash 로 직접 `claude --bg … -n <이름>` 을 부른 자리도 적어 둔다 (스킬 도구 sessions.py 로 띄우면 task 파일에 적혀 task 쪽으로 간다).
- 파일마다 읽은 위치를 기억하고 늘어난 끝만 읽는다. 처음엔 파일 전체를 한 번 (8MB 씩) — 바이트에서 낱말을 먼저 찾고 맞는 줄만 JSON 으로 푼다.
  `~/.claude/projects` 715개·2.5GB 전체 훑기 2.1초 (12-13 측정, 디스크 캐시 있음). 최근 LOOKBACK 안에 고친 파일만 본다.
"""
from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from .records import iso

LOOKBACK = 7 * 86400            # 이보다 오래 안 고친 기록은 안 본다 (끝난 지 오래된 대화)
BLOCK = 8 * 1024 * 1024
SKILL_NEEDLE = b'"multi-session"'
BG_NEEDLE = b"--bg"
ARGS_CHARS = 600
BG_CMD = re.compile(r"(?:^|[\s;&|(])claude\s+(?:[^;&|\n]*?\s)?--bg\b")


@dataclass
class SkillCall:
    session_id: str
    at: float
    args: str
    tool_use_id: str


@dataclass
class BgSpawn:
    session_id: str
    at: float
    name: str


@dataclass
class _File:
    offset: int = 0
    calls: list[SkillCall] = field(default_factory=list)
    spawns: list[BgSpawn] = field(default_factory=list)
    first_text: str | None = None


def bg_name(command: str) -> str | None:
    """`claude --bg … -n <이름>` 의 이름 (없거나 모양이 다르면 None)."""
    if not BG_CMD.search(command or ""):
        return None
    seg = command[BG_CMD.search(command).start():].split("\n", 1)[0]
    try:
        toks = shlex.split(seg)
    except ValueError:
        toks = seg.split()
    for i, tk in enumerate(toks):
        if tk in ("-n", "--name") and i + 1 < len(toks):
            return toks[i + 1]
        if tk.startswith("--name="):
            return tk.split("=", 1)[1]
    return None


def parse_hits(line: bytes) -> tuple[list[SkillCall], list[BgSpawn]]:
    """한 줄 → (스킬 호출, bg 띄우기). bg 세션의 줄·다른 줄은 빈 결과."""
    try:
        d = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return [], []
    if not isinstance(d, dict) or d.get("type") != "assistant" or d.get("sessionKind") == "bg":
        return [], []
    sid, at = d.get("sessionId") or "", iso(d.get("timestamp")) or 0.0
    calls, spawns = [], []
    for c in (d.get("message") or {}).get("content") or []:
        if not isinstance(c, dict) or c.get("type") != "tool_use":
            continue
        inp = c.get("input") if isinstance(c.get("input"), dict) else {}
        if c.get("name") == "Skill" and inp.get("skill") == "multi-session":
            calls.append(SkillCall(sid, at, str(inp.get("args") or "")[:ARGS_CHARS], c.get("id") or ""))
        elif c.get("name") == "Bash":
            name = bg_name(str(inp.get("command") or ""))
            if name:
                spawns.append(BgSpawn(sid, at, name))
    return calls, spawns


def first_user_text(path: Path, lines: int = 200) -> str:
    """대화의 첫 사람 말 (스킬 args 가 비었을 때 이름표 재료). 하네스가 넣은 `<…>` 글·명령 줄은 건너뛴다."""
    try:
        with open(path, "rb") as f:
            for _ in range(lines):
                ln = f.readline()
                if not ln:
                    break
                if b'"user"' not in ln:
                    continue
                try:
                    d = json.loads(ln)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(d, dict) or d.get("type") != "user" or d.get("isSidechain"):
                    continue
                c = (d.get("message") or {}).get("content")
                texts = [c] if isinstance(c, str) else [x.get("text") or "" for x in c or [] if isinstance(x, dict) and x.get("type") == "text"]
                for s in texts:
                    s = s.strip()
                    if s and not s.startswith("<") and not s.startswith("["):
                        return s[:ARGS_CHARS]
    except OSError:
        pass
    return ""


class SkillScanner:
    """projects_dir/*/*.jsonl (서브에이전트 기록은 한 층 더 아래라 안 걸림) 의 multi-session 호출. scan() 은 모니터 스레드 하나만 부른다."""

    def __init__(self, projects_dir: Path, lookback: float = LOOKBACK) -> None:
        self.projects_dir = Path(projects_dir)
        self.lookback = lookback
        self.files: dict[Path, _File] = {}
        self.scanned_bytes = 0          # 시험·측정용 — 지금까지 읽은 바이트

    def scan(self) -> bool:
        """늘어난 끝만 읽는다. 바뀐 것이 있으면 True."""
        if not self.projects_dir.is_dir():
            return False
        cut, changed = time.time() - self.lookback, False
        for p in self.projects_dir.glob("*/*.jsonl"):
            try:
                st = p.stat()
            except OSError:
                continue
            f = self.files.get(p)
            if f is None:
                if st.st_mtime < cut:
                    continue
                f = self.files[p] = _File()
            if st.st_size < f.offset:               # 잘림·바뀜 → 처음부터
                had = bool(f.calls or f.spawns)
                f = self.files[p] = _File()
                changed |= had
            if st.st_size == f.offset:
                continue
            n_calls = len(f.calls)
            changed |= self._read(p, f, st.st_size) or len(f.calls) != n_calls
            if f.calls and f.first_text is None:
                f.first_text = first_user_text(p)
        for p in [p for p in self.files if not p.exists()]:
            changed |= bool(self.files[p].calls)
            del self.files[p]
        return changed

    def _read(self, p: Path, f: _File, size: int) -> bool:
        found = False
        try:
            with open(p, "rb") as fh:
                fh.seek(f.offset)
                rest = b""
                while f.offset + len(rest) < size:
                    chunk = fh.read(min(BLOCK, size - f.offset - len(rest)))
                    if not chunk:
                        break
                    data = rest + chunk
                    end = data.rfind(b"\n")
                    if end < 0:                     # 아직 줄 끝이 없음 — 덜 쓴 줄은 다음 번에
                        rest = data
                        continue
                    found |= self._lines(data[:end], f)
                    f.offset += end + 1
                    self.scanned_bytes += end + 1
                    rest = data[end + 1:]
        except OSError:
            pass
        return found

    def _lines(self, data: bytes, f: _File) -> bool:
        hit = False
        if SKILL_NEEDLE not in data and BG_NEEDLE not in data:
            return False
        for ln in data.split(b"\n"):
            if (SKILL_NEEDLE in ln and b'"Skill"' in ln) or (BG_NEEDLE in ln and b'"Bash"' in ln):
                calls, spawns = parse_hits(ln)
                f.calls += calls
                f.spawns += spawns
                hit |= bool(calls or spawns)
        return hit

    def sessions(self) -> list[tuple[str, Path, list[SkillCall], list[BgSpawn], str]]:
        """(세션 id, 기록 경로, 스킬 호출들, bg 띄우기들, 첫 사람 말) — 스킬을 부른 세션만."""
        out = []
        for p, f in self.files.items():
            if f.calls:
                out.append((p.stem, p, sorted(f.calls, key=lambda c: c.at), sorted(f.spawns, key=lambda s: s.at), f.first_text or ""))
        return out
