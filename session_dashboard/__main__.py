"""python -m session_dashboard serve [--data-dir DIR] [--port 8778] [--tasks-dir DIR] [--projects-dir DIR] — 127.0.0.1 고정.
python -m session_dashboard handoff --task <task 파일> [--check] — 관리 세션 넘기기 (handoff.py).
python -m session_dashboard schedule add|list|cancel — 정한 시각·조건에 세션 깨우기 (schedule.py, 돌리는 것은 serve 안 실행기)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

DEFAULT_DATA = Path.home() / ".local/share/ask_panel"   # 옛 이름 그대로 — 쓰던 기록·예약 상태를 그대로 읽는다


def schedule_cli(a) -> int:
    import json
    import time as _t

    from . import schedule as sch
    try:
        if a.op == "add":
            it = sch.add(a.task.resolve(), at=a.at, to=a.to, say=a.say, when=a.when, every=a.every, until=a.until)
            kind = "조건이 맞을 때 한 번" if it.when else ("되풀이" if it.recurring else "한 번")
            print(f"예약함 {it.id} — {sch.fmt(it.at)} {it.to} · {kind} · 만료 {sch.fmt(it.until)}\n{it.line}")
            return 0
        if a.op == "cancel":
            print("취소함 — " + sch.cancel(a.task.resolve(), a.id, a.why))
            return 0
        try:
            st = json.loads((a.data_dir / "schedules.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        from .app import DEFAULT_TASKS
        paths = [a.task.resolve()] if a.task else sorted(Path(DEFAULT_TASKS).glob("*.md"))
        n = 0
        for p in paths:
            for it in sch.items_of(p):
                s = st.get(it.id, {})
                status = "취소" if it.cancelled else s.get("status", "대기")
                print(f"{it.id} {p.stem:<18} {sch.fmt(it.at)} {status:<5} → {it.to} · {it.say[:50]}"
                      + (f" · when `{it.when}`" if it.when else "") + (f" · {s['last_result']}" if s.get("last_result") else ""))
                n += 1
        print(f"({n}개 · 서버 실행기 60초마다{' — 서버 꺼짐이면 다음에 켜질 때 밀린 것을 한 번' if n else ''})")
        return 0
    except sch.ScheduleError as e:
        print(f"못 함 — {e}")
        return 3


def main() -> None:
    ap = argparse.ArgumentParser(prog="session_dashboard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="화면·API 서버")
    s.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    s.add_argument("--port", type=int, default=8778)
    s.add_argument("--tasks-dir", type=Path, default=None, help="task 파일 폴더 (기본 ASKP_TASKS_DIR, 없으면 <작업 공간>/tasks)")
    s.add_argument("--projects-dir", type=Path, default=None, help="Claude Code 기록 폴더 (기본 ~/.claude/projects)")
    h = sub.add_parser("handoff", help="관리 세션 넘기기 — 같은 task 파일을 읽는 새 관리 세션으로")
    h.add_argument("--task", type=Path, required=True, help="관리 세션의 task 파일 (머리에 `관리:` 줄)")
    h.add_argument("--check", action="store_true", help="넘길 때인지만 본다 (0 = 넘길 때, 1 = 아직)")
    h.add_argument("--waiting", action="store_true", help="사람 답을 기다리러 멈추기 직전 — 기준 25만 (아니면 30만)")
    h.add_argument("--hub", default="http://127.0.0.1:8778/api/hub")
    sc = sub.add_parser("schedule", help="예약 — 정한 시각·조건에 세션을 깨워 한 줄을 넣는다 (서버가 돌린다, 토큰 0)")
    ss = sc.add_subparsers(dest="op", required=True)
    sa = ss.add_parser("add", help="task 파일 ## 예약 에 한 줄")
    sa.add_argument("--task", type=Path, required=True)
    sa.add_argument("--at", required=True, help="2026-12-21 09:10 · 12-21 09:10 · 09:10(다음 그 시각) · +30m")
    sa.add_argument("--to", default="관리", help="깨울 세션 — 관리(기본, task 파일 관리: 줄) 또는 세션 이름")
    sa.add_argument("--say", required=True, help="깨울 때 넣을 글 — 무엇을 확인·할지")
    sa.add_argument("--when", default="", help="조건 셸 명령 (종료 0 = 맞음). at 부터 --every 마다 확인해 처음 맞을 때 한 번")
    sa.add_argument("--every", default="", help="30m·2h·1d — when 이 있으면 확인 간격(기본 10m), 없으면 되풀이 간격")
    sa.add_argument("--until", default="", help="이때까지 (기본 at+7일) — 지나면 만료")
    sl = ss.add_parser("list", help="예약과 상태 (상태는 서버 데이터 폴더의 schedules.json)")
    sl.add_argument("--task", type=Path, default=None)
    sl.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    sx = ss.add_parser("cancel", help="예약 줄 끝에 '| 취소'")
    sx.add_argument("id")
    sx.add_argument("--task", type=Path, required=True)
    sx.add_argument("--why", default="")
    a = ap.parse_args()
    if a.cmd == "schedule":
        raise SystemExit(schedule_cli(a))
    if a.cmd == "handoff":
        from .handoff import main as handoff_main
        raise SystemExit(handoff_main(a.task, do_check=a.check, hub_url=a.hub, fake=os.environ.get("ASKP_FAKE") == "1", waiting=a.waiting))
    if a.cmd == "serve":
        import uvicorn

        from .app import create_app
        app = create_app(a.data_dir, tasks_dir=a.tasks_dir, projects_dir=a.projects_dir)
        mode = "가짜 실행기·가짜 기록 (ASKP_FAKE=1)" if os.environ.get("ASKP_FAKE") == "1" else "진짜 실행기"
        mon = app.state.monitor
        print(f"session_dashboard: http://127.0.0.1:{a.port}  데이터 {a.data_dir}  {mode}  task {mon.tasks_dir}", flush=True)
        svc = app.state.service
        term = app.state.term

        class _Server(uvicorn.Server):
            def handle_exit(self, sig, frame) -> None:      # Ctrl+C·SIGTERM: 열린 SSE 부터 닫는다
                svc.close_streams()
                term.close_all()            # 터미널 칸의 attach 만 끝낸다 (bg 세션은 계속 돎)
                super().handle_exit(sig, frame)

        cfg = uvicorn.Config(app, host="127.0.0.1", port=a.port, log_level="warning", timeout_graceful_shutdown=5)
        try:
            _Server(cfg).run()
        except KeyboardInterrupt:       # uvicorn 은 정상 종료를 마친 뒤 신호를 다시 던진다
            print("session_dashboard: 종료", flush=True)


if __name__ == "__main__":
    main()
