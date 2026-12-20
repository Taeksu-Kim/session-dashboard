"""살아 있는 Claude Code 세션 목록 — `claude agents --json` 을 실행하지 않고 세션 파일을 직접 읽는다.

`claude` 를 한 번 실행할 때마다 정책 확인으로 `/mnt/c/.../reg.exe` 를 2번 띄우고 /mnt/c 를 200번 넘게 뒤진다 (12-13 strace 실측).
3초마다 돌리면 1시간에 reg.exe 약 2,400회 — C: 끊김의 유력 원인이라 목록은 파일에서 만든다.

- `~/.claude/sessions/<pid>.json` — 세션마다 하나. 죽은 세션 파일이 남는다 (12-13: 105개 중 살아 있는 것 3개).
  살아 있음 = `/proc/<pid>` 가 있고 그 시작 시각(stat 22번째 칸)이 파일의 `procStart` 와 같음 (pid 재사용 대비).
- bg 세션의 상태(working·blocked·done)는 `~/.claude/jobs/<jobId>/state.json` 의 `state` (agents 의 `state` 와 같은 값, 12-13 대조).
  같은 파일의 detail(지금 하는 일 / 끝난 까닭)·intent(첫 지시)도 `jobs` 로 넘긴다 — 상태를 여기서 읽으면 `claude agents` 보충이 필요 없다.
- 내보내는 줄은 `claude agents --json` 과 같은 모양: pid, cwd, kind(interactive·background), startedAt, sessionId, name, status, (bg) id, state.
  바꾸는 칸: kind bg→background, jobId→id, status shell→busy (12-13 같은 시점 대조 35회 — 나머지 칸·살아 있는 목록은 차이 0).
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REQUIRED = ("pid", "sessionId", "procStart", "kind")
# 잠든 bg — 프로세스는 없지만 상태 파일이 끝나지 않은 상태(답 기다림·일하던 중)로 남은 것. bg 감독(daemon)이 내려가면 일꾼이 모두 멈춘다
# (12-19 17:59 실측: roster.json workers {} · 감독 pid 없음 · 관리 세션 둘 state blocked 에 respawnFlags 남음). 붙으면(attach) 다시 뜬다는 게
# Claude Code 쪽 설계로 보이나 확인 안 함. 목록에서 빼면 그 프로젝트가 '끝난 것'으로 접히고 물어 둔 카드도 사라진다 (12-20 "바자르랑 유튜브 쪽은 왜 사라졌지")
ASLEEP_STATES = ("blocked", "working", "idle")
PASS_KEYS = ("cwd", "startedAt", "name", "status", "waitingFor")      # 있으면 그대로 옮기는 칸
KIND = {"bg": "background"}                                           # 파일 kind → agents kind (나머지는 그대로)
STATUS = {"shell": "busy"}                                            # 파일 status → agents status (12-13 대조 35회 중 35회: 셸 명령 중인 세션)


@dataclass(frozen=True)
class SessionScan:
    """한 번 읽은 결과. ok=False 면 파일 방식을 믿을 수 없다 → 모니터가 `claude agents` 로 넘어가고 화면에 problem 을 한 줄로."""
    rows: list[dict]
    ok: bool = True
    problem: str = ""
    files: int = 0
    bg_live: int = 0
    no_state: list[str] = field(default_factory=list)   # 상태 파일을 못 읽은 bg 세션 이름 (보충이 채움)
    jobs: dict = field(default_factory=dict)            # 세션 id → bg 상태 파일 요약 (끝난 bg 포함): id·state·detail·intent·updated_at


def proc_start(pid: int) -> str | None:
    """/proc/<pid>/stat 의 시작 시각(22번째 칸, 부팅 뒤 클럭 틱). 프로세스가 없으면 None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            s = f.read().decode("ascii", "replace")
    except OSError:
        return None
    rest = s[s.rfind(")") + 2:].split()     # 2번째 칸(comm)에 공백·괄호가 들어갈 수 있어 마지막 ')' 뒤부터 센다 → 3번째 칸이 rest[0]
    return rest[19] if len(rest) > 19 else None


def own_pid_space() -> str:
    try:
        return os.readlink("/proc/self/ns/pid")         # 예: pid:[4026532224]
    except OSError:
        return ""


