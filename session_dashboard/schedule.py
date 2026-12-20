"""예약 — 정한 시각·조건에 세션을 깨워 한 줄을 넣는다. 서버 안 60초 실행기, 토큰 0 (조건은 셸 명령의 종료 코드).

정의는 task 파일 `## 예약` 줄 (이어받은 관리 세션도 읽는다), 진행 상태는 data_dir/schedules.json (서버만 씀 — task 파일은 안 고친다).
  - [s1a2b3c] 2026-12-21 09:10 | 관리 | say: 노출 보고서 봐 줘 | when: test -f reports/x.json | every: 30m | until: 2026-12-28 09:10
  끝에 `| 취소 …` 가 붙으면 취소. when 이 있으면 at 부터 every(기본 10m)마다 확인해 처음 맞을 때 한 번, when 이 없고 every 가 있으면
  at·at+every… 마다 (밀린 창은 한 번만), 둘 다 없으면 at 에 한 번. until(기본 at+7일)이 지나면 만료.
남이 하는 방식에서 가져온 것 (12-20 조사): 일정 하나에 깨우는 쪽 하나, 깨우는 글은 "지난번을 짐작하지 말고 지금 파일 상태부터" (멱등),
꺼져 있던 동안 밀린 것은 한 번만 늦게 깨움, 하루 깨우기 상한·실패 3회 상한.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

LINE = re.compile(r"^- \[(s[0-9a-f]{6})\]\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*\|(.*)$")
DUR = re.compile(r"^(\d+)\s*(m|h|d)$")
EVERY_DEFAULT = 600            # 조건 확인 간격 (when 만 있을 때)
UNTIL_DEFAULT = 7 * 86400
DAY_MAX = 3                    # 일정 하나가 하루에 깨우는 최대 횟수 (되풀이 일정)
FAIL_MAX = 3                   # 넣기 실패가 이만큼 이어지면 '실패'로 멈춘다
RETRY = 300                    # 넣기 실패 뒤 다시 시도까지
LATE = 300                     # 이만큼 넘게 밀려 깨우면 '늦게 깨움'을 적는다
CHECK_TIMEOUT = 20
TICK = 60.0
SECTION = "예약"


class ScheduleError(Exception):
    pass


def dur(s: str) -> int:
    m = DUR.match((s or "").strip())
    if not m:
        raise ScheduleError(f"간격은 30m·2h·1d 꼴이어야 합니다: {s!r}")
    return int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]


def ts(s: str) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M"))


def fmt(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def parse_at(s: str, now: float | None = None) -> float:
    """'2026-12-21 09:10' · '12-21 09:10' · '09:10'(다음에 오는 그 시각) · '+30m'."""
    now = now or time.time()
    s = (s or "").strip()
    if s.startswith("+"):
        return now + dur(s[1:])
    lt = time.localtime(now)
    for pat, f in ((r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", lambda: ts(s)),
                   (r"^\d{2}-\d{2} \d{2}:\d{2}$", lambda: ts(f"{lt.tm_year}-{s}")),
                   (r"^\d{1,2}:\d{2}$", lambda: ts(f"{time.strftime('%Y-%m-%d', lt)} {int(s.split(':')[0]):02d}:{s.split(':')[1]}"))):
        if re.match(pat, s):
            t = f()
            if pat.startswith(r"^\d{1,2}") and t <= now:
                t += 86400
            return t
    raise ScheduleError(f"시각을 못 읽음: {s!r} (2026-12-21 09:10 · 12-21 09:10 · 09:10 · +30m)")


@dataclass
class Item:
    id: str
    at: float
    to: str
    say: str
    when: str = ""
    every: int = 0
    until: float = 0.0
    cancelled: bool = False
    line: str = ""
    task: str = ""                 # task 이름 (파일 stem)
    path: Path | None = None

    @property
    def recurring(self) -> bool:
        return bool(self.every) and not self.when


def parse_line(ln: str) -> Item | None:
    m = LINE.match(ln.strip())
    if not m:
        return None
    parts = [p.strip() for p in m.group(3).split(" | ")]
    parts = [p.strip(" |") for p in parts]
    it = Item(id=m.group(1), at=ts(m.group(2)), to=parts[0] if parts else "관리", say="", line=ln.strip())
    for p in parts[1:]:
        k, _, v = p.partition(":")
        k, v = k.strip(), v.strip()
        if k == "say":
            it.say = v
        elif k == "when":
            it.when = v.strip("`")
        elif k == "every":
            try:
                it.every = dur(v)
            except ScheduleError:
                pass
        elif k == "until":
            try:
                it.until = ts(v)
            except ValueError:
                pass
        elif p.startswith("취소"):
            it.cancelled = True
    it.until = it.until or it.at + UNTIL_DEFAULT
    return it


def section_lines(text: str) -> list[str]:
    out, inside = [], False
    for ln in text.splitlines():
        if ln.startswith("## "):
            inside = ln[3:].split("(")[0].strip() == SECTION
            continue
        if inside:
            out.append(ln)
    return out


def items_of(path: Path) -> list[Item]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for ln in section_lines(text):
        try:
            it = parse_line(ln)
        except ValueError:
            it = None
        if it:
            it.task, it.path = path.stem, path
            out.append(it)
    return out


def _rewrite(path: Path, fn) -> None:
    """읽고 바로 바꿔 쓴다 (임시 파일 + 교체 — taskfile.add_session_line 과 같은 방식)."""
    text = path.read_text(encoding="utf-8")
    out = fn(text)
    tmp = path.with_name(f".{path.name}.askp-tmp")
    tmp.write_text(out, encoding="utf-8")
    os.replace(tmp, path)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace(" | ", " / ")).strip()


def add(path: Path, *, at: str, to: str = "관리", say: str, when: str = "", every: str = "", until: str = "",
        now: float | None = None) -> Item:
    now = now or time.time()
    say = clean(say)
    if not say:
        raise ScheduleError("say(넣을 글)가 비었습니다")
    t = parse_at(at, now)
    parts = [clean(to) or "관리", f"say: {say}"]
    if when:
        parts.append(f"when: `{clean(when)}`")
    if every:
        dur(every)
        parts.append(f"every: {every.strip()}")
    if until:
        parts.append(f"until: {fmt(parse_at(until, now))}")
    iid = "s" + secrets.token_hex(3)
    line = f"- [{iid}] {fmt(t)} | " + " | ".join(parts)

    def put(text: str) -> str:
        lines = text.splitlines()
        start = next((i for i, ln in enumerate(lines) if ln.startswith("## ") and ln[3:].split("(")[0].strip() == SECTION), None)
        if start is None:
            return text.rstrip("\n") + f"\n\n## {SECTION}  (세션 대시보드 서버가 정한 시각·조건에 세션을 깨움 — `python -m session_dashboard schedule`)\n{line}\n"
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        last = max((i for i in range(start, end) if lines[i].strip()), default=start)
        lines.insert(last + 1, line)
        return "\n".join(lines) + "\n"

    _rewrite(path, put)
    it = parse_line(line)
    it.task, it.path = path.stem, path
    return it


def cancel(path: Path, iid: str, why: str = "", now: float | None = None) -> str:
    found = []

    def put(text: str) -> str:
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            it = parse_line(ln) if ln.lstrip().startswith(f"- [{iid}]") else None
            if it:
                if not it.cancelled:
                    lines[i] = ln.rstrip() + f" | 취소 {time.strftime('%m-%d %H:%M', time.localtime(now or time.time()))}" + (f" — {clean(why)}" if why else "")
                found.append(lines[i])
        return "\n".join(lines) + "\n"

    _rewrite(path, put)
    if not found:
        raise ScheduleError(f"{path.name} 에 예약 {iid} 가 없습니다")
    return found[0]


@dataclass
class State:
    status: str = "대기"           # 대기 · 확인 중 · 끝 · 만료 · 실패
    next: float = 0.0
    checks: int = 0
    last_check: float | None = None
    last_result: str = ""
    fired: list = field(default_factory=list)
    fails: int = 0


class Store:
    """data_dir/schedules.json — 서버만 쓴다. 재시작해도 이어서 (밀린 것은 다음 tick 에 한 번)."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        self.d: dict[str, State] = {k: State(**{f: v for f, v in x.items() if f in State.__dataclass_fields__}) for k, x in raw.items()}

    def get(self, iid: str) -> State:
        return self.d.setdefault(iid, State())

    def save(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({k: v.__dict__ for k, v in self.d.items()}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)


def message(it: Item, due: float, now: float, cond: bool) -> str:
    bits = [f"원래 {fmt(due)[5:]}"]
    if now - due > LATE:
        bits.append("늦게 깨움 (서버가 꺼져 있었거나 밀림)")
    if cond:
        bits.append(f"조건 `{it.when}` 맞음")
    return (f"[예약 {it.id}] {it.say} — {' · '.join(bits)}. 지난번을 짐작하지 말고 task 파일 지금 상태부터 보고 하세요 — "
            f"task 파일 {it.path}")


class Scheduler:
    """tick(now) 이 할 일을 한다. deliver(item, text) -> (ok, reason) 은 서버가 준다 (관리 세션 찾기·넘기기·넣기).
    check(cmd) 는 조건 셸 명령 — 시험에서 바꿔 끼운다."""

    def __init__(self, tasks_dir: Path, data_dir: Path, deliver, *, check=None, cwd: Path | None = None):
        self.tasks_dir = Path(tasks_dir)
        self.store = Store(Path(data_dir) / "schedules.json")
        self.deliver = deliver
        self.cwd = cwd or self.tasks_dir.parent
        self.check = check or self._shell
        self._stop = threading.Event()
        self._th: threading.Thread | None = None

    def _shell(self, cmd: str) -> tuple[bool, str]:
        try:
            r = subprocess.run(["bash", "-c", cmd], cwd=self.cwd, capture_output=True, text=True, timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            return False, f"{CHECK_TIMEOUT}초 넘어 멈춤"
        out = (r.stdout or r.stderr or "").strip().splitlines()
        return r.returncode == 0, f"종료 {r.returncode}" + (f" · {out[-1][:80]}" if out else "")

    def items(self) -> list[Item]:
        out = []
        for p in sorted(self.tasks_dir.glob("*.md")):
            out += items_of(p)
        return out

    def _slot(self, it: Item, now: float) -> float:
        """되풀이 일정의 지금 창 시작 (at + k·every ≤ now)."""
        k = int((now - it.at) // it.every)
        return it.at + k * it.every

    def tick(self, now: float | None = None) -> list[dict]:
        now = now or time.time()
        done = []
        with self.store.lock:
            for it in self.items():
                st = self.store.get(it.id)
                if it.cancelled:
                    st.status = "취소"
                    continue
                if st.status in ("끝", "만료", "실패"):
                    continue
                if now < it.at or now < st.next:
                    continue
                if now > it.until:
                    st.status, st.last_result = "만료", f"{fmt(it.until)[5:]} 까지 " + ("조건이 안 맞음" if it.when else "못 깨움")
                    continue
                due, cond = it.at, False
                if it.recurring:
                    due = self._slot(it, now)
                    if st.fired and st.fired[-1] >= due:
                        st.next = due + it.every
                        continue
                    today = time.strftime("%Y-%m-%d", time.localtime(now))
                    if sum(1 for f in st.fired if time.strftime("%Y-%m-%d", time.localtime(f)) == today) >= DAY_MAX:
                        st.next, st.last_result = due + it.every, f"오늘 {DAY_MAX}번 깨워 쉼"
                        continue
                if it.when:
                    ok, why = self.check(it.when)
                    st.checks, st.last_check, st.last_result = st.checks + 1, now, ("맞음 — " if ok else "아직 — ") + why
                    if not ok:
                        st.status, st.next = "확인 중", now + (it.every or EVERY_DEFAULT)
                        continue
                    cond = True
                ok, reason = self.deliver(it, message(it, due, now, cond))
                if ok:
                    st.fired.append(now)
                    st.fired = st.fired[-20:]
                    st.fails = 0
                    st.last_result = f"{fmt(now)[5:]} 깨움" + (f" — {reason}" if reason else "")
                    if it.recurring:
                        st.status, st.next = "대기", due + it.every
                    else:
                        st.status = "끝"
                else:
                    st.fails += 1
                    st.last_result = f"넣지 못함 — {reason}"
                    st.status, st.next = ("실패", 0.0) if st.fails >= FAIL_MAX else (st.status, now + RETRY)
                done.append({"id": it.id, "ok": ok, "reason": reason})
            self.store.save()
        return done

    def summary(self) -> dict[str, list[dict]]:
        """task 이름 → 예약 목록 (화면 '예약' 칸)."""
        out: dict[str, list[dict]] = {}
        with self.store.lock:
            for it in self.items():
                st = self.store.d.get(it.id) or State()
                status = "취소" if it.cancelled else st.status
                out.setdefault(it.task, []).append({
                    "id": it.id, "at": it.at, "to": it.to, "say": it.say, "when": it.when, "every": it.every, "until": it.until,
                    "status": status, "next": st.next or it.at, "checks": st.checks, "last_check": st.last_check,
                    "last_result": st.last_result, "fired": len(st.fired), "recurring": it.recurring})
        return out

    def start(self, every: float = TICK) -> None:
        def run():
            while not self._stop.wait(every):
                try:
                    self.tick()
                except Exception as e:          # noqa: BLE001 — 실행기는 멈추지 않는다 (한 일정의 결함이 나머지를 막지 않게)
                    print(f"[예약] tick 오류: {e!r}", flush=True)
        self._th = threading.Thread(target=run, name="askp-schedule", daemon=True)
        self._th.start()

    def stop(self) -> None:
        self._stop.set()
