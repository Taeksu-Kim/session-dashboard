"""요약기 모의 1시간 — 고치기 전(요약 1번 = claude 1번 띄우기) / 뒤(띄워 둔 claude + 묶음) 를 같은 활동으로 돌려 센다.

    python tools/sim_summary.py [--nodes 20] [--minutes 60]

- 시계는 모의 (1초씩), 화면은 내내 열림, 노드마다 20~60초에 한 번 새 도구 활동, task 10개의 이름표.
- 전: docs/history/2026-12-13_summary-batch/before_summarizer.py (고치기 전 파일 그대로) + 그 파일의 FakeSummarizer.
  요약·이름표 1번 = `claude -p` 1번 띄우기라 띄운 횟수 = 요청 수. 비용은 진짜 DB 평균(요약 $0.00047·이름표 $0.00025, 12-12~13)으로.
- 뒤: 지금 HaikuSummarizer — 진짜로 프로세스를 띄우되 claude 대신 stream-json 을 말하는 가짜 스크립트 (요청 수·띄운 수를 그대로 셈).
진짜 claude·네트워크 0.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import random
import sqlite3
import statistics
import stat
import sys
import tempfile
import threading
import types
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from session_dashboard import summarizer as new  # noqa: E402

BEFORE = ROOT / "docs/history/2026-12-13_summary-batch/before_summarizer.py"
# 토큰 어림: 진짜 Haiku 3요청(12-13)에 맞춘 값 — 글자당 0.88 토큰, 첫 시스템 몫 2,960 토큰, 앞 요청·답이 대화로 쌓임.
# 비용 어림: 캐시 쓰기 $0.20/M + 캐시 읽기 $0.01/M + 답 $0.50/M — 진짜 3요청의 usage·total_cost_usd 차이로 푼 값 (12-13, 세 식이 딱 맞음).
FAKE = f"""#!{sys.executable}
import json, re, sys
total, ctx = 0.0, 2960
for line in sys.stdin:
    p = json.loads(line)["message"]["content"]
    keys = re.findall(r"^=== \\[([nt]\\d+)\\]", p, re.M)
    ans = {{k: "(모의) 시험을 돌리는 중" if k[0] == "n" else "모의 이름표" for k in keys}}
    new, out = int(len(p) * 0.88), 25 * len(keys)
    total += new * 0.2e-6 + ctx * 0.01e-6 + out * 0.5e-6
    usage = {{"input_tokens": 2, "cache_creation_input_tokens": new, "cache_read_input_tokens": ctx}}
    ctx += new + out
    print(json.dumps({{"type": "result", "subtype": "success", "result": json.dumps(ans, ensure_ascii=False),
                      "total_cost_usd": total, "usage": usage}}), flush=True)
"""
LINE = "도구 Bash: 교정 시험을 다시 돌려 판 어긋남이 몇 건 남았는지 세기 ({})"     # 진짜 "방금" 줄 길이쯤 (약 45자)


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


def make_nodes(n: int) -> list:
    return [types.SimpleNamespace(key=f"s:{i:04d}", kind="session", name=f"work-{i}", role="모의 작업", activity=deque(maxlen=40),
                                  last_text="", seq=0, last_at=None, summary=None, job_detail=None) for i in range(n)]


class Mon:
    def __init__(self, nodes, titles, pairs: bool) -> None:
        self.nodes, self.titles, self.pairs = nodes, titles, pairs
        self.labels: dict = {}
        self.lock = threading.RLock()
        self.summary_loader = None

    def task_nodes(self):
        return [(n, "모의 task") for n in self.nodes] if self.pairs else list(self.nodes)

    def task_titles(self):
        return dict(self.titles)

    def node(self, key):
        return next((n for n in self.nodes if n.key == key), None)


def run(kind: str, n_nodes: int, minutes: int, tmp: Path) -> dict:
    rnd = random.Random(7)
    clock = Clock()
    nodes = make_nodes(n_nodes)
    titles = {f"task-{i}": f"모의 작업 {i}: 무엇을 고치는 task" for i in range(10)}
    db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    if kind == "before":
        spec = importlib.util.spec_from_file_location("session_dashboard._before_summarizer", BEFORE)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        old.time = types.SimpleNamespace(time=clock)
        summ = old.FakeSummarizer("haiku", cost=0.00047, label_cost=0.00025)
        worker = old.SummaryWorker(db, threading.RLock(), {"haiku": summ}, Mon(nodes, titles, False), lambda: True)
        spawns = lambda: len(summ.calls)       # noqa: E731 — 요청마다 claude 를 새로 띄웠다
        requests = spawns
    else:
        exe = tmp / "claude-sim"
        exe.write_text(FAKE)
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        summ = new.HaikuSummarizer(str(tmp), clock=clock, cmd=[str(exe)])
        worker = new.SummaryWorker(db, threading.RLock(), {"haiku": summ}, Mon(nodes, titles, True), lambda: True, clock=clock)
        spawns = lambda: summ.spawns           # noqa: E731
        requests = lambda: summ.requests       # noqa: E731
    nxt = {n.key: clock.t + rnd.uniform(0, 60) for n in nodes}
    seen = {n.key: None for n in nodes}
    updates: dict[str, list[float]] = {n.key: [] for n in nodes}
    for sec in range(minutes * 60):
        for n in nodes:
            if clock.t >= nxt[n.key]:
                n.activity.append(f"{sec // 60:02d}:{sec % 60:02d} " + LINE.format(sec))
                n.last_text = "4차 교정: 판 어긋남 81건 → 67건으로 줄었습니다. 남은 것은 장전 순서 문제입니다."
                n.seq += 1
                n.last_at = clock.t
                nxt[n.key] = clock.t + rnd.uniform(20, 60)
        if sec % 2 == 0:
            worker.round()
        for n in nodes:
            at = (n.summary or {}).get("at")
            if at and at != seen[n.key]:
                seen[n.key] = at
                updates[n.key].append(at)
        clock.t += 1
    extra = {}
    if kind == "after":
        summ.close()
        avg, mx, nodes_avg = db.execute("select avg(chars), max(chars), avg(nodes) from summary_batch where ok = 1").fetchone()
        extra = {"chars_avg": round(avg or 0), "chars_max": mx, "nodes_per_batch": round(nodes_avg or 0, 1)}
    gaps = [b - a for v in updates.values() for a, b in zip(v, v[1:])]
    spent = worker.spent_hour()
    return {"kind": kind, "spawns": spawns(), "requests": requests(), "summaries": sum(len(v) for v in updates.values()),
            "gap_median": statistics.median(gaps) if gaps else None, "gap_max": max(gaps) if gaps else None,
            "first_max": max((v[0] - 1_800_000_000.0) for v in updates.values() if v), "cost_hour": round(spent, 4), **extra}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=20)
    ap.add_argument("--minutes", type=int, default=60)
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as d:
        for kind in ("before", "after"):
            print(json.dumps(run(kind, a.nodes, a.minutes, Path(d)), ensure_ascii=False))


if __name__ == "__main__":
    main()
