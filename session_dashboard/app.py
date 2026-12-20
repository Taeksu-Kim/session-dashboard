"""제품 API (FastAPI) — 서비스 함수를 그대로 내보낸다. 화면 `GET /` = static/index.html 한 장.

두 기능이 한 서버·한 SSE 줄기를 쓴다: 질문(`/api/threads`…) 과 task·세션 모니터(`/api/tasks`…, 보기만).
모든 요청은 `guard.LocalOnly` 를 지난다 (Host·Origin·Content-Type 검사).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import fake_monitor
from .backends import ChatBackend, fake_backends, fake_sessions, list_claude_sessions, real_backends
from .guard import LocalOnly
from . import handoff as handoffmod
from .monitor import ROLLOVER_WAIT_CTX, Monitor, claude_agents, cli_version
from .schedule import Scheduler
from .session_files import default_files
from .service import NotFound, ServiceError, Service
from .summarizer import FakeSummarizer, HaikuSummarizer, LocalSummarizer, Summarizer, SummaryError, SummaryWorker
from .taskfile import AgendaError, add_session_line, answer_agenda, clean_answer, read_agenda
from .term import TermError, TermManager, check_prompt, typed, valid_id
from .where import RUN, WORKSPACE

STATIC = Path(__file__).parent / "static"
# 안건 "완료" 단추가 task 파일에 적는 답 — 형식은 `답함` 그대로 (스킬·세션이 읽는 안건 상태를 늘리지 않음)
DONE_ANSWER = "완료 — 사람이 직접 처리했거나 상황이 바뀌어 끝남"


def agenda_msg(item_id: str, state: str, text: str, done: bool = False) -> str:
    """세션 입력 칸에 넣는 안건 답 한 줄 — 처음 보낼 때와 다시 보낼 때 같은 글."""
    return {"답함": f"[안건 답] {item_id} — {text}" + (" — 이 안건 일은 더 하지 않음" if done else ""),
            "미룸": f"[안건 답] {item_id} — 미룸: 지금은 정하지 않음. 이 안건에 막히지 않은 일은 계속",
            "취소": f"[안건 답] {item_id} — 안 함"}[state]
KEEPALIVE = 15.0
DEFAULT_TASKS = WORKSPACE / "tasks"
MANAGE_SKILL = Path.home() / ".claude/skills/multi-session/manage.md"
# '새 작업'을 관리 세션으로 띄울 때 붙이는 고정 지시 (12-19 "대시보드에서 프로젝트 추가하면 관리자 세션이 인터뷰하고 … 알아서 정하면서 진행").
# 절차 본문은 스킬(manage.md)에 — 여기엔 그 파일로 가는 길과 이 화면에 붙기 위한 것만 (task 파일 `관리:`·`묶음:` 줄, 묻는 길)
MANAGE_SYSTEM = """이 세션은 세션 대시보드 '새 작업'에서 관리 세션으로 띄워졌다. 세션 이름: {name} · 프로젝트: {bundle}
1. 일을 시작하기 전에 multi-session 스킬의 관리 세션 절차 {skill} 를 읽고 그대로 한다 — 정책 인터뷰가 먼저다. 나눌지는 인터뷰 뒤에 정한다.
2. 첫 답을 내기 전에 task 파일을 {tasks}/<짧은 영문 task 이름>.md 에 만든다. 머리 줄에 `관리: {name}` 와 `묶음: {bundle}` 를 글자 그대로 넣는다 — 화면이 이 두 줄로 이 세션을 그 프로젝트에 붙인다. 이 task 파일은 화면이 읽는 상태라 사람이 "저장소는 고치지 말 것"이라 해도 만든다 (따로 묻지 않는다).
3. 사람은 대개 터미널에 붙어 있지 않고 대시보드 카드로 답한다. 사람에게 묻는 것은 글 끝 [정할 것] 블록으로만 낸다 (본문에만 쓴 질문은 화면에 안 뜬다). 한 번에 1~3개.
4. 사람이 정해 둔 정책 안의 일은 묻지 않고 진행하고 [진행함] 으로 알린다. 삭제·게시·외부 전송·돈이 드는 일과 정책 밖의 일만 묻는다.
5. 단계 하나를 마칠 때마다 `{run} handoff --task <task 파일> --check` 를 돌린다 (사람에게 [정할 것]을 내고 멈추는 글 직전이면 `--waiting` 을 붙인다) — 종료 코드 0(넘길 때)이거나 `[넘기기]` 메시지가 오면 {skill} 의 '넘기기' 절차대로 새 관리 세션으로 넘긴다.
6. 시각이나 셸로 확인할 수 있는 조건을 기다리며 멈출 때는 `{run} schedule add` 로 예약을 걸고 멈춘다 ({skill} '진행 중'의 예약 줄). 사람이 화면에서 바로 보낸 말은 앞서 낸 [정할 것]의 답이 아닐 수 있다 — 답하지 않은 것은 블록에 그대로 다시 붙인다."""
DEFAULT_PROJECTS = Path.home() / ".claude/projects"
DEFAULT_TERM_CWD = WORKSPACE      # '새 세션'을 띄우는 폴더 (Claude Code 가 믿는 폴더여야 함)
TOKEN_SLOT = "__ASKP_TERM_TOKEN__"                              # index.html 안 자리 — 토큰은 화면 HTML 에만 실린다
TOKEN_HEADER = "x-askp-term-token"


def _sse(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(data_dir: Path | str, *, backends: dict[str, ChatBackend] | None = None, sessions=None,
               tasks_dir: Path | str | None = None, projects_dir: Path | str | None = None, agents=None,
               summarizers: dict[str, Summarizer] | None = None, monitor_poll: float = 1.0,
               summary_gap: float | None = None, replay: float | None = None, term: TermManager | None = None,
               session_files=None, project_roots: list[Path] | None = None, schedule_tick: float | None = None,
               schedule_check=None) -> FastAPI:
    """backends 를 안 주면 ASKP_FAKE=1 일 때 가짜, 아니면 진짜(claude·로컬 vLLM). sessions 는 가지 칠 세션 목록 함수.

    모니터: tasks_dir·projects_dir 기본 = ASKP_TASKS_DIR·ASKP_PROJECTS_DIR 환경 변수, 없으면 side_projects/tasks·~/.claude/projects.
    ASKP_FAKE=1 이면 data_dir/fake_monitor 에 가짜 묶음을 새로 만들고 재생기(replay 초, 기본 ASKP_FAKE_REPLAY 또는 3, 0=끔)가 덧붙인다.
    살아 있는 세션 목록: 진짜(agents 를 안 줌)는 세션 파일(`~/.claude/sessions`·`~/.claude/jobs`)을 읽고 `claude agents` 는 드문 보충.
    session_files 는 그 읽기 함수(SessionScan 을 돌려줌)를 바꿔 끼울 때. agents 만 주면(가짜 묶음·시험) agents 가 목록이다.
    agents 는 `claude agents --json` 대신 부를 함수, summarizers 는 {"haiku": …, "local": …}. summary_gap = 자동 묶음 간격(초, 기본 180).
    term 은 터미널 칸 (안 주면 ASKP_FAKE=1 이면 가짜 claude(fake_term), 아니면 PATH 의 claude).
    """
    fake = os.environ.get("ASKP_FAKE") == "1"
    data_dir = Path(data_dir)
    if backends is None:
        backends = fake_backends() if fake else real_backends()
    if sessions is None:
        sessions = fake_sessions if fake else list_claude_sessions
    svc = Service(data_dir, backends, sessions)

    replayer = None
    bundle = None
    if fake and tasks_dir is None:
        bundle = fake_monitor.build(data_dir / "fake_monitor")
        tasks_dir, projects_dir = bundle / "tasks", bundle / "projects"
        agents = agents or fake_monitor.fake_agents(bundle)
        interval = float(os.environ.get("ASKP_FAKE_REPLAY", "3")) if replay is None else replay
        if interval > 0:
            replayer = fake_monitor.Replayer(bundle, interval)
    tasks_dir = Path(tasks_dir or os.environ.get("ASKP_TASKS_DIR") or DEFAULT_TASKS)
    projects_dir = Path(projects_dir or os.environ.get("ASKP_PROJECTS_DIR") or DEFAULT_PROJECTS)
    if summarizers is None:
        local_ok = os.environ.get("ASKP_FAKE_LOCAL", "on") != "off"
        summarizers = ({"haiku": FakeSummarizer("haiku"), "local": FakeSummarizer("local", ok=local_ok)} if fake else
                       {"haiku": HaikuSummarizer(str(data_dir)), "local": LocalSummarizer()})
    if session_files is None and agents is None:
        session_files = default_files()
    mon = Monitor(tasks_dir, projects_dir, agents or claude_agents, svc.emit, db=svc.db, db_lock=svc.lock, poll=monitor_poll,
                  sessions=session_files, has_viewers=lambda: svc.viewer_count() > 0,
                  project_roots=fake_monitor.PROJECT_ROOTS if bundle is not None else project_roots)
    if bundle is not None:
        mon.jobs = fake_monitor.fake_jobs()          # 가짜 묶음: 세션 파일 대신 agents 라 상태 파일도 가짜로 (끝난 까닭 줄)
    worker = SummaryWorker(svc.db, svc.lock, summarizers, mon, lambda: svc.viewer_count() > 0,
                           **({"batch_every": summary_gap} if summary_gap is not None else {}))
    version = "fake" if fake else None
    if term is None:
        term = TermManager.fake(data_dir, bundle) if fake else TermManager.real(DEFAULT_TERM_CWD)

    loop_ref: dict = {}
    sending: set[str] = set()

    def sched_deliver(it, text: str) -> tuple[bool, str]:
        """예약 하나를 세션에 넣는다 (실행기 스레드에서). '관리' = task 파일 관리: 줄. 관리 세션이 크고(25만 이상) 식었으면(잠듦·1시간 넘게 쉼)
        깨워서 다시 쓰는 값이 크다 — 새 관리 세션으로 넘기며 그 첫 지시에 예약 글을 붙인다 (handoff.run)."""
        from .taskfile import parse_task
        info = parse_task(it.path)
        name = info.coordinator if it.to in ("", "관리") else it.to
        if not name:
            return False, "task 파일에 '관리:' 줄이 없음"
        data = mon.hub()
        # 관리 세션은 id 로 — 이름은 프로젝트끼리 겹친다 (12-20). 끝난(done) 관리 세션도 목록에 '잠든 bg' 로 있다 (session_files.keep_ids)
        cid = mon.coord_id(info) if name == info.coordinator else None
        sx = next((x for x in data.get("sessions", []) if cid and x.get("id") == cid), None) or \
            next((x for x in data.get("sessions", []) if x.get("name") == name), None)
        if sx is None or not sx.get("id"):
            return False, f"'{name}' 이 깨울 수 있는 백그라운드 세션으로 안 보임" + (" (대화형 세션)" if sx else "")
        cold = sx.get("asleep") or (sx.get("idle") or 0) >= 3600
        if name == info.coordinator and (sx.get("ctx") or 0) >= ROLLOVER_WAIT_CTX and cold and sx.get("status") != "busy":
            used = {x.get("name") for x in data.get("sessions", [])}
            r = handoffmod.run(it.path, term, used=used, extra=text)
            return True, f"맥락 {(sx.get('ctx') or 0) // 10000}만·식음 → {r['to']} 로 넘기며 넣음"
        loop = loop_ref.get("loop")
        if loop is None:
            return False, "서버가 아직 준비 안 됨"
        fut = asyncio.run_coroutine_threadsafe(_send(sx["id"], [typed(text), b"\r"], None, None, "schedule", check_draft=not sx.get("waiting_for")), loop)
        res = fut.result(timeout=90)
        return bool(res.get("ok")), res.get("reason") or ""

    sched = Scheduler(tasks_dir, data_dir, sched_deliver, **({"check": schedule_check} if schedule_check else {}))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal version
        loop_ref["loop"] = asyncio.get_running_loop()
        if version is None:
            version = await asyncio.to_thread(cli_version)
        await asyncio.to_thread(mon.tick)            # 첫 화면이 비지 않게 한 번 읽고 시작
        mon.start()
        worker.start()
        if replayer:
            replayer.start()
        if schedule_tick != 0 and not (fake and schedule_tick is None):     # 가짜 화면은 예약을 돌리지 않는다 (시험은 schedule_tick 을 줌)
            sched.start(schedule_tick or 60.0)
        yield
        sched.stop()
        await asyncio.to_thread(term.close_all)
        if replayer:
            replayer.stop()
        worker.stop()
        mon.stop()
        svc.shutdown()

    app = FastAPI(title="session_dashboard", lifespan=lifespan)
    app.state.service = svc
    app.state.fake = fake
    app.state.monitor = mon
    app.state.summary = worker
    app.state.replayer = replayer
    app.state.term = term
    app.add_middleware(LocalOnly)

    @app.exception_handler(SummaryError)
    async def _sum_err(_req: Request, e: SummaryError):
        return JSONResponse({"detail": f"요약 실패: {e}"}, status_code=502)

    @app.exception_handler(ServiceError)
    async def _svc_err(_req: Request, e: ServiceError):
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    async def _body(req: Request) -> dict:
        try:
            b = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ServiceError("JSON 본문이 필요합니다") from None
        if not isinstance(b, dict):
            raise ServiceError("JSON 객체가 필요합니다")
        return b

    # 화면 파일: 진짜 서버는 처음 한 번 읽어 둔다 — 배포 = 다시 켜기. 요청마다 읽으면 화면 파일 저장이 곧 배포가 되어,
    # 서버 코드(API)와 어긋난 화면이 실제 서버에 나간다 (12-19 밤 약 2시간 반 반쪽 화면). 가짜 서버·ASKP_STATIC_LIVE=1 은 요청마다(개발용)
    live = fake or os.environ.get("ASKP_STATIC_LIVE") == "1"
    page: dict[str, str] = {}
    if not live and (STATIC / "index.html").exists():
        page["html"] = (STATIC / "index.html").read_text(encoding="utf-8")

    @app.get("/")
    def index():
        if "html" not in page or live:
            f = STATIC / "index.html"
            if not f.exists():
                return PlainTextResponse("화면(static/index.html)이 아직 없습니다. API 는 /api/... 로 쓸 수 있습니다.", status_code=503)
            page["html"] = f.read_text(encoding="utf-8")
        return HTMLResponse(page["html"].replace(TOKEN_SLOT, term.token), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.get("/api/health")
    def health():
        h = svc.health()
        h["fake"] = fake
        return h

    @app.get("/api/threads")
    def threads():
        return svc.list_threads()

    @app.post("/api/threads", status_code=201)
    async def create(req: Request):
        b = await _body(req)
        kw = {k: b[k] for k in ("backend", "context", "fork_from", "cwd", "origin") if b.get(k) is not None}
        return await asyncio.to_thread(svc.create_thread, b.get("question"), **kw)

    @app.get("/api/threads/{tid}")
    def thread(tid: str):
        return svc.get_thread(tid)

    @app.post("/api/threads/{tid}/messages", status_code=202)
    async def follow(tid: str, req: Request):
        b = await _body(req)
        mid = await asyncio.to_thread(svc.add_message, tid, b.get("text"))
        return {"message_id": mid}

    @app.post("/api/threads/{tid}/cancel")
    def cancel(tid: str):
        return {"ok": svc.cancel(tid)}

    @app.get("/api/memo")
    def memo():
        return svc.get_memo()

    @app.put("/api/memo")
    async def put_memo(req: Request):
        b = await _body(req)
        return svc.set_memo(b.get("text"))

    @app.get("/api/sessions")
    async def sessions_():
        return await asyncio.to_thread(svc.sessions)

    # ── task·세션 모니터 (보기만) ──────────────────────────
    @app.get("/api/tasks")
    def tasks():
        return mon.list_tasks()

    @app.get("/api/tasks/{name}")
    def task(name: str):
        t = mon.get_task(name)
        if t is None:
            raise NotFound(f"task {name} 가 없습니다")
        return t

    @app.get("/api/monitor/health")
    def monitor_health():
        return {"agents_ok": mon.agents_ok, "agents_error": mon.agents_error, "projects_dir": str(projects_dir),
                "tasks_dir": str(tasks_dir), "summarizer": worker.status(), "unknown_lines_total": mon.unknown_total(),
                "cli_version": version, "fake": fake, "term": term.status(), "sessions": mon.sessions_status()}

    # ── 터미널 칸 (진짜 Claude Code — 붙으면 입력이 그 세션에 그대로 들어간다) ──
    @app.get("/api/term")
    def term_status():
        return term.status()

    @app.post("/api/term/new", status_code=201)
    async def term_new(req: Request):
        """새 bg 세션. 화면 토큰 헤더 필요.
        - {task, name}: 그 task 에 띄우고 task 파일 `## 세션` 에 줄을 남긴다 → 총보에 보임.
        - task 없음 = '새 작업' {name?, prompt?, model?, mode?}: task 없이 띄워 '시작 중'에 둔다. 그 세션이 task 파일을 만들어
          `소통용: <이름>` 을 적으면 그 task 의 소통용으로 옮겨 간다 (monitor._claim)."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "터미널 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        name, task_name = b.get("name"), b.get("task")
        if task_name is None:
            return await new_work(b)
        path = mon.task_path(task_name) if isinstance(task_name, str) else None
        if path is None or path.resolve().parent != tasks_dir.resolve():
            raise NotFound(f"task {task_name} 가 없습니다")
        if name in mon.names_in_use():
            return JSONResponse({"detail": f"'{name}' 은 이미 쓰는 세션 이름입니다"}, status_code=409)
        try:
            bg_id = await asyncio.to_thread(term.launch, name)
        except TermError as e:
            return JSONResponse({"detail": e.reason}, status_code=e.status)
        line = await asyncio.to_thread(add_session_line, path, name, bg_id, term.cwd)
        await asyncio.to_thread(mon.poke)
        return {"id": bg_id, "name": name, "task": task_name, "line": line}

    async def new_work(b: dict):
        name = b.get("name")
        if name is None or (isinstance(name, str) and not name.strip()):
            used = await asyncio.to_thread(mon.names_in_use)
            base = "work-" + time.strftime("%m%d-%H%M")
            name = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 100))) if n not in used)
        elif name in await asyncio.to_thread(mon.names_in_use):
            return JSONResponse({"detail": f"'{name}' 은 이미 쓰는 세션 이름입니다"}, status_code=409)
        bundle = _bundle_name(b.get("bundle"))
        if bundle is None:
            return JSONResponse({"detail": "묶음을 고르거나 새 이름을 적으세요 (1~40자) — 띄운 세션이 그 묶음에 듭니다"}, status_code=400)
        prompt, model, mode, effort = b.get("prompt"), b.get("model") or None, b.get("mode") or None, b.get("effort") or None
        manage = b.get("manage") is True                # 관리 세션으로 시작 (화면 기본 켬, API 는 opt-in)
        if manage:                                      # 관리 세션 = 정답 없는 판단·설계 → 비우면 opus xhigh (multi-session routing.md)
            model, effort = model or "opus", effort or "xhigh"
        system = MANAGE_SYSTEM.format(name=name, bundle=bundle, tasks=tasks_dir, skill=MANAGE_SKILL, run=RUN) if manage else None
        if manage and (prompt is None or (isinstance(prompt, str) and not prompt.strip())):
            prompt = "핵심 목표를 아직 안 적었습니다 — 인터뷰 첫 질문으로 핵심 목표부터 물어 주세요."
        try:
            bg_id = await asyncio.to_thread(term.launch, name, prompt, model, mode, system, effort)
        except TermError as e:
            return JSONResponse({"detail": e.reason}, status_code=e.status)
        p = check_prompt(prompt)                        # launch 가 이미 통과시킨 값 — 저장은 다듬은 글로
        await asyncio.to_thread(mon.add_launch, bg_id, name, p, model, mode, bundle)
        await asyncio.to_thread(mon.poke)
        return JSONResponse({"id": bg_id, "name": name, "task": None, "bundle": bundle}, status_code=201)

    @app.get("/api/pending")
    def pending():
        """'시작 중' — task 없이 띄운 '새 작업' 세션 중 아직 어느 task 의 소통용도 아닌 것 (새것이 위)."""
        return mon.pending()

    # ── 허브: 세션 전체·안건·대기 응답 (12-15) — 보내기는 화면 토큰 + 사람이 누른 것만, claude 실행은 attach 한 번 ──

    @app.get("/api/hub")
    def hub_():
        return {**mon.hub(), "deliveries": mon.deliveries(), "term": term.status(), "schedules": sched.summary()}

    async def _send(bg_id: str, chunks: list[bytes], task_name, item_id, action: str, *, check_draft: bool = False) -> dict:
        if bg_id in sending:
            return {"ok": False, "screen": "", "reason": "이 세션에 보내는 중입니다 — 끝난 뒤 다시"}
        sending.add(bg_id)
        try:
            res = await asyncio.to_thread(lambda: term.deliver(bg_id, chunks, check_draft=check_draft))
        finally:
            sending.discard(bg_id)
        await asyncio.to_thread(mon.log_delivery, task_name, item_id, bg_id, action, res)
        return res

    @app.post("/api/agenda/{task_name}/{item_id}")
    async def agenda_answer(task_name: str, item_id: str, req: Request):
        """안건에 답 {answer, state: 답함|미룸|취소|완료}. task 파일 줄에 먼저 적고(이게 기록), 낸 세션이 살아 있는 bg 면 붙어서
        완료 = 사람이 직접 처리했거나 상황이 바뀌어 끝남 — 안건 형식은 그대로(`답함` + 완료 글), 낸 세션에는 '더 하지 않음'이 간다.
        `[안건 답] <번호> — <답>` 을 넣는다. 대화형 세션이면 넣을 길이 없다 — 그 세션이 task 파일에서 읽는다."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        state = b.get("state") or "답함"
        done = state == "완료"
        if done:
            state, b = "답함", {**b, "answer": DONE_ANSWER}
        path, item, target, bg = await asyncio.to_thread(mon.agenda_item, task_name, item_id)
        if path is None or path.resolve().parent != tasks_dir.resolve() or item is None:
            raise NotFound(f"안건 {task_name}/{item_id} 가 없습니다")
        try:
            text = clean_answer(b.get("answer") or "") if state == "답함" else ""
            new = await asyncio.to_thread(answer_agenda, path, item_id, text or state, "사용자", state)
        except AgendaError as e:
            return JSONResponse({"detail": e.reason, "item": e.item.public() if e.item else None}, status_code=e.status)
        except ValueError as e:
            return JSONResponse({"detail": f"답이 비었거나 모양이 아닙니다: {e}"}, status_code=400)
        msg = agenda_msg(item_id, state, text, done)
        if bg and await asyncio.to_thread(mon.bg_known, bg):
            # 글을 입력 칸에 친다 — 바깥 터미널에서 붙어 쓰던 글이 있으면 넣지 않는다 (structure.md §4 ③)
            delivered = await _send(bg, [typed(msg), b"\r"], task_name, item_id, f"agenda:{state}", check_draft=True)
        else:
            why = ("낸 세션이 대화형(터미널) 세션이라 화면에서 넣을 수 없습니다 — 답은 task 파일에 적었고 그 세션이 다음에 읽습니다"
                   if target else "낸 세션을 찾지 못했습니다 — 답은 task 파일에만 적었습니다")
            delivered = {"ok": False, "screen": "", "reason": why}
            await asyncio.to_thread(mon.log_delivery, task_name, item_id, None, f"agenda:{state}", delivered)
        await asyncio.to_thread(mon.poke)
        return {"item": new.public(), "target": target, "delivered": {k: delivered[k] for k in ("ok", "reason")}}

    @app.post("/api/agenda/{task_name}/{item_id}/resend")
    async def agenda_resend(task_name: str, item_id: str, req: Request):
        """task 파일에 적었지만 세션에 못 넣은 안건 답을 다시 넣는다 (쓰던 글·터미널 칸이 붙어 있어 거부된 뒤 — 12-19 끝 검토 A6:
        카드는 대기열에서 빠지는데 세션은 답을 못 받음). 답 글은 task 파일의 지금 줄에서 다시 만든다. 이미 넣었으면 다시 넣지 않는다."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        path, _, target, bg = await asyncio.to_thread(mon.agenda_item, task_name, item_id)
        if path is None or path.resolve().parent != tasks_dir.resolve():
            raise NotFound(f"안건 {task_name}/{item_id} 가 없습니다")
        try:
            cur = await asyncio.to_thread(read_agenda, path, item_id)
        except AgendaError as e:
            return JSONResponse({"detail": e.reason}, status_code=e.status)
        if cur.state not in ("답함", "미룸", "취소"):
            return JSONResponse({"detail": f"아직 {cur.state} — 다시 보낼 답이 없습니다"}, status_code=409)
        last = await asyncio.to_thread(mon.last_delivery, task_name, item_id)
        if last is not None and last["ok"]:
            return JSONResponse({"detail": "이미 세션에 넣은 답입니다"}, status_code=409)
        if not (bg and await asyncio.to_thread(mon.bg_known, bg)):
            return JSONResponse({"detail": "낸 세션이 살아 있는 bg 세션이 아닙니다 — 답은 task 파일에 있고 그 세션이 다음에 읽습니다"}, status_code=409)
        msg = agenda_msg(item_id, cur.state, cur.answer if cur.state == "답함" else "", cur.answer == DONE_ANSWER)
        delivered = await _send(bg, [typed(msg), b"\r"], task_name, item_id, f"agenda:{cur.state}:다시", check_draft=True)
        await asyncio.to_thread(mon.poke)
        return {"item": cur.public(), "target": target, "delivered": {k: delivered[k] for k in ("ok", "reason")}}

    @app.post("/api/agenda/{task_name}/{item_id}/delivered")
    async def agenda_delivered(task_name: str, item_id: str, req: Request):
        """못 넣은 안건 답을 '사람이 직접 전함'으로 내린다 — 터미널에서 직접 말했거나 더는 필요 없을 때. 세션에는 아무것도 안 감."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        if (task_name, item_id) not in await asyncio.to_thread(mon.undelivered):
            return JSONResponse({"detail": "못 넣은 답이 아닙니다 — 화면을 새로 고치세요"}, status_code=409)
        await asyncio.to_thread(mon.log_delivery, task_name, item_id, "manual", "agenda:직접전함", {"ok": True, "reason": "사람이 직접 전함"})
        await asyncio.to_thread(mon.poke)
        return {"ok": True}

    @app.post("/api/waits/done")
    async def wait_done(req: Request):
        """승인·답 대기 세션의 기다림 하나를 '완료'로 내림 {session_id, expect?, undo?} — 직접 처리했거나 상황이 바뀌어 끝났을 때.
        세션에는 아무것도 보내지 않는다 (대화형 세션도 된다). 그 세션이 기다림에서 벗어나면 표가 지워져, 새로 기다리면 다시 보인다."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        sid = b.get("session_id")
        if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid):
            return JSONResponse({"detail": "session_id 가 없거나 모양이 아닙니다"}, status_code=400)
        expect = b.get("expect") if isinstance(b.get("expect"), str) else None
        res, now = await asyncio.to_thread(mon.mark_wait_done, sid, expect, bool(b.get("undo")))
        if res == "missing":
            raise NotFound(f"살아 있는 세션 {sid[:8]} 가 없습니다")
        if res == "changed":
            return JSONResponse({"detail": "기다리는 내용이 바뀌었거나 더 기다리지 않습니다 — 화면을 새로 고치세요", "now": now}, status_code=409)
        await asyncio.to_thread(mon.log_delivery, None, None, sid[:8], "wait:undo" if b.get("undo") else "wait:done",
                                {"ok": True, "reason": "세션에 보내지 않음 — 화면에서만 내림"})
        await asyncio.to_thread(mon.poke)
        return {"ok": True}

    @app.get("/api/items/source")
    def item_source(sid: str = ""):
        """항목 카드의 '원문 보기' — 세션이 마지막 사람 말 뒤에 쓴 글. 읽기만."""
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid):
            return JSONResponse({"detail": "sid 가 없거나 모양이 아닙니다"}, status_code=400)
        d = mon.source_of(sid)
        if d is None:
            raise NotFound(f"세션 {sid[:8]} 의 기록을 아직 못 읽었습니다")
        return d

    @app.post("/api/items/mark")
    async def item_mark(req: Request):
        """세션 글에서 잡은 항목(정할 것·글 속 질문·알림·진행함)에 표시 {key, state: done | ack | null}. 세션에는 아무것도 보내지 않는다.
        done = 완료로 내림(직접 처리했거나 상황이 바뀜), ack = 알림 확인, null = 다시 올리기."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        key, state = b.get("key"), b.get("state")
        if not isinstance(key, str) or not re.fullmatch(r"(dc|tq|nt|dd):[0-9a-f]{16}", key):
            return JSONResponse({"detail": "key 가 없거나 모양이 아닙니다"}, status_code=400)
        if state not in ("done", "ack", None):
            return JSONResponse({"detail": "state 는 done·ack·null 중 하나"}, status_code=400)
        await asyncio.to_thread(mon.mark_item, key, state)
        await asyncio.to_thread(mon.log_delivery, None, None, None, f"item:{state or 'undo'}", {"ok": True, "reason": key})
        await asyncio.to_thread(mon.poke)
        return {"ok": True}

    def _bundle_name(v) -> str | None:
        """묶음 이름 — 앞뒤 빈칸 뺀 1~40자, 줄바꿈·제어 문자 없음. 아니면 None."""
        if not isinstance(v, str) or re.search(r"[\x00-\x1f\x7f]", v):
            return None
        v = " ".join(v.split())
        return v if 1 <= len(v) <= 40 else None

    @app.post("/api/bundles")
    async def bundle_new(req: Request):
        """새 묶음 이름 {name} — 세션·task 가 아직 없어도 나무에 보이고 고를 수 있다."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        name = _bundle_name((await _body(req)).get("name"))
        if name is None:
            return JSONResponse({"detail": "묶음 이름은 1~40자 (줄바꿈 없이)"}, status_code=400)
        made = await asyncio.to_thread(mon.create_bundle, name)
        await asyncio.to_thread(mon.poke)
        return JSONResponse({"name": name, "created": made}, status_code=201 if made else 200)

    @app.post("/api/bundles/delete")
    async def bundle_delete(req: Request):
        """프로젝트 지우기 {name} — 나무에서 빼고 넣어 둔 세션은 '프로젝트 미정'으로. task 파일은 그대로. 남은 일이 있으면 409 + 까닭."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        name = _bundle_name((await _body(req)).get("name"))
        if name is None:
            return JSONResponse({"detail": "프로젝트 이름은 1~40자 (줄바꿈 없이)"}, status_code=400)
        r = await asyncio.to_thread(mon.delete_bundle, name)
        if not r["ok"]:
            return JSONResponse({"detail": r["reason"]}, status_code=404 if r["reason"] == "그런 프로젝트가 없습니다" else 409)
        await asyncio.to_thread(mon.log_delivery, None, None, None, "bundle:delete", {"ok": True, "reason": f"{name} · 세션 {r['moved']}개 미정으로"})
        await asyncio.to_thread(mon.poke)
        return {"deleted": name, **r}

    @app.post("/api/bundles/rename")
    async def bundle_rename(req: Request):
        """프로젝트 이름 바꾸기 {name, to} — 화면 기록은 새 이름으로, 옛 이름은 별칭으로 남아 task 파일·세션의 옛 이름도 새 이름으로 읽힌다.
        to 가 있는 프로젝트면 합친다. 다른 프로젝트의 옛 이름이면 409."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        name, to = _bundle_name(b.get("name")), _bundle_name(b.get("to"))
        if name is None or to is None:
            return JSONResponse({"detail": "프로젝트 이름은 1~40자 (줄바꿈 없이)"}, status_code=400)
        if to == "미정" or to == "프로젝트 미정":
            return JSONResponse({"detail": "'프로젝트 미정'은 쓸 수 없는 이름입니다"}, status_code=400)
        r = await asyncio.to_thread(mon.rename_bundle, name, to)
        if not r["ok"]:
            return JSONResponse({"detail": r["reason"]}, status_code=404 if r["reason"] == "그런 프로젝트가 없습니다" else 409)
        await asyncio.to_thread(mon.log_delivery, None, None, None, "bundle:rename", {"ok": True, "reason": f"{name} → {to}" + (" (합침)" if r["merged"] else "")})
        await asyncio.to_thread(mon.poke)
        return r

    @app.post("/api/bundles/assign")
    async def bundle_assign(req: Request):
        """세션을 묶음에 넣는다 {session_id 또는 id(bg), bundle} — bundle 이 null 이면 넣은 것을 뺀다. 세션에는 아무것도 보내지 않는다."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        sid, bg = b.get("session_id"), b.get("id")
        sid = sid if isinstance(sid, str) and re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid) else None
        bg = bg if isinstance(bg, str) and re.fullmatch(r"[\w-]{4,64}", bg) else None
        if not sid and not bg:
            return JSONResponse({"detail": "session_id 나 id 가 없거나 모양이 아닙니다"}, status_code=400)
        raw = b.get("bundle")
        name = None if raw is None else _bundle_name(raw)
        if raw is not None and name is None:
            return JSONResponse({"detail": "묶음 이름은 1~40자 (줄바꿈 없이)"}, status_code=400)
        key = await asyncio.to_thread(mon.assign_session, sid, bg, name)
        await asyncio.to_thread(mon.log_delivery, None, None, None, "bundle:" + ("set" if name else "unset"), {"ok": True, "reason": f"{key[:12]} → {name}"})
        await asyncio.to_thread(mon.poke)
        return {"ok": True, "key": key, "bundle": name}

    @app.post("/api/seen")
    async def seen(req: Request):
        """묶음을 봤다 {bundle, cost?} — 앞의 본 때를 돌려준다 (화면의 '마지막으로 본 뒤' 기준)."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        b = await _body(req)
        bundle, cost = b.get("bundle"), b.get("cost")
        if not isinstance(bundle, str) or not re.fullmatch(r"[ptgbuh]:[^\x00-\x1f]{0,200}|\*", bundle):
            return JSONResponse({"detail": "bundle 이 없거나 모양이 아닙니다"}, status_code=400)
        cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None
        prev = await asyncio.to_thread(mon.mark_seen, bundle, cost)
        return {"ok": True, "prev": prev}

    @app.post("/api/sessions/{bg_id}/act")
    async def session_act(bg_id: str, req: Request):
        """대기 중인 bg 세션에 {action: approve | deny | say | choose, text?, index?}. approve = 권한 창에서 허용(Enter), deny = 거절(Esc) 뒤 text 가
        있으면 다른 지시로, say = 새 지시 한 줄. task 밖 개별 bg 세션도 된다 (살아 있는 bg 세션만)."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "화면 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        if not valid_id(bg_id):
            return JSONResponse({"detail": "세션 id 는 8자 16진수여야 합니다"}, status_code=400)
        row = await asyncio.to_thread(mon.bg_known, bg_id)
        b = await _body(req)
        if row is None:
            # 턴을 마쳐 done 이 된 bg 세션(task 총보에 있는 것)도 attach 하면 입력 칸이 뜨고 글을 받는다 (12-20 실측 — 유튜브 관리_세션-h6).
            # 승인·선택지는 기다리는 게 없으니 '말하기'만
            if b.get("action") != "say" or not await asyncio.to_thread(mon.attachable, bg_id):
                raise NotFound(f"살아 있는 백그라운드 세션 {bg_id} 가 없습니다")
            row = {}
        action, text = b.get("action"), b.get("text") or ""
        line = typed(text) if isinstance(text, str) else b""
        if action in ("approve", "deny") and isinstance(b.get("expect"), str) and b["expect"] != row.get("wait_detail"):
            return JSONResponse({"detail": "기다리는 내용이 바뀌었습니다 — 새 내용을 보고 다시 누르세요",
                                 "now": row.get("wait_detail")}, status_code=409)
        if action == "approve":
            if row.get("waitingFor") != "permission prompt":
                return JSONResponse({"detail": "지금 승인을 기다리는 세션이 아닙니다 — 화면을 새로 고치세요"}, status_code=409)
            chunks = [b"\r"]
        elif action == "deny":
            if row.get("waitingFor") != "permission prompt":
                return JSONResponse({"detail": "지금 승인을 기다리는 세션이 아닙니다 — 화면을 새로 고치세요"}, status_code=409)
            chunks = [b"\x1b"] + ([line, b"\r"] if line else [])
        elif action == "say":
            if not line:
                return JSONResponse({"detail": "보낼 글이 비었습니다"}, status_code=400)
            chunks = [line, b"\r"]
        elif action == "choose":
            # 선택지 질문의 단추 — '답 보내기'에 번호를 쓰는 것과 같은 바이트 (12-15 실제 세션으로 확인한 길). 질문이 하나·한 개 고르기일 때만
            q, i = row.get("question"), b.get("index")
            if not row.get("waitingFor") or row.get("waitingFor") == "permission prompt" or not q:
                return JSONResponse({"detail": "지금 선택지 질문을 기다리는 세션이 아닙니다 — 화면을 새로 고치세요"}, status_code=409)
            # 질문 글과 질문 id(AskUserQuestion tool_use) 둘 다 — 같은 글에 선택지만 다른 질문이 다시 와도 옛 번호가 가지 않게 (12-18 검토)
            if b.get("expect") != q.get("text") or b.get("expect_id") != q.get("id"):
                return JSONResponse({"detail": "기다리는 질문이 바뀌었습니다 — 새 질문을 보고 다시 누르세요", "now": q.get("text")}, status_code=409)
            if not q.get("simple") or not isinstance(i, int) or not 0 <= i < len(q.get("options") or []):
                return JSONResponse({"detail": "고를 수 없는 선택지입니다 (질문이 여럿이거나 여러 개 고르기면 '답 보내기'로)"}, status_code=400)
            chunks = [typed(str(i + 1)), b"\r"]
        else:
            return JSONResponse({"detail": "action 은 approve·deny·say·choose 중 하나"}, status_code=400)
        # 지시(say)를 입력 칸에 칠 때만 쓰던 글을 본다 — 권한 창·선택지 창에서 ❯ 는 고르는 표시라 입력 칸이 아니다
        res = await _send(bg_id, chunks, None, None, action, check_draft=action == "say" and not row.get("waitingFor"))
        await asyncio.to_thread(mon.poke)
        return {"action": action, "delivered": {k: res[k] for k in ("ok", "reason")}}

    @app.post("/api/pending/{bg_id}/dismiss")
    async def dismiss(bg_id: str, req: Request):
        """'시작 중'에서 뺀다 — 세션은 그대로 (끄려면 터미널에서). 화면 토큰 헤더 필요."""
        if not term.check_token(req.headers.get(TOKEN_HEADER)):
            return JSONResponse({"detail": "터미널 토큰이 맞지 않습니다 — 화면을 새로 고치세요"}, status_code=403)
        if not valid_id(bg_id) or not await asyncio.to_thread(mon.dismiss, bg_id):
            raise NotFound(f"시작 중 세션 {bg_id} 가 없습니다")
        await asyncio.to_thread(mon.poke)
        return {"ok": True}

    @app.websocket("/api/term/ws")
    async def term_ws(ws: WebSocket):
        """?t=<토큰>&id=<bg id 8자>&cols=&rows= · 들어오는 것: 바이너리 = 키 입력, 글 = {"t":"in","d"} | {"t":"resize","cols","rows"}
        · 나가는 것: 바이너리 = 화면 바이트, 글 = {"t":"exit","code"} | {"t":"error","status","reason"}."""
        q = ws.query_params
        bg_id = q.get("id", "")
        if not term.check_token(q.get("t")) or not valid_id(bg_id):
            await ws.close(code=1008)                   # 수락 전 → 403 (까닭을 브라우저에 주지 않는다)
            return
        await ws.accept()

        async def fail(status: int, reason: str) -> None:
            await ws.send_text(json.dumps({"t": "error", "status": status, "reason": reason}, ensure_ascii=False))
            await ws.close(code=4000 + status)

        if bg_id not in term.launched and not await asyncio.to_thread(mon.attachable, bg_id):
            return await fail(403, "이 세션에는 붙을 수 없습니다 — task 총보에 있는 백그라운드 세션만 붙습니다")
        try:
            pty = await asyncio.to_thread(term.open, bg_id, q.get("cols"), q.get("rows"))
        except TermError as e:
            return await fail(e.status, e.reason)
        except OSError as e:
            return await fail(500, f"터미널을 열지 못했습니다: {e}")
        loop = asyncio.get_running_loop()
        out: asyncio.Queue = asyncio.Queue()

        def readable() -> None:
            while True:
                d = pty.read()
                if d is None:
                    loop.remove_reader(pty.fd)
                    out.put_nowait(None)
                    return
                if not d:
                    return
                out.put_nowait(d)

        loop.add_reader(pty.fd, readable)

        async def to_browser() -> None:
            while (d := await out.get()) is not None:
                await ws.send_bytes(d)
            code = None
            for _ in range(40):
                if (code := pty.exit_code()) is not None:
                    break
                await asyncio.sleep(0.05)
            await ws.send_text(json.dumps({"t": "exit", "code": code}))

        async def from_browser() -> None:
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    return
                if m.get("bytes"):
                    pty.write(m["bytes"])
                elif m.get("text"):
                    try:
                        c = json.loads(m["text"])
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(c, dict):
                        continue
                    if c.get("t") == "in" and isinstance(c.get("d"), str):
                        pty.write(c["d"].encode("utf-8"))
                    elif c.get("t") == "resize":
                        pty.resize(c.get("cols"), c.get("rows"))

        tasks = [asyncio.create_task(to_browser()), asyncio.create_task(from_browser())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)     # 끊긴 소켓의 예외를 거둬 경고를 남기지 않는다
            try:
                loop.remove_reader(pty.fd)
            except (ValueError, OSError):
                pass
            await asyncio.to_thread(term.release, pty)
            try:
                await ws.close(code=1000)
            except RuntimeError:
                pass

    @app.put("/api/monitor/summarizer")
    async def put_summarizer(req: Request):
        b = await _body(req)
        return await asyncio.to_thread(worker.configure, b.get("kind"), b.get("cap_usd"))

    @app.post("/api/monitor/summarize/{key}")
    async def summarize(key: str):
        return await asyncio.to_thread(worker.run, key)

    @app.get("/api/events")
    async def events(req: Request):
        loop = asyncio.get_running_loop()
        q, snap = svc.subscribe(loop)

        async def gen():
            try:
                yield ": connected\n\n"
                for name, data in snap:
                    yield _sse(name, data)
                while not svc.closing:
                    try:
                        item = await asyncio.wait_for(q.get(), KEEPALIVE)
                    except asyncio.TimeoutError:
                        if await req.is_disconnected():
                            return
                        yield ": keepalive\n\n"
                        continue
                    if item is None:            # 서버 종료 — 연결을 닫아 uvicorn 이 내려가게
                        return
                    yield _sse(*item)
            finally:
                svc.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")   # 화면 세션이 나중에 만들어도 됨
    return app