class SessionFiles:
    """sessions_dir·jobs_dir 를 읽어 SessionScan 을 만든다. 부를 때마다 새로 읽는다 (파일 100여 개 stat + 살아 있는 것만 열기).

    깨진 파일: 살아 있는 pid 의 파일이 JSON 이 아니거나 필수 칸이 없으면 문제 — 단, 쓰는 도중일 수 있어 두 번 잇따라 그럴 때만.
    죽은 pid 의 깨진 파일은 무시한다 (남은 찌꺼기)."""

    def __init__(self, sessions_dir: Path, jobs_dir: Path | None = None,
                 alive: Callable[[int], str | None] = proc_start, pid_space: str | None = None) -> None:
        self.sessions_dir, self.jobs_dir = Path(sessions_dir), Path(jobs_dir) if jobs_dir else None
        self.alive = alive
        self.pid_space = own_pid_space() if pid_space is None else pid_space
        self._broken: set[str] = set()
        self._job_cache: dict[Path, tuple[int, dict | None]] = {}
        # 끝났어도(done·stopped) 목록에 둘 bg id — task 파일의 관리 세션 (monitor 가 매 tick 채움). attach 하면 대화가 그대로 다시 뜬다
        # (12-20 실측: 프로세스가 없는 done 관리 세션 c0ffee05 에 attach → 입력 칸). 없으면 화면이 그 관리 세션을 '없음'으로 봐
        # T·말하기·카드 답·정할 것 카드가 다 끊겼다
        self.keep_ids: set[str] = set()

    def __call__(self) -> SessionScan:
        if not self.sessions_dir.is_dir():
            return SessionScan([], ok=False, problem=f"세션 폴더가 없음: {self.sessions_dir}")
        rows: dict[str, dict] = {}
        broken, problems, no_state, n = set(), [], [], 0
        for p in self.sessions_dir.glob("*.json"):
            n += 1
            try:
                pid = int(p.stem)
            except ValueError:
                continue
            start = self.alive(pid)
            if start is None:
                continue                                # 죽은 세션 파일 — 열지도 않는다
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                miss = [k for k in REQUIRED if k not in d] if isinstance(d, dict) else ["(객체 아님)"]
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
                d, miss = None, [f"JSON 아님 ({type(e).__name__})"]
            if miss:
                broken.add(p.name)
                if p.name in self._broken:
                    problems.append(f"{p.name}: 필수 칸 없음 {', '.join(miss)}")
                continue
            if str(d["procStart"]) != start or d["pid"] != pid:
                continue                                # 같은 pid 를 다른 프로세스가 다시 씀
            space = str(d.get("pidDomain") or "")
            if space and self.pid_space and not space.endswith(self.pid_space):
                problems.append(f"{p.name}: 다른 pid 공간의 세션이라 살아 있는지 확인 못 함")
                continue
            row = {"pid": pid, **{k: d[k] for k in PASS_KEYS if k in d}, "sessionId": d["sessionId"],
                   "kind": KIND.get(d["kind"], d["kind"])}
            if row.get("status") in STATUS:
                row["status"] = STATUS[row["status"]]
            if row["kind"] == "background":
                job = d.get("jobId")
                if isinstance(job, str):
                    row["id"] = job
                    st = self._job_state(job)
                    if st:
                        row["state"] = st
                    else:
                        no_state.append(str(d.get("name") or job))
            old = rows.get(row["sessionId"])
            if old is None or (row.get("startedAt") or 0) > (old.get("startedAt") or 0):
                rows[row["sessionId"]] = row
        self._broken = broken
        jobs = self.jobs()
        live_bg = sum(1 for r in rows.values() if r["kind"] == "background")
        for j in jobs.values():           # 잠든 bg — 끝나지 않았고 다시 띄울 정보가 있는 것만 (끝난 stopped·done 은 그대로 뺀다)
            keep = j["id"] in self.keep_ids and j["state"] != "failed"
            if (keep or j["state"] in ASLEEP_STATES and j.get("resumable")) and j["session_id"] not in rows:
                rows[j["session_id"]] = {"pid": None, "sessionId": j["session_id"], "name": j.get("name") or j["id"], "cwd": j.get("cwd") or None,
                                         "kind": "background", "id": j["id"], "state": j["state"], "status": "idle", "asleep": True}
        out = list(rows.values())
        return SessionScan(out, ok=not problems, problem="; ".join(problems)[:300], files=n,
                           bg_live=live_bg, no_state=no_state, jobs=jobs)

    def _job_state(self, job: str) -> str | None:
        info = self._job(self.jobs_dir / job / "state.json") if self.jobs_dir else None
        return info["state"] if info else None

    def _job(self, path: Path) -> dict | None:
        """bg 상태 파일 하나 → {id, session_id, state, detail, intent, updated_at}. 바뀌었을 때만 다시 연다 (mtime).
        detail = Claude Code 가 쓴 현재형 한 줄(영어) — 끝난(failed·stopped) 세션이면 그 까닭 (12-13 실측: "API Error: Unable to read
        managed policy settings …"). 내부 형식이라 못 읽거나 state 가 글이 아니면 None (알림·보충은 위층이 정한다)."""
        try:
            mt = path.stat().st_mtime_ns
        except OSError:
            return None
        hit = self._job_cache.get(path)
        if hit and hit[0] == mt:
            return hit[1]
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        info = None
        if isinstance(d, dict) and isinstance(d.get("state"), str):
            s = lambda k: d[k] if isinstance(d.get(k), str) else ""      # noqa: E731
            info = {"id": path.parent.name, "session_id": s("sessionId"), "state": d["state"], "detail": s("detail")[:400],
                    "intent": s("intent")[:400], "updated_at": d.get("updatedAt"), "name": s("name")[:80], "cwd": s("cwd"),
                    "resumable": bool(d.get("respawnFlags"))}
        self._job_cache[path] = (mt, info)
        return info

    def jobs(self) -> dict[str, dict]:
        """세션 id → bg 상태 (끝나서 세션 파일 목록엔 없는 bg 도 — 끝난 까닭을 화면에 보이려고). 파일마다 stat 만, 바뀐 것만 연다."""
        if self.jobs_dir is None or not self.jobs_dir.is_dir():
            return {}
        out = {}
        for p in self.jobs_dir.glob("*/state.json"):
            info = self._job(p)
            if info and info["session_id"]:
                out[info["session_id"]] = info
        return out


def default_files() -> SessionFiles:
    home = Path.home() / ".claude"
    return SessionFiles(home / "sessions", home / "jobs")
