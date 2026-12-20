"""관리 세션 넘기기 — 맥락이 커진 관리 세션을 같은 task 파일을 읽는 새 관리 세션으로 바꾼다 (12-19 사용자 "추천대로 진행", (a)).

`python -m session_dashboard handoff --task <task 파일> --check`  → 넘길 때인지 (대시보드 /api/hub 의 맥락·쉰 시간, 기준은 서버 값)
`python -m session_dashboard handoff --task <task 파일>`          → 새 관리 세션을 띄우고 task 파일 `관리:` 줄을 새 이름으로, `## 상태` 에 한 줄

정책·결정·인계는 task 파일에 있으니 새 세션은 인터뷰 없이 그 파일만 읽고 이어 간다. 넘기는 쪽 절차(인계 쓰기·블록 비우기)는
multi-session 스킬 manage.md '넘기기'. 띄우기는 화면 '새 작업'과 같은 TermManager.launch (같은 이름 규칙·모델 별칭·effort 검사).
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

from .term import TermError, TermManager, valid_name
from .where import RUN, WORKSPACE

MANAGE_SKILL = Path.home() / ".claude/skills/multi-session/manage.md"
DEFAULT_CWD = WORKSPACE
HUB = "http://127.0.0.1:8778/api/hub"

NEXT_SYSTEM = """이 세션은 맥락이 커진 관리 세션 {old} 를 이어받은 관리 세션이다. 세션 이름: {name} · 프로젝트: {bundle}
1. 먼저 multi-session 스킬의 관리 세션 절차 {skill} 를 읽는다. 정책 인터뷰는 다시 하지 않는다 — 정책은 task 파일 {task} 의 `## 정책`에 있다.
2. task 파일의 `## 정책`·`## 결정`·`## 상태`(맨 아래 인계)를 읽고 인계의 '다음 할 일'부터 이어 간다. `관리:` 줄은 이미 {name} 이다.
3. 첫 글 끝 블록에 인계에 적힌 열린 [정할 것]을 제목 글자 그대로 다시 붙인다 — 앞 세션은 블록을 비우고 끝났다.
4. 사람에게 묻는 것은 글 끝 [정할 것] 블록으로만. 정책 안의 일은 [진행함] 으로 알리고 진행한다.
5. 단계 하나를 마칠 때마다 `{run} handoff --task <task 파일> --check` 를 돌린다 (사람에게 [정할 것]을 내고 멈추는 글 직전이면 `--waiting` 을 붙인다) — 종료 코드 0(넘길 때)이거나 `[넘기기]` 메시지가 오면 {skill} 의 '넘기기' 절차대로 새 관리 세션으로 넘긴다."""

LINE_RE = re.compile(r"^(관리|소통용):\s*(\S+)(?:\s*\(id [0-9a-f]{8}\))?\s*$")
BUNDLE_RE = re.compile(r"^묶음:\s*(.+?)\s*$")
GEN_RE = re.compile(r"^(.*?)-h(\d+)$")


class HandoffError(Exception):
    pass


def read_head(task: Path) -> tuple[str, str]:
    """task 파일 머리의 `관리:`(옛 `소통용:`) 이름과 `묶음:` — 없으면 넘길 수 없다."""
    if not task.is_file():
        raise HandoffError(f"task 파일이 없습니다: {task}")
    name = bundle = None
    for ln in task.read_text(encoding="utf-8").splitlines():
        if ln.startswith("## "):
            break
        m = LINE_RE.match(ln)
        if m and name is None:
            name = m.group(2)
        m = BUNDLE_RE.match(ln)
        if m and bundle is None:
            bundle = m.group(1)
    if not name:
        raise HandoffError("task 파일 머리에 `관리: <세션 이름>` 줄이 없습니다")
    return name, bundle or ""


def next_name(old: str, used: set[str] = frozenset()) -> str:
    """mg1 → mg1-h2 → mg1-h3 … (이름 규칙 40자 안, 쓰는 이름은 건너뜀)."""
    m = GEN_RE.match(old)
    base, n = (m.group(1), int(m.group(2))) if m else (old, 1)
    for i in range(n + 1, n + 100):
        suf = f"-h{i}"
        cand = base[: 40 - len(suf)] + suf
        if valid_name(cand) and cand not in used:
            return cand
    raise HandoffError("새 세션 이름을 정하지 못했습니다")


def hub(url: str = HUB) -> dict:
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)


def check(name: str, data: dict, waiting: bool = False) -> dict:
    """넘길 때인지 (기준값은 서버가 준 것). waiting = 사람 답을 기다리러 멈추기 직전 → 맥락 25만 (wait_ctx): 기다리는 동안 캐시가 식으면 맥락 전체를
    다시 쓰지만($8/MTok), 넘겨도 새 세션(인계를 읽고 약 11만)이 같이 식어 시작+다시 쓰기 ≈ 22만분을 낸다. 일하는 중 → 30만 (ctx): 따뜻한 동안엔 캐시 읽기($0.20/MTok)가 싸서 일찍 넘기면 새 세션 앞부분을
    새로 쓰는 몫이 더 크다 (12-20 관리 세션 기록 셋으로 어림 — docs/design/structure.md §3.2)."""
    rv = data.get("rollover") or {}
    s = next((x for x in data.get("sessions", []) if x.get("name") == name), None)
    if s is None:
        return {"due": False, "reason": f"대시보드에 '{name}' 세션이 안 보입니다 — 넘기지 않음"}
    ctx, idle = s.get("ctx") or 0, s.get("idle") or 0
    lim = rv.get("wait_ctx", 250_000) if waiting else rv.get("ctx", 300_000)
    due = ctx >= lim or (not waiting and ctx >= rv.get("idle_ctx", 100_000) and idle >= rv.get("idle", 2700))
    why = f"맥락 {ctx:,} 토큰 (기준 {lim:,} — {'사람 답을 기다리기 전' if waiting else '일하는 중'})"
    return {"due": bool(due), "ctx": ctx, "reason": ("넘길 때 — " if due else "아직 — ") + why}


def mark(task: Path, old: str, new: str, bg_id: str) -> None:
    """`관리:` 줄을 새 이름으로 바꾸고 `## 상태` 끝에 넘긴 기록 한 줄 (없으면 절을 만든다)."""
    lines = task.read_text(encoding="utf-8").splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            break
        m = LINE_RE.match(ln)
        if m and m.group(2) == old:
            lines[i] = f"관리: {new} (id {bg_id})"        # 이름은 프로젝트끼리 겹친다 — 화면·예약은 id 로 찾는다 (12-20)
            break
    note = f"- {time.strftime('%m-%d %H:%M')} 관리 세션 넘김: {old} → {new} (id {bg_id}) — 맥락이 커서. 이어받은 세션이 이 아래부터 씀"
    at = next((i for i, ln in enumerate(lines) if ln.strip() == "## 상태"), None)
    if at is None:
        lines += ["", "## 상태", note]
    else:
        end = next((j for j in range(at + 1, len(lines)) if lines[j].startswith("## ")), len(lines))
        while end > at + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, note)
    task.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(task: Path, term: TermManager, *, used: set[str] = frozenset(), model: str = "opus", effort: str = "xhigh", extra: str = "") -> dict:
    task = task.resolve()
    old, bundle = read_head(task)
    # 겹치지 않는 이름 — 살아 있는 세션만이 아니라 남아 있는 bg job 이름 전부 (12-20: 관리_세션-h5 가 유튜브·주식에 둘)
    from .session_files import default_files
    try:
        used = set(used) | {j.get("name") for j in default_files().jobs().values() if j.get("name")}
    except OSError:
        pass
    new = next_name(old, used)
    system = NEXT_SYSTEM.format(old=old, name=new, bundle=bundle or "(task 파일 묶음: 줄)", skill=MANAGE_SKILL, task=task, run=RUN)
    prompt = f"{old} 에게서 관리 세션을 이어받았습니다. {task} 의 `## 상태` 맨 아래 인계부터 읽고 이어 가 주세요."
    if extra:                                    # 예약이 깨운 넘기기 — 그 예약 글을 첫 지시에 붙인다 (schedule.py)
        prompt += f"\n\n그다음 이 예약 일을 하세요: {extra}"
    bg_id = term.launch(new, prompt, model, "auto", system, effort)
    mark(task, old, new, bg_id)
    return {"ok": True, "from": old, "to": new, "id": bg_id, "task": str(task)}


def main(task: Path, *, do_check: bool, hub_url: str = HUB, fake: bool = False, waiting: bool = False) -> int:
    try:
        old, _ = read_head(task.resolve())
        try:
            data = hub(hub_url)
        except OSError as e:
            if do_check:
                print(f"아직 — 대시보드({hub_url})를 못 읽어 판정 못 함: {e}")
                return 2
            data = {}
        if do_check:
            r = check(old, data, waiting)
            print(r["reason"])
            return 0 if r["due"] else 1
        used = {x.get("name") for x in data.get("sessions", [])}
        term = TermManager.fake(DEFAULT_CWD, None) if fake else TermManager.real(DEFAULT_CWD)
        r = run(task, term, used=used)
    except (HandoffError, TermError) as e:
        print(f"넘기지 못함 — {getattr(e, 'reason', None) or e}")
        return 3
    print(f"넘김: {r['from']} → {r['to']} (id {r['id']}) · task 파일 관리: 줄을 {r['to']} 로 바꿈")
    return 0
