"""브라우저 점검: 가짜 실행기로 ask_panel 화면을 실제 Chromium(headless)에서 눌러 본다.

    python tools/browser_check.py            # 임시 폴더·빈 포트로 서버를 직접 띄우고, 끝나면 정리 (실제 데이터는 건드리지 않음)
    python tools/browser_check.py --shots docs/history/<날짜_주제>   # 단계 캡처도 남김

가짜 실행기는 질문 속 표식으로 움직인다: [n=글자수] [delay=조각 간격 초] [error] [tool=이름:초]. 화면을 바꾸면 이것도 돌린다.
모니터(task 개요·총보)는 ASKP_FAKE=1 의 가짜 task·기록 묶음과 재생기로 본다 — 진짜 tasks/·~/.claude/projects 는 읽지 않는다 (tasks/askp2.md 보안).
끝 조건(tasks/askp.md): 질문 3개를 연달아 넣으면 세 답이 동시에 각 표에 흐른다 / 끝난 순서대로 '나옴' /
같은 질문 2회 / 이어 묻기 / 멈추기 / 재시작 후 이어서 / 백엔드 꺼짐 / SSE 늦게 연결(새로고침) → snapshot / 빈 질문.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

os.environ["ASKP_FAKE"] = "1"          # 모니터: 가짜 묶음 + 가짜 요약기 (진짜 기록·Haiku 를 건드리지 않음)
os.environ.setdefault("ASKP_FAKE_REPLAY", "1.5")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from session_dashboard.app import create_app  # noqa: E402
from session_dashboard.backends import FakeBackend, fake_sessions  # noqa: E402
from session_dashboard.fake_monitor import TERM, TERM_OLD, TERM_SUBS, sid_of  # noqa: E402

# 터미널 묶음 (tasks/askpanel-terminal-sessions.md) — 가짜 묶음에 진행 중 하나·끝남 하나
T1 = f"terminal-{sid_of(TERM)[:8]}-1"
T_OLD = f"terminal-{sid_of(TERM_OLD)[:8]}-1"

ap = argparse.ArgumentParser()
ap.add_argument("--shots", type=Path, help="단계 캡처를 남길 폴더")
ap.add_argument("--part", choices=["all", "monitor"], default="all",
                help="monitor = 세션 화면(첫 화면·프로젝트·카드·터미널·새 작업)만, 질문 탭·백엔드 꺼짐은 건너뜀 — 화면 쪽만 고쳤을 때 (12-19 \"상황에맞게 필요한 것들만\")")
ARGS = ap.parse_args()
if ARGS.shots:
    ARGS.shots.mkdir(parents=True, exist_ok=True)

FALLBACK = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"))
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" -- {detail}" if detail else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """uvicorn 을 스레드로 띄운다. stop() 은 lifespan 종료(실행 중인 답 끊기)까지 기다린다 — 재시작 점검용."""

    def __init__(self, data_dir: Path, port: int, *, claude_ok: bool = True, local_ok: bool = True) -> None:
        backends = {"claude": FakeBackend("claude", ok=claude_ok, reason="가짜 claude 없음 — `claude` 를 설치하고 로그인하세요"),
                    "local": FakeBackend("local", ok=local_ok, reason="가짜 로컬 꺼짐 — vLLM(:8002)을 켜세요")}
        self.app = create_app(data_dir, backends=backends, sessions=fake_sessions)
        self.url = f"http://127.0.0.1:{port}/"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="warning",
                                                    timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(80):
            try:
                urllib.request.urlopen(self.url + "api/health", timeout=2)
                return
            except Exception:
                time.sleep(0.1)
        raise SystemExit("서버가 뜨지 않음")

    def stop(self) -> None:
        self.app.state.service.close_streams()   # 진짜 serve 의 종료 신호와 같게: 열린 SSE 부터 닫는다 (안 닫으면 1초 뒤 강제 취소 + 트레이스)
        self.server.should_exit = True
        self.thread.join(timeout=10)


def post(url: str, path: str, body: dict) -> tuple[int, dict]:
    r = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(body).encode(), method="POST",
                               headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(r) as f:
            return f.status, json.loads(f.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def shot(page, name: str) -> None:
    if ARGS.shots:
        page.screenshot(path=str(ARGS.shots / f"{name}.png"))


TMP = Path(tempfile.mkdtemp(prefix="askp_ui_"))
PORT = free_port()
srv = Server(TMP / "data", PORT)
URL = srv.url

with sync_playwright() as p:
    try:
        browser = p.chromium.launch()
    except Exception:
        browser = p.chromium.launch(executable_path=str(FALLBACK[-1]))
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    # 이 쪽 점검은 시간 보기(총보) 기준 — 처음 열 때만 '시간'으로 둔다 (관계 보기 기본값은 0c 에서 새 맥락으로 본다)
    page.add_init_script("try { if (!localStorage.getItem('askp.view')) localStorage.setItem('askp.view', 'time'); } catch (e) {}")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and "ERR_" not in m.text and errors.append(f"{m.text} @ {(m.location or {}).get('url', '')}"))
    page.context.on("response", lambda r: r.status >= 500 and errors.append(f"{r.status} {r.url}"))
    notfound: list[str] = []  # 404 주소 (아래에서 일부러 낸 것 말고는 0이어야)
    page.context.on("response", lambda r: r.status == 404 and notfound.append(r.url))
    reqlog: list[str] = []  # 진단용: /api/threads 요청 (방법·주소 끝·상태·걸린 ms)
    page.on("requestfinished", lambda r: "/api/threads" in r.url and reqlog.append(f"{r.method} {r.url[-12:]} {(r.timing or {}).get('responseEnd', -1):.0f}ms"))
    page.on("requestfailed", lambda r: "/api/threads" in r.url and reqlog.append(f"FAILED {r.method} {r.url[-12:]} {r.failure}"))

    def wait_until(fn, timeout=15.0, step=0.1):
        end = time.time() + timeout
        while time.time() < end:
            v = fn()
            if v:
                return v
            time.sleep(step)
        return fn()

    # ── 0. 모니터: 첫 화면 = 묶음 나무 + 이 묶음 한 장 + 대기열 + 흐름 (12-19 새 첫 화면, docs/design/structure.md §4~5) → task 총보 (가짜 묶음) ──
    # 12-19 전: 첫 화면이 task 개요(.mo-trow 카드·.mo-drow 끝남 줄) + 왼쪽 task 목록이었다. 점검 의도는 같고 요소만 나무(#moRail a.mo-ri.tr)·한 장(#hmOne)·흐름(#hmF)으로 옮김
    def bhref(k: str) -> str:            # 나무 줄 주소 — 화면은 encodeURIComponent, 키는 p:<프로젝트> / g:<상위> / t:<task>
        return "#/b/" + urllib.parse.quote(k, safe="")

    def tree_keys(sel: str = "#moRail a.mo-ri.tr:not(.k-all)") -> list:
        return page.eval_on_selector_all(sel, "els => els.map(e => decodeURIComponent(e.getAttribute('href')).replace(/^#\\/b\\//, ''))")

    def tree_tasks() -> list:            # 지금 보이는 나무의 task 묶음 (접힌 '끝난 것' 안은 그려지지 않음)
        return [k[2:] for k in tree_keys("#moRail a.mo-ri.tr.k-task")]

    def open_folds(p=None) -> None:      # 나무의 '끝난 것'을 전부 펼침
        p = p or page
        for _ in range(10):
            b = p.locator('#moRail button.mo-ri.tr.fold[aria-expanded="false"]')
            if not b.count():
                return
            b.first.click(); p.wait_for_timeout(100)

    def close_folds(p=None) -> None:
        p = p or page
        for _ in range(10):
            b = p.locator('#moRail button.mo-ri.tr.fold[aria-expanded="true"]')
            if not b.count():
                return
            b.first.click(); p.wait_for_timeout(100)

    page.goto(URL)
    page.wait_for_selector("#conn[data-state=ok]", timeout=8000)
    page.wait_for_selector("#hmOne .one", timeout=8000)
    page.wait_for_selector("#moRail a.mo-ri.tr.k-all", timeout=8000)
    PANELS = ["panel%d" % k for k in range(2, 10)]
    live0 = tree_tasks()
    check("나무: 진행 중 task 묶음만 펼쳐 보임 (bazaar·youtube·panel + 진행 중 터미널 묶음) — 소통용만 남은 끝난 task 는 '끝난 것' 안",
          set(live0) == {"bazaar", "youtube", "panel", T1}, str(live0))
    folds0 = page.eval_on_selector_all("#moRail button.mo-ri.tr.fold", "els => els.map(e => [e.dataset.tfold, e.getAttribute('aria-expanded'), +(e.querySelector('.m').textContent || 0)])")
    open_folds()
    drows = [k for k in tree_tasks() if k not in live0]
    check("나무: 끝난 task 는 '끝난 것'을 펼치면 한 줄씩 (panel2~9·old-trial, 최근 것 먼저) + 끝난 터미널 묶음",
          [d for d in drows if d != T_OLD] == PANELS[::-1] + ["old-trial"] and T_OLD in drows, str(drows))
    close_folds()
    # 12-15 허브: task 밖 세션은 '개별 세션'으로 (전에는 안 보이게 했음 — 사용자 "멀티세션, 개별세션으로 나누고"). 12-19: 나무는 묶음만, 세션은 그 프로젝트 흐름 열에
    page.goto(URL + bhref("u:")); page.wait_for_selector("#hmF .f-sec", timeout=5000)
    solo = page.inner_text('#hmF .f-row:has-text("딴 일")') if page.locator('#hmF .f-row:has-text("딴 일")').count() == 1 else ""
    page.goto(URL + bhref("t:bazaar")); page.wait_for_selector("#hmF .f-sec", timeout=5000)
    check("개별 세션: 묶음을 모르는 세션('딴 일')은 '프로젝트 미정' 흐름에 '개별'로만 — task 묶음 흐름·나무에는 없음",
          "개별" in solo and "딴 일" not in page.inner_text("#hmF") and "딴 일" not in page.inner_text("#moRail"), solo[:80])
    page.goto(URL + "#/"); page.wait_for_selector("#hmOne .one", timeout=5000)
    bz_row = f'#moRail a.mo-ri.tr[href="{bhref("t:bazaar")}"]'
    # 12-19 02:00 화면: task 줄은 막힘 기호(.mo-glyph.blocked)로, 빨간 점(.bdot)은 묶음 줄(아래까지 합친 수)에
    check("모니터: 막힌 task 줄에 막힘 표시 (나무: task 줄 막힘 기호 + 숫자 풍선 '막힘', 그 묶음(바자르) 줄에 빨간 점)",
          page.locator(f"{bz_row} .mo-glyph.blocked").count() == 1 and "막힘" in (page.get_attribute(f"{bz_row} .m", "title") or "")
          and page.locator(f'#moRail a.mo-ri.tr[href="{bhref("b:바자르")}"] .bdot').count() == 1)
    check("첫 화면 404 없음 (아이콘 포함)", not notfound, str(notfound))
    # askp5 결함 1~3 (진짜 기록 12개 task 에서 본 것): 소통용 하나가 여러 task — 그 줄·시스템 알림·영어 끝 말이 첫 화면에 반복되면 안 됨
    body0 = page.inner_text("body")
    PC = "여러 세션 운영 방식과 질문 패널 조율"
    page.goto(URL + bhref("b:신호소")); page.wait_for_selector("#hmF .f-sec", timeout=5000)
    pc_n = page.inner_text("#hmF").count(PC)
    check("결함 1: 여러 task 를 맡은 소통용 이름이 첫 화면에 한 번만 (신호소 묶음 흐름의 세션 줄 하나, 전체 화면엔 많아야 하나)",
          pc_n == 1 and body0.count(PC) <= 1, f"신호소 흐름 {pc_n} / 전체 {body0.count(PC)}")
    page.goto(URL + "#/"); page.wait_for_selector("#hmOne .one", timeout=5000)
    check("결함 2: 시스템 알림(Background command … completed)이 화면 어디에도 없음", "Background command" not in body0 and "completed (exit" not in body0)
    check("결함 3: 세션의 영어 끝 말이 첫 화면에 없음", "I fixed" not in body0)
    check("터미널 장치: 첫 화면에서는 안 보임 (붙은 세션 없음)", not page.is_visible("#moTerm"))
    # 나무: 묶음(이름 붙은 주제) > 일감(task), 막힌 것이 위 / 끝난 것 10 은 접힘 / task 가 10개 넘으면 찾기 칸 (12-19 묶음 재정의 — 폴더 줄 없음)
    roots = page.eval_on_selector_all('#moRail a.mo-ri.tr.k-topic', "els => els.map(e => [decodeURIComponent(e.getAttribute('href')), !!e.querySelector('.bdot')])")
    bz_kids = [k for k in tree_tasks() if k in ("bazaar", T1)]
    check("나무: 바자르 묶음 아래 막힌 bazaar 가 터미널 묶음보다 위, 막힌 묶음이 안 막힌 묶음보다 위",
          bz_kids == ["bazaar", T1] and [b for _, b in roots] == sorted([b for _, b in roots], reverse=True), f"{bz_kids} {roots}")
    check("나무: 끝난 것 10 은 접혀 있음 (접은 단추 숫자 합 10, 펼친 것 없음)", sum(n for *_, n in folds0) == 10 and all(e == "false" for _, e, _ in folds0), str(folds0))
    open_folds()
    n_done = len([k for k in tree_tasks() if k not in live0])
    check("나무: 끝난 것 펼치기 → 10줄", n_done == 10 and page.locator('#moRail button.mo-ri.tr.fold[aria-expanded="false"]').count() == 0, str(n_done))
    close_folds()
    page.fill("#moFind", "panel4")
    check("찾기 'panel4' → 끝난 것도 평평하게 panel4 하나만, 포커스는 찾기 칸", tree_keys() == ["t:panel4"]
          and page.evaluate("document.activeElement.id") == "moFind", str(tree_keys()))
    page.press("#moFind", "Enter")
    check("찾기: Enter = 첫 결과로 옮김 + 찾기 칸 비움", bool(wait_until(lambda: page.evaluate("location.hash") == bhref("t:panel4"), 3))
          and page.input_value("#moFind") == "", page.evaluate("location.hash"))
    page.goto(URL + "#/"); page.wait_for_selector("#hmOne .one", timeout=5000)
    page.locator("#qCard").focus() if page.locator("#qCard").count() else None
    page.keyboard.press("/")
    slash = page.evaluate("document.activeElement.id")
    page.keyboard.type("zz-없음"); page.wait_for_timeout(150)
    none_hit = page.locator("#moRail .mo-rnone").count() == 1
    page.keyboard.press("Escape")
    check("찾기: '/' = 찾기 칸으로, 맞는 것 없으면 '맞는 묶음 없음', Esc = 비우고 나무 그대로", slash == "moFind" and none_hit and page.input_value("#moFind") == ""
          and page.locator("#moRail a.mo-ri.tr.k-all").count() == 1, f"{slash} {none_hit}")
    # task 이름표 (askpanel-task-label): 가짜 요약기가 화면이 열린 뒤 채운다 — 나무 이름은 이름표(서버가 묶음 이름으로), 줄임 이름(code)은 찾기로
    got = wait_until(lambda: page.evaluate("() => mon.tasks.every((t) => t.label_model === 'fake-haiku')"), 10)
    check("이름표: 화면이 열리면 요약기가 task 마다 채움", bool(got), page.evaluate("() => mon.tasks.map((t) => [t.name, t.label, t.label_model])"))
    lab8 = page.evaluate("() => mon.tasks.find((t) => t.name === 'panel8').label")
    r8 = f'#moRail a.mo-ri.tr[href="{bhref("t:panel8")}"]'
    open_folds()
    got8 = wait_until(lambda: page.locator(r8).count() == 1 and page.inner_text(f"{r8} .n") == lab8, 10)   # 묶음 이름은 허브를 다시 읽을 때(4초) 이름표로
    check("이름표: 나무 줄 = 이름표", bool(got8), f"{page.inner_text(f'{r8} .n') if page.locator(r8).count() else '줄 없음'!r} / {lab8!r}")
    # 12-19 새 첫 화면에서 해당 없음 — 나무 줄은 이름표 하나만 쓰고 줄임 이름을 옆에 작게 두지 않는다(찾기·카드 번호 q-no 로만 씀). 옛 점검: "이름표: 줄임 이름이 이름표보다 작음"
    close_folds()
    page.goto(URL + bhref("t:panel8")); page.wait_for_selector("#hmOne .crumbs", timeout=5000)
    crumb8 = page.inner_text("#hmOne .crumbs b")
    page.goto(URL + "#/"); page.wait_for_selector("#qCard", timeout=5000)
    bz_label = page.evaluate("() => mon.tasks.find((t) => t.name === 'bazaar').label")
    check("이름표: 묶음 한 장 경로·카드 출처도 이름표가 주", crumb8 == lab8 and bz_label in page.inner_text("#qCard .q-src"),
          f"{crumb8!r} / {page.inner_text('#qCard .q-src')!r}")
    for q, why in ((lab8, "이름표"), ("panel8", "줄임 이름"), ("task 없이 소통용", "제목")):
        page.fill("#moFind", q)
        hits = tree_keys()
        check(f"찾기: {why}로 찾힘 ({q})", hits == ["t:panel8"], str(hits))
    page.fill("#moFind", "")
    # 이름표가 아직 없으면 제목 앞부분 — 빈칸이 생기지 않게 (12-19: 나무 이름은 서버 묶음 이름 = 이름표, 없으면 서버 title_label 이 제목 앞부분·줄임 이름으로 채움)
    blank = page.evaluate("() => [HB.data.bundles.filter((b) => !(b.name || '').trim()).map((b) => b.key), [...document.querySelectorAll('#moRail a.mo-ri.tr .n')].filter((e) => !e.textContent.trim()).length]")
    check("이름표: 나무 줄 이름에 빈칸 없음 (서버 묶음 이름이 늘 채워짐)", blank == [[], 0], str(blank))
    # 진짜 길이 (12-13 진짜 기록: 이름표·줄임 이름이 둘 다 길면 목록·카드에서 둘 다 잘려 "목록 이름표 Ha… askpan…") — 나무 줄은 줄임표여도 풍선에 온 이름, 한 장 경로는 안 잘림
    LONG = "askpanel-task-label"
    page.goto(URL + bhref("t:panel")); page.wait_for_selector("#hmOne .crumbs", timeout=5000)
    longcase = page.evaluate("""(LONG) => { const b = bGet('t:panel'); const keep = [b.name, b.code];
        b.name = '모델·effort 2차 기준 굳히기 실험'; b.code = LONG; paintRail(); paintHome();
        const row = document.querySelector('#moRail a.mo-ri.tr[href="#/b/t%3Apanel"]'), cb = document.querySelector('#hmOne .crumbs b');
        const clipped = (e) => !!e && e.scrollWidth > e.clientWidth + 1;
        const out = { rowTitle: row.title.startsWith(b.name), crumb: cb.textContent, crumbClipped: clipped(cb) };
        [b.name, b.code] = keep; paintRail(); paintHome(); return out; }""", LONG)
    check("긴 이름표: 나무 줄은 잘려도 풍선(title)에 온 이름, 묶음 한 장 경로는 안 잘림",
          longcase["rowTitle"] and longcase["crumb"] == "모델·effort 2차 기준 굳히기 실험" and not longcase["crumbClipped"], str(longcase))
    # 작업 세션이 다 끝나고 소통용만 살아 있는 task — 진행 중에서 빠져 끝남으로 (진짜 기록에서 본 결함: 소통용이 살아 있어 초록)
    page.goto(URL + "#/"); page.wait_for_selector("#hmOne .one", timeout=5000)
    ended_dot = page.evaluate("""() => { const b = bGet('t:youtube');
        Object.assign(b, { active: false, working: 0, counts: { decide: 0, blocking: 0, notes: 0, new: 0 } });   // 서버 active 규칙 = 화면 isActive (소통용만 살아 있음, sessions_live 1)
        // 12-19: 나무 수는 서버 counts 가 아니라 화면 대기열(HB.data.waiting·notes)에서 센다 — 정할 것·알림도 비워야 '정할 것 없는 끝난 task' 가 된다
        const keepW = HB.data.waiting, keepN = HB.data.notes;
        HB.data.waiting = keepW.filter((w) => !bUnder(w.bundle, b.key)); HB.data.notes = (keepN || []).filter((n) => !bUnder(n.bundle, b.key));
        paintRail(); const vis = !!document.querySelector('#moRail a.mo-ri.tr[href="#/b/t%3Ayoutube"]');
        const fold = [...document.querySelectorAll('#moRail button.mo-ri.tr.fold')].map((e) => e.dataset.tfold);
        HB.data.waiting = keepW; HB.data.notes = keepN; paintRail();
        return [vis, fold.includes(b.parent)]; }""")
    check("소통용만 남은 task: 나무에서 '끝난 것' 안으로 (진행 중 줄에 안 보임)", ended_dot == [False, True], str(ended_dot))
    page.reload(); page.wait_for_selector("#hmOne .one", timeout=8000)
    shot(page, "4-overview")
    # ── 0a. 터미널 묶음 (tasks/askpanel-terminal-sessions.md): 터미널에서 연 세션이 multi-session 스킬을 부른 뒤 띄운 서브에이전트 — 보기만 ──
    # 12-19 새 첫 화면에서 해당 없음 — 옛 개요 카드 전용 셋: "개요 카드에 '터미널' 표 + '보기만' + 서브에이전트 수" /
    #   "카드 줄은 터미널 세션 + 실행 중 서브에이전트만" / "끝난 것은 끝남 줄에 '터미널' 표". 새 나무·한 장은 터미널 묶음을 다른 묶음과 같게 그리고
    #   '보기만'·서브에이전트 수는 총보 머리에만 있다 (아래 '머리에 보기만 표 + 서브에이전트 실행 수' 점검이 그대로 봄)
    page.click(f'#moRail a.mo-ri.tr[href="{bhref("t:" + T1)}"]')
    page.wait_for_selector("#hmF a.f-more", timeout=5000)
    check("터미널 묶음: 나무에서 바자르 묶음 아래 일감 → 누르면 그 한 장(경로 바자르 › …, 첫 말이 tasks/bazaar.md 를 가리킨 대화형 세션의 것)",
          page.evaluate("location.hash") == bhref("t:" + T1) and "바자르" in page.inner_text("#hmOne .crumbs"), page.inner_text("#hmOne .crumbs"))
    page.click("#hmF a.f-more")
    page.wait_for_selector(".mo-staff", timeout=5000)
    check("터미널 묶음: 흐름 열 '총보 · 관계 자세히' → 그 묶음 총보 (#/t/terminal-…)", page.evaluate("location.hash") == f"#/t/{T1}")
    tnames = page.eval_on_selector_all(".mo-staff .nm", "els => els.map(e => e.dataset.name)")
    check("터미널 묶음: 단 = 터미널 세션 + 스킬 호출 뒤 서브에이전트 6 + bg 세션 1 (호출 전 서브에이전트 없음)",
          set(tnames) == {TERM, "bz10-helper", *(d for d, *_ in TERM_SUBS)} and "예전 일: 계산기 시험" not in tnames, str(tnames))
    head = page.inner_text("#moHead")
    check("터미널 묶음: 머리에 '보기만' 표 + 서브에이전트 실행 수 + 스킬 호출 시각, '새 세션' 버튼 없음",
          "터미널에서 연 세션 · 보기만" in head and "서브에이전트 6개 중 2개 실행" in head and "스킬 호출" in head
          and page.locator('#moHead [data-tm="new"]').count() == 0, head[:200])
    roles = dict(page.eval_on_selector_all(".mo-staff .mo-l1", "els => els.map(e => [e.querySelector('.nm').dataset.name, (e.querySelector('.role') || {}).textContent || ''])"))
    check("터미널 묶음: 서브에이전트 단 머리에 모델·effort (opus 는 짧게)",
          roles.get("담당: 전략가") == "sonnet · high" and roles.get("통합전략: 전략가") == "opus · xhigh" and roles.get(TERM) == "터미널 세션", str(roles))
    says = dict(page.eval_on_selector_all(".mo-staff .mo-lab", "els => els.map(e => [e.querySelector('.nm').dataset.name, e.innerText])"))
    check("터미널 묶음: 끝난 서브에이전트 단 머리에 끝 보고 앞부분", "보고: ISSUES" in says.get("담당: 전략가", ""), says.get("담당: 전략가", "")[:160])
    check("터미널 묶음: 끝 표시 없이 오래 조용한 서브에이전트는 '조용'", "조용" in says.get("담당: 근거", ""), says.get("담당: 근거", "")[:120])
    check("터미널 묶음: 어느 단도 붙을 수 없음 (서버가 attach 를 막음)", page.evaluate("[...mon.tree.values()].every((n) => !n.attach.ok)"))
    page.click('.mo-staff .nm[data-name="담당: 전략가"]')
    note = wait_until(lambda: (lambda s: "끝 보고" in s and s)((page.inner_text(".mo-staff.sel > .mo-act") if page.locator(".mo-staff.sel > .mo-act").count() else "")), 3) or (page.inner_text(".mo-staff.sel > .mo-act") if page.locator(".mo-staff.sel > .mo-act").count() else "")
    check("터미널 묶음: 서브에이전트를 고르면 끝 보고 + 모델·effort, 터미널 장치는 안 열림",
          "끝 보고" in note and "sonnet · high" in note and not page.is_visible("#moTerm") and page.evaluate("TM.s") == "none", note[:200])
    check("터미널 묶음: 못 붙는 까닭은 '보기만' (부모 세션에도 못 붙으니 '부모 단을 누르면' 안내 없음)",
          "보기만" in note and "부모 단" not in note, note[-160:])
    check("터미널 묶음: 한 줄 args 면 머리에 같은 글이 두 번 안 나옴 (목표 줄 없음)",
          page.locator("#moHead .mo-goal").count() == 0 and head.count("담당자 다섯이 각자") == 1, head[:200])
    shot(page, "5-terminal-group")
    page.set_viewport_size({"width": 390, "height": 800}); page.wait_for_timeout(300)
    w390 = page.evaluate("document.documentElement.scrollWidth")
    check("터미널 묶음: 폭 390 에서 가로 넘침 없음", w390 <= 390, f"scrollWidth {w390}")
    page.set_viewport_size({"width": 1280, "height": 800})
    page.click('.mo-ri[href="#/"]'); page.wait_for_selector("#hmOne .one", timeout=5000)
    # 끝난 task 열기 — 나무의 끝난 것이 펼쳐지고 그 줄이 고른 곳, 영어 끝 말은 단 머리에도 안 나옴 (요약 없을 때 한국어만)
    open_folds()
    page.click(f'#moRail a.mo-ri.tr[href="{bhref("t:panel3")}"]'); page.wait_for_selector("#hmF a.f-more", timeout=5000)
    close_folds()                        # 접어 둬도 지금 연 묶음이 그 안이면 펼쳐 보여야
    page.click("#hmF a.f-more")
    page.wait_for_selector(".mo-staff", timeout=5000)
    p3 = f'#moRail a.mo-ri.tr[href="{bhref("t:panel3")}"]'
    check("끝난 task 열기: 나무의 끝난 것이 펼쳐지고 그 줄이 고른 곳", page.evaluate("location.hash") == "#/t/panel3"
          and page.locator(p3).count() == 1 and page.get_attribute(p3, "aria-current") == "page")
    check("결함 3: 끝난 세션의 영어 끝 말이 단 머리에 없음", "I fixed" not in page.inner_text("#moSheet"))
    check("결함 1: 끝난 task 의 소통용 단에 다른 task 일(허용 목록·프로젝트 테스트)이 없음",
          not any(w in page.inner_text("#moSheet") for w in ("허용 목록", "바꾼", "Background")), page.inner_text(".mo-staff")[:120])
    page.click('.mo-ri[href="#/"]'); page.wait_for_selector("#hmOne .one", timeout=5000)
    # 12-19 새 첫 화면에서 해당 없음 — 공짜 층 "방금" 셋 (tasks/askpanel-summary-batch.md 1): "개요: 세션 줄마다 '방금 <도구 설명>'" /
    #   "실패로 끝난 bg 세션은 '방금' 자리에 끝난 까닭" / "요약·방금 줄이 세션 줄 밖으로 안 넘침". 옛 개요 카드의 세션 줄(.ss .now) 전용이고, 새 흐름 열
    #   교신 나무는 도구 대신 주고받은 메시지 마지막 줄을 쓴다. 같은 자료(방금 도구·실패 까닭)는 아래 총보 '단 머리 도구 줄' 점검이 그대로 본다
    page.click(f'#moRail a.mo-ri.tr[href="{bhref("t:bazaar")}"]'); page.wait_for_selector("#hmF .t-node", timeout=5000)
    tnode = page.eval_on_selector_all("#hmF .t-node", "els => els.map(e => [e.querySelector('.n').textContent, !!e.dataset.tty, (e.querySelector('.t-last') || {}).textContent || ''])")
    check("흐름 열(task 묶음): 교신 나무 = 소통 아래 작업 세션, bg 세션은 눌러 붙음(data-tty), 줄마다 마지막 주고받은 말",
          len(tnode) >= 3 and "관리" in tnode[0][0] and any(t for _, t, _ in tnode) and all(l for _, _, l in tnode[:1]), str(tnode)[:300])
    page.click("#hmF a.f-more")
    page.wait_for_selector(".mo-staff", timeout=5000)
    check("task 묶음 흐름 열 '총보 · 관계 자세히' → 총보로 (#/t/bazaar)", page.evaluate("location.hash") == "#/t/bazaar")
    tools_ = page.eval_on_selector_all(".mo-staff .mo-tool:not(.none)", "els => els.map(e => e.textContent)")
    check("총보: 단 머리 도구 줄 = '방금 <도구> <설명>', 끝난 bg 는 '실패 <까닭>'",
          any(t.startswith("방금") for t in tools_) and any(t.startswith("실패") and "managed policy" in t for t in tools_), str(tools_))
    names = page.eval_on_selector_all(".mo-staff .nm", "els => els.map(e => e.dataset.name)")   # 화면 글은 task 접두어를 뗀 것 — 원래 이름은 data-name
    shown = page.eval_on_selector_all(".mo-staff .nm", "els => els.map(e => [e.dataset.name, e.textContent, e.title])")
    coord_nm = page.evaluate("() => ([...mon.tree.values()].find((n) => n.kind === 'coordinator') || {}).name")
    check("세션 이름: task 안에서는 task 접두어를 뗌 (bazaar-sim → sim), 원래 이름은 마우스 올리면. 소통용 단은 이름 자리에 '소통용'",
          ["bazaar-sim", "sim", "bazaar-sim"] in shown and [coord_nm, "관리", coord_nm] in shown
          and all(s[1] == s[0] for s in shown if not s[0].startswith("bazaar-") and s[0] != coord_nm), str(shown))
    ev_who = page.eval_on_selector_all(".mo-ev .who", "els => els.map(e => [e.textContent, e.title])")
    check("세션 이름: 사건 줄도 접두어를 떼고, 원래 이름은 title", any("→sim" in w[0].replace(" ", "") and "bazaar-sim" in w[1] for w in ev_who), str(ev_who[:4]))
    check("task 머리: 이름표가 h1, 줄임 이름은 작게", page.inner_text("#moHead h1") == page.evaluate("() => mon.detail.task.label")
          and page.inner_text("#moHead .mo-h1 .k") == "bazaar")
    # 이름은 가짜 묶음(fake_monitor.py, askp2-api 몫)이 정한다 — 여기 적지 않고 화면 데이터에서 읽음
    coord, workers = page.evaluate("() => [mon.detail.task.coordinator, [...mon.tree.values()].filter((n) => n.kind === 'session').map((n) => n.name)]")
    check("총보: 맨 위 단 = 소통용, 작업 세션·서브에이전트 단이 있음", names[:1] == [coord] and len(workers) >= 2 and set(workers) <= set(names)
          and page.locator(".mo-staff.sub").count() >= 1, str(names))
    # 진짜 길이 이름 (진짜 기록에서 "askp2-api" 가 역할 설명에 밀려 "a…"로 잘렸음) — 이름은 다 보이고 역할 설명이 줄어야
    def names_clipped() -> list:
        return page.evaluate("""() => [...document.querySelectorAll('.mo-l1 .nm')].filter((e) => e.scrollWidth > e.clientWidth + 1
            || e.getBoundingClientRect().right > e.closest('.mo-lab').getBoundingClientRect().right + 1).map((e) => e.textContent)""")
    page.evaluate("""() => { const long = ['Claude의 다중 세션 인식 수준', 'askp2-api', 'askp2-ui-longer', 'mxe2-run'];
        let i = 0; for (const n of mon.tree.values()) if (n.kind !== 'subagent') { n.name = long[i++ % long.length]; n.role = '기록 읽기(ask_panel/monitor.py 등)·요약기(Haiku)·서비스·API·SSE'; }
        document.getElementById('moStaves').innerHTML = ''; paintStaves(); }""")
    check("긴 이름: 단 머리 이름이 잘리지 않음 (1280)", not names_clipped(), str(names_clipped()))
    page.set_viewport_size({"width": 390, "height": 800}); page.wait_for_timeout(300)
    check("긴 이름: 단 머리 이름이 잘리지 않음 (390)", not names_clipped(), str(names_clipped()))
    page.set_viewport_size({"width": 1280, "height": 800})
    page.reload(); page.wait_for_selector(".mo-staff", timeout=8000)
    page.wait_for_function("document.querySelectorAll('.mo-lane ellipse').length > 0", timeout=5000)
    check("총보: 도구 호출 음표가 찍힘", True)
    # 새로고침 직후 단은 그려도 시간축 선은 다음 그림 틀에 — 바로 읽으면 가끔 0개 (12-13 browser_check 6회 중 1회)
    dashed = wait_until(lambda: page.locator(".mo-lane line[stroke-dasharray]").count() >= 1
                        and page.locator(".mo-staff:has(.mo-glyph.blocked)").count() >= 1
                        and "막힘" in page.inner_text(".mo-staff:has(.mo-glyph.blocked)"), 5)
    check("총보: 막힌 세션 = 빨간 점선 단 + 막힘 n분", bool(dashed), str(page.locator(".mo-lane line[stroke-dasharray]").count()))
    ev_box = page.locator(".mo-ev").first.bounding_box()
    check("총보: 첫 화면(1280×800)에 최근 사건이 보임", bool(ev_box) and ev_box["y"] + ev_box["height"] <= 800, str(ev_box))
    n_ev0 = page.locator(".mo-ev").count()
    notes_n = lambda: page.evaluate("[...document.querySelectorAll('.mo-lane g.notes')].reduce((a, g) => a + +g.dataset.n, 0)")
    n_notes0 = notes_n()
    grown = wait_until(lambda: page.locator(".mo-ev").count() > n_ev0, 15)
    check("실시간: 재생기가 덧붙인 사건이 새로고침 없이 목록에", bool(grown), f"{n_ev0} → {page.locator('.mo-ev').count()}")
    arrows = wait_until(lambda: page.locator(".mo-over g").count() >= 1, 10)
    check("실시간: 세션끼리 메시지 = 단 사이 화살(번호)", bool(arrows), str(page.locator(".mo-over g").count()))
    check("실시간: 음표가 늘어남", wait_until(lambda: notes_n() > n_notes0, 15), f"{n_notes0} → {notes_n()}")
    summ = wait_until(lambda: page.locator(".mo-say:not(.raw)").count() >= 1, 15)
    check("요약: 화면이 열려 있으면 한 문장 요약이 단 머리에", bool(summ))
    check("터미널 장치: 붙기 전엔 접혀 있고 총보가 전체 폭", not page.is_visible("#moTerm")
          and page.evaluate("document.getElementById('moSheet').offsetWidth") > 900)
    page.locator(".mo-staff").first.locator(".mo-lab").click()          # 소통용 = 대화형 → 붙을 수 없음 (장치는 접힌 채, 까닭은 그 단 바로 아래)
    check("못 붙는 단을 고름 → 장치는 접힌 채, 그 단 아래에 까닭 + 요약 다시 받기", not page.is_visible("#moTerm")
          and "대화형" in (page.inner_text(".mo-staff.sel > .mo-act") if page.locator(".mo-staff.sel > .mo-act").count() else "") and page.locator(".mo-staff.sel > .mo-act [data-summarize]").count() == 1, (page.inner_text(".mo-staff.sel > .mo-act") if page.locator(".mo-staff.sel > .mo-act").count() else ""))
    page.locator(".mo-staff").first.locator(".mo-lab").click()          # 고름 풀기
    check("고름 풀면 단 아래 까닭 상자도 사라짐", page.locator(".mo-act").count() == 0, str(page.locator(".mo-act").count()))
    # 12-13 개편 (사용자 캡처: 단이 1.5개만 보였음) — 끝 조건 접기 · 사건 막대 접고 펴기 + 기억 · 방금 줄 글꼴 · 낮은 화면
    page.click("#moGoalBtn"); vis1 = page.is_visible("#moGoal"); page.click("#moGoalBtn")
    check("머리: 끝 조건은 단추로 펼치고 접음 (기본은 접힘)", vis1 and not page.is_visible("#moGoal"))
    lo0 = page.get_attribute("#moLogBar", "aria-expanded")
    page.click("#moLogBar"); lo1 = page.get_attribute("#moLogBar", "aria-expanded"); ev1 = page.is_visible("#moEvs")
    page.reload(wait_until="domcontentloaded"); page.wait_for_selector(".mo-staff", timeout=5000)
    lo2 = page.get_attribute("#moLogBar", "aria-expanded"); last2 = page.inner_text("#moLogLast")
    page.click("#moLogBar")                                              # 되돌림
    check("사건 막대: 누르면 접고 펴며, 새로고침 뒤에도 그대로 (접히면 막대에 마지막 사건)",
          lo0 == "true" and lo1 == "false" and not ev1 and lo2 == "false" and bool(last2.strip()) and page.get_attribute("#moLogBar", "aria-expanded") == "true",
          f"{lo0}→{lo1}→새로고침 {lo2} '{last2[:60]}'")
    fonts = page.evaluate("""() => [...document.querySelectorAll('.mo-tool .br, .mo-tool code')].map((e) => [e.tagName, getComputedStyle(e).fontFamily.includes('monospace')])""")
    check("방금 줄: 설명문은 본문 글꼴, 날것 인자만 고정폭", any(t == "SPAN" for t, _ in fonts) and all(m == (t == "CODE") for t, m in fonts), str(fonts[:6]))
    low = browser.new_page(viewport={"width": 1265, "height": 611})    # 새 맥락 = 처음 여는 사람 → 관계 보기
    low.goto(URL + "#/t/bazaar", wait_until="domcontentloaded")
    try: low.wait_for_selector("#moRel .rel-card", timeout=10000)
    except Exception: low.screenshot(path=str(TMP / "low-fail.png")); print("낮은 화면 실패 캡처", TMP / "low-fail.png", low.inner_text("body")[:300])
    low.wait_for_timeout(800)
    low_r = low.evaluate("""() => { const sc = document.getElementById('moRel').getBoundingClientRect();
        const all = [...document.querySelectorAll('#moRel .rel-card')];
        return {open: document.getElementById('moLogBar').getAttribute('aria-expanded'), all: all.length,
                shown: all.filter((e) => { const r = e.getBoundingClientRect(); return r.top >= sc.top - 1 && r.bottom <= sc.bottom + 1; }).length}; }""")
    low.click('#moHead [data-view="time"]'); low.wait_for_selector("#moStaves .mo-staff", timeout=5000); low.wait_for_timeout(500)
    low_m = low.evaluate("""() => { const sc = document.getElementById('moScore').getBoundingClientRect();
        const all = [...document.querySelectorAll('#moStaves .mo-staff')];
        return {open: document.getElementById('moLogBar').getAttribute('aria-expanded'), all: all.length,
                shown: all.filter((e) => { const r = e.getBoundingClientRect(); return r.top >= sc.top - 1 && r.bottom <= sc.bottom + 1; }).length}; }""")
    low.close()
    check("낮은 화면(1265×611): 사건은 접혀 시작하고, 관계 보기는 카드(소통용 + 작업 세션)가 다 보임",
          low_r["open"] == "false" and low_r["all"] >= 4 and low_r["shown"] == low_r["all"], str(low_r))
    check("낮은 화면(1265×611): 시간 보기는 단이 4개 넘게 보임", low_m["shown"] >= min(5, low_m["all"]), str(low_m))

    # ── 0h. 첫 화면 대기열 (12-15 허브 → 12-19 묶음 한 장 + 카드 하나씩): 정할 것 → 답 → 세션에 들어감. 사용자 실제 창 1265×611 ──
    # 12-19 전: 개요 위 '기다리는 것' 줄(#hbWait .hb-row)을 누르면 카드(.hb-card)로 펼쳤다. 지금은 지금 카드(#qCard) 하나 + 다음 줄(.q-row), 키보드로 옮기고
    # 보내기는 5초 뒤에 실제로 나간다(그 사이 U = 취소) — 점검은 그 5초를 기다린다
    BUNDLE = TMP / "data" / "fake_monitor"
    def typed_lines(bg):
        f = BUNDLE / "typed.jsonl"
        return [json.loads(x)["line"] for x in f.read_text(encoding="utf-8").splitlines() if json.loads(x)["id"] == bg] if f.exists() else []
    hub = browser.new_page(viewport={"width": 1265, "height": 611})
    hub.add_init_script("try { localStorage.removeItem('askp.agOpen'); localStorage.removeItem('askp.later'); } catch (e) {}")
    hub_err: list[str] = []
    hub.on("pageerror", lambda e: hub_err.append(str(e)))
    hub.goto(URL + "#/")
    try: hub.wait_for_selector("#qCard", timeout=10000)
    except Exception:
        hub.screenshot(path=str(TMP / "hub-fail.png"))
        print("첫 화면 대기열 실패 캡처", TMP / "hub-fail.png", hub.evaluate("fetch('/api/hub').then(r => r.status + ' ' + r.statusText)"), hub_err[:3], hub.inner_text("#moSheet")[:300])
        raise
    hub.wait_for_timeout(500)
    def cur_k():
        return hub.get_attribute("#qCard", "data-qk") if hub.locator("#qCard").count() else None
    def open_q(k):          # 그 항목을 지금 카드로 — 다음 줄에 보이면 누르고, 8줄 밖이면 J 로 넘김
        if cur_k() != k:
            if hub.locator(f'.q-row[data-qgo-k="{k}"]').count():
                hub.click(f'.q-row[data-qgo-k="{k}"]')
            else:
                for _ in range(20):
                    if cur_k() == k:
                        break
                    hub.locator("#qCard").focus(); hub.keyboard.press("j"); hub.wait_for_timeout(150)
            hub.wait_for_selector(f'#qCard[data-qk="{k}"]', timeout=5000)
        hub.locator("#qCard").focus(); hub.wait_for_timeout(450)      # 카드가 바뀐 직후 0.4초는 키를 받지 않음 (structure §5)
    def n_q(): return int(hub.inner_text(".q-head > b.num"))
    def keys_q(): return hub.evaluate("qList('*').map(hbKey)")
    def sent_done(label, timeout=20):  # 5초 기다림 + 넣기 → '보낸 줄'이 기다림(.wait)에서 결과로
        return wait_until(lambda: next((t for t in hub.eval_on_selector_all(".hb-sent:not(.wait)", "els => els.map(e => e.textContent)") if label in t), None), timeout)
    nw = hub.evaluate("HB.data.waiting.length")
    card, one = hub.locator("#qCard").bounding_box(), hub.locator("#hmOne").bounding_box()
    nrow, more = hub.locator(".q-row").count(), (hub.inner_text(".q-morep") if hub.locator(".q-morep").count() else "")
    check("첫 화면(실제 창 1265×611): '정할 것 n' + 지금 카드 하나 전체 + 나머지는 다음 줄(수 일치, 8줄 넘으면 'n개 더') + 이 묶음 한 장 머리 (판정자 1)",
          n_q() == nw and hub.locator("#qCard").count() == 1 and card and card["y"] + card["height"] <= 611 and nrow == min(nw - 1, 8)
          and (nw - 1 <= 8 or f"{nw - 1 - 8}개 더" in more) and one and one["y"] + one["height"] <= 611, f"정할 것 {n_q()}/{nw} 카드 {card} 줄 {nrow} '{more}' 한 장 {one}")
    blk = [hub.evaluate("document.getElementById('qCard').classList.contains('blk')")] + hub.eval_on_selector_all(".q-row", "els => els.map(e => e.classList.contains('blk'))")
    # 12-19: 대기열은 프로젝트별 → 세션별. 막힘 먼저는 무리 단위로 — 막힘 든 프로젝트가 먼저, 맨 위가 지금 카드
    grp = hub.evaluate("(() => { const L = qList('*'), g = []; for (const w of L) { const t = qTopOf(w); if (!g.length || g[g.length-1][0] !== t) g.push([t, false]); if (isBlk(w)) g[g.length-1][1] = true; } return g.map(x => x[1]); })()")
    check("대기열: 막힘 든 프로젝트 무리가 먼저 (무리 안은 세션별), 맨 위가 지금 카드", blk and blk[0] and grp == sorted(grp, reverse=True), f"{blk} 무리 {grp}")
    check("대기열: 다음 줄마다 누가(세션) 또는 묶음", all(w.strip() for w in hub.eval_on_selector_all(".q-row .wo", "els => els.map(e => e.textContent)")))
    hub.goto(URL + bhref("b:바자르")); hub.wait_for_selector("#hmF .f-sec", timeout=5000)
    kids_bz = hub.eval_on_selector_all("#hmF a.f-row", "els => els.map(e => decodeURIComponent(e.getAttribute('href')).replace(/^#\\/b\\//, ''))")
    cost_bz = hub.inner_text("#hmOne .one-now")
    ftag_bz = hub.inner_text("#hmOne .one-fold") if hub.locator("#hmOne .one-fold").count() else ""
    hub.goto(URL + bhref("u:")); hub.wait_for_selector("#hmF .f-sec", timeout=5000)
    check("묶음 한 장 — 바자르는 아래 일감 둘(교정·터미널)·비용·폴더 꼬리표(the_bazaar), 딴 일은 프로젝트 미정 흐름의 개별 세션",
          sorted(kids_bz) == sorted(["t:bazaar", "t:" + T1]) and "$" in cost_bz and "the_bazaar" in ftag_bz
          and "개별" in (hub.inner_text('#hmF .f-row:has-text("딴 일")') if hub.locator('#hmF .f-row:has-text("딴 일")').count() == 1 else ""), f"{kids_bz} {cost_bz!r}")
    hub.goto(URL + "#/"); hub.wait_for_selector("#qCard", timeout=5000); hub.wait_for_timeout(300)
    cool = hub.get_attribute('#hbBand [data-band="cool"]', "title") or ""
    check("띠: 1시간 넘게 쉰 큰 세션(doc-check)만 '캐시 만료' — 일하는 딴 일(맥락 18.6만)은 아님",
          "1" in hub.inner_text('#hbBand [data-band="cool"]') and "doc-check" in cool and "13.2만" in cool and "딴 일" not in cool, cool)
    hub.click('#hbBand [data-band="cool"]'); hub.wait_for_timeout(500)
    check("띠 '캐시 만료'를 누르면 그 세션(doc-check)이 든 묶음 = 프로젝트 미정 한 장으로 (옛 폴더 키 p: 로 가서 빈 화면이 되던 것)",
          hub.evaluate("location.hash") == bhref("u:") and "doc-check" in hub.inner_text("#hmF"), hub.evaluate("location.hash"))
    hub.goto(URL + "#/"); hub.wait_for_selector("#qCard", timeout=5000); hub.wait_for_timeout(300)
    check("나무가 이름 붙은 묶음별 (묶음 줄 둘 이상, 폴더 줄 없음) + 맨 아래 쪽 '프로젝트 미정' 한 줄 + 흐름 열에 붙을 수 있는 세션 단추",
          hub.locator("#moRail a.mo-ri.tr.k-topic").count() >= 2 and hub.locator("#moRail a.mo-ri.tr.k-project").count() == 0
          and hub.locator("#moRail a.mo-ri.tr.k-unsorted").count() == 1 and hub.locator("#hmF [data-tty]").count() >= 1)
    rf = hub.evaluate("(HB.data.sessions.find((s) => s.name === 'report-fix') || {}).id")
    rfs = hub.evaluate("(HB.data.sessions.find((s) => s.name === 'report-fix') || {}).session_id")
    open_q("s:" + rfs)
    check("개별 세션 승인 대기 카드 = 허용·거절 단추 + 출처 경로에 '프로젝트 미정 · ad_report'(폴더 꼬리표)", hub.locator('#qCard [data-qgo="approve"]').count() == 1
          and hub.locator('#qCard [data-qgo="deny"]').count() == 1 and "프로젝트 미정" in hub.inner_text("#qCard .q-src") and "ad_report" in hub.inner_text("#qCard .q-src"), hub.inner_text("#qCard .q-src"))
    hub.keyboard.press("Enter"); hub.wait_for_timeout(600)
    check("승인 카드는 Enter 로 허용하지 않음 (A·단추로만) — 까닭이 카드에, 세션엔 아무것도 안 감 (structure §5)",
          cur_k() == "s:" + rfs and "Enter" in (hub.inner_text("#qCard .hb-err") if hub.locator("#qCard .hb-err").count() else "") and typed_lines(rf) == [],
          f"{cur_k()} {typed_lines(rf)}")
    sim_bg = hub.evaluate("(HB.data.sessions.find((s) => s.name === 'bazaar-sim') || {}).id")
    SIM = "a:bazaar/sim-1"
    open_q(SIM)
    n0, no_sim = n_q(), hub.inner_text("#qCard .q-no")
    hub.click('#qCard [data-qpick="1"]')
    hub.keyboard.press("r")
    check("R = 답 칸으로", hub.evaluate("document.activeElement.id") == "qIn")
    hub.keyboard.type("시험은 밤에"); hub.wait_for_timeout(4600)       # 허브 다시 읽기(4초)를 한 번 넘김 — 쓰던 글이 남아야
    check("대기열: 글을 쓰는 중 목록을 다시 읽어도 입력이 남음", hub.input_value("#qIn") == "시험은 밤에" and cur_k() == SIM)
    k0 = set(keys_q()); hub.keyboard.press("Enter"); hub.wait_for_timeout(300)
    wait_row = hub.inner_text(".hb-sent.wait") if hub.locator(".hb-sent.wait").count() else ""
    # 수(n_q)가 아니라 빠진 열쇠로 본다 — 가짜 기록이 몇 초마다 datasync 를 일함↔막힘으로 바꿔 그 사이 항목이 하나 들거나 빠질 수 있다 (12-19 run9)
    k1 = set(keys_q())
    check("보내기: 카드는 바로 다음 것으로, '보낸 줄'은 몇 초 뒤 보냄 + 취소(U)", cur_k() != SIM and k0 - k1 == {SIM} and "초 뒤 보냄" in wait_row and "취소" in wait_row
          and typed_lines(sim_bg) == [], f"{cur_k()} {n_q()}/{n0} 빠짐 {k0 - k1} {wait_row!r}")
    got_sim = sent_done(f"{no_sim} 답함")
    check("보내기: 5초 뒤 실제로 나가고 '보낸 줄'에 결과 (답이 낸 세션 bazaar-sim 에 한 줄)", bool(got_sim)
          and typed_lines(sim_bg) == ["[안건 답] sim-1 — (b) 같은 덱끼리만 — 시험은 밤에"], f"{got_sim!r} {typed_lines(sim_bg)}")
    line = next((l for l in (BUNDLE / "tasks" / "bazaar.md").read_text(encoding="utf-8").splitlines() if " sim-1 " in l), "")
    check("안건 답: task 파일 줄이 [답함] + 답·누가·시각", line.startswith("- [답함] sim-1 ") and "→ (b) 같은 덱끼리만 — 시험은 밤에 사용자 " in line, line)
    st2 = hub.evaluate("""async () => { const r = await fetch('/api/agenda/bazaar/sim-1', {method: 'POST', headers: {'content-type': 'application/json', 'x-askp-term-token': TM.token}, body: JSON.stringify({answer: '(a)'})}); return r.status; }""")
    check("같은 안건에 두 번째 답 → 409, 세션엔 한 번만", st2 == 409 and len(typed_lines(sim_bg)) == 1, f"{st2} {typed_lines(sim_bg)}")
    # 5초 안 취소 (12-19 평가 ⑦: 보낸 뒤 되돌릴 길이 없었음) — 카드가 돌아오고 task 파일·세션엔 아무것도 안 감
    M2 = "a:bazaar/main-2"
    open_q(M2)
    hub.click('#qCard [data-qpick="0"]'); hub.locator("#qCard").focus(); hub.keyboard.press("Enter"); hub.wait_for_timeout(400)
    left = cur_k() != M2
    hub.keyboard.press("u")
    back = wait_until(lambda: cur_k() == M2 and hub.locator(".hb-sent.wait").count() == 0, 3)
    hub.wait_for_timeout(5600)
    line2 = next((l for l in (BUNDLE / "tasks" / "bazaar.md").read_text(encoding="utf-8").splitlines() if " main-2 " in l), "")
    check("보내기 5초 안 U = 취소: 카드가 돌아오고 task 파일 줄은 그대로(열림)", left and bool(back) and not line2.startswith("- [답함]") and M2 in keys_q(), f"{left} {back} {line2!r}")
    # 완료 (사용자 12-18): 직접 처리했거나 상황이 바뀌어 끝난 기다림을 내림 — 세션엔 아무것도 안 감
    open_q("s:" + rfs)
    n_before, no_rf = n_q(), hub.inner_text("#qCard .q-no")
    hub.keyboard.press("d")
    done_rf = sent_done(f"{no_rf} 완료")
    hub.wait_for_timeout(800)
    check("완료(D) = 그 카드가 빠지고 세션엔 아무것도 안 감 ('보낸 줄'에 목록에서만 내림)",
          bool(done_rf) and n_q() == n_before - 1 and ("s:" + rfs) not in keys_q() and typed_lines(rf) == [] and "목록에서만" in done_rf, f"{n_before}->{n_q()} {done_rf!r} {typed_lines(rf)}")
    check("안건 카드에도 완료 (미룸·안 함 옆)", hub.evaluate("""qCardHTML(HB.data.waiting.find((w) => w.type === 'agenda' && w.item.ok && w.answerable), 0, 1).includes('data-qgo="done"')"""))
    # 12-19 새 첫 화면에서 해당 없음 — "판 줄엔 '완료로 내림' + 다시 올리기 단추": 새 화면은 개별 세션 판 줄(.hb-solo)이 없고 '다시 올리기' 단추도 없다
    #   (되돌리기는 보내기 전 5초 U 만). 서버 길(/api/waits/done undo)은 남아 있어 그 길로 올려 다음 점검을 잇는다
    hub.evaluate("async (sid) => { QB.acted.delete('s:' + sid); await hbPost('/api/waits/done', { session_id: sid, undo: true }); await hubLoad(); }", rfs)
    check("다시 올리기(서버 길) → 대기열에 돌아옴", wait_until(lambda: ("s:" + rfs) in keys_q(), 15))
    open_q("s:" + rfs)
    hub.keyboard.press("a")
    check("개별 세션 허용(A) = 5초 뒤 그 세션에 Enter 하나", wait_until(lambda: typed_lines(rf) == [""], 20), str(typed_lines(rf)))
    hub.wait_for_timeout(4500)
    check("허용한 세션은 상태가 바뀌기 전 몇 초 동안 다시 안 나옴 (두 번 누름 막기)",
          ("s:" + rfs) not in keys_q() and hub.locator(f'#qCard[data-qk="s:{rfs}"], .q-row[data-qgo-k="s:{rfs}"]').count() == 0)
    # 선택지 질문 대기 (12-15 실측 모양 input needed) — 12-18: 세션 기록의 질문(AskUserQuestion)이 단추로, 고르면 그 번호가 세션에 한 줄
    npk = hub.evaluate("(HB.data.sessions.find((s) => s.name === 'name-pick') || {}).id")
    open_q("s:" + hub.evaluate("(HB.data.sessions.find((s) => s.name === 'name-pick') || {}).session_id"))
    has_btns = (hub.locator("#qCard .q-opt").count(), hub.locator("#qCard #qIn").count(), hub.locator('#qCard [data-qgo="approve"]').count())
    labels = hub.eval_on_selector_all("#qCard .q-opt .l", "els => els.map(e => e.firstChild.textContent)")
    no_np = hub.inner_text("#qCard .q-no")
    hub.keyboard.press("2"); hub.wait_for_timeout(200)
    picked = hub.get_attribute('#qCard [data-qpick="1"]', "aria-checked")
    hub.keyboard.press("Enter")
    check("선택지 질문 카드 = 선택지 글 단추 3 + 글 칸, 승인 단추 없음, 2 → Enter 면 번호 2 가 그 세션에 한 줄 (판정자 5)",
          has_btns == (3, 1, 0) and labels == ["날짜_주제.md", "주제_날짜.md", "지금처럼 둠"] and picked == "true" and wait_until(lambda: typed_lines(npk) == ["2"], 20),
          f"{has_btns} {labels} {picked} {typed_lines(npk)}")
    sent_done(f"{no_np} 고름", 15)
    # 대화형 소통용이 낸 안건(main-1) — 넣을 길이 없으니 파일에만, 까닭이 보임
    open_q("a:bazaar/main-1")
    no_m1 = hub.inner_text("#qCard .q-no")
    hub.click('#qCard [data-qpick="0"]'); hub.click('#qCard [data-qgo="send"]')
    sent_main = sent_done(f"{no_m1} 답함")
    check("대화형 소통용의 안건은 파일에만 적고 까닭을 보임", bool(sent_main) and "대화형" in sent_main, str(sent_main))
    # 묶음 화면 — 낮은 화면은 기다림이 한 줄(수 + 가장 급한 것)로 접혀 시작, 펼치면 줄마다
    hub.goto(URL + "#/t/bazaar"); hub.wait_for_selector("#moAgBtn [data-agfold]", timeout=10000)
    bar = hub.inner_text("#moAgBtn [data-agfold]")
    check("묶음 화면(낮은 화면)은 기다림이 접혀 머리 줄 단추에 수만 (높이를 안 씀)",
          hub.get_attribute("#moAgBtn [data-agfold]", "aria-expanded") == "false" and bar.startswith("기다리는 것") and not hub.is_visible("#moAgenda"), bar)
    hub.click("#moAgBtn [data-agfold]"); hub.wait_for_selector(".hb-row", timeout=5000)
    hub.click(".hb-row >> nth=0"); hub.wait_for_selector("#moAgenda .hb-card", timeout=5000)
    check("묶음 화면에서 줄을 누르면 그 안건만 카드로 펼침", hub.locator("#moAgenda .hb-card").count() == 1)
    hub.set_viewport_size({"width": 390, "height": 844}); hub.goto(URL + "#/"); hub.wait_for_selector("#hmOne .one", timeout=10000); hub.wait_for_timeout(400)
    w390 = hub.evaluate("document.documentElement.scrollWidth")
    check("첫 화면: 폭 390 에서 가로 넘침 없음", w390 <= 390, f"scrollWidth {w390}")
    # 12-19 색 평가 2회차: 좁은 폭에서 띠가 통째로 숨어 막힘·정할 것 수가 안 보였음 → 둘째 줄
    bd390 = hub.evaluate("() => [...document.querySelectorAll('#hbBand .bd-c')].filter((e) => e.offsetParent).map((e) => e.dataset.band)")
    check("첫 화면 390: 맨 위 띠의 막힘·정할 것 알약이 보임 (0이 아닌 것)", "q" in bd390, str(bd390))
    check("첫 화면 대기열 점검 중 콘솔 오류 0", not hub_err, str(hub_err))
    hub.set_viewport_size({"width": 1265, "height": 611}); hub.goto(URL + "#/"); hub.wait_for_selector("#qCard"); hub.wait_for_timeout(600)
    shot(hub, "hub-1265")
    # 콘셉트 S5: 교신 줄은 무채 면(시간 칸으로 모음), 켜진 구간만 색 — 점을 하나씩 찍던 줄은 몰린 때 회색 빗금으로 읽혔다 (12-19)
    hub.goto(URL + "#/b/t%3Abazaar"); hub.wait_for_selector(".t-lane", timeout=10000); hub.wait_for_timeout(400)
    # 3회차: 켜진 구간은 가운데 카드와 같은 출처 — 그 세션 앞 열린 막힘 안건이 있으면 빨강 (상태 시각은 재시도마다 새로 찍혀 '방금' 점이 됐음)
    ln = hub.evaluate("""() => { const nodes = [...document.querySelectorAll('.t-node')], miss = [];
        for (const n of nodes) { const nm = n.querySelector('.t-head .n').title, want = qAll().some((w) => qWho(w) === nm && isBlk(w));
          if (want && !n.querySelector('.t-lit.blk')) miss.push(nm); }
        return {lanes: document.querySelectorAll('.t-lane').length, dots: document.querySelectorAll('.t-lane i').length, blk: document.querySelectorAll('.t-lit.blk').length, miss,
          litOk: [...document.querySelectorAll('.t-lit')].every((e) => { const r = e.getBoundingClientRect(), l = e.parentElement.getBoundingClientRect(); return r.width >= 7 && r.right <= l.right + 0.5; })}; }""")
    check("교신 줄: 점 없이 면으로, 막힘 안건이 열린 세션마다 빨간 켜진 구간이 줄 안에", ln["lanes"] > 0 and ln["dots"] == 0 and ln["blk"] > 0 and not ln["miss"] and ln["litOk"], str(ln))
    hub.goto(URL + "#/"); hub.wait_for_selector("#qCard"); hub.wait_for_timeout(400)
    # 12-18 평가자: 터미널을 열면 판이 좁아져 기다림 줄의 '무엇' 칸이 0px — 폭은 창이 아니라 칸 기준으로 줄임 (structure §4 좁은 창)
    hub.click("#hmF [data-tty] >> nth=0"); hub.wait_for_selector('#tmSt:not([data-s="none"])', state="attached", timeout=10000); hub.wait_for_timeout(1200)
    wh = hub.eval_on_selector_all(".q-row .wh", "els => els.map(e => Math.round(e.getBoundingClientRect().width))")
    check("실제 창에서 터미널을 열어도 다음 줄마다 '무엇' 칸이 남음 (100px 이상)", bool(wh) and min(wh) >= 100, str(wh))
    hub.click('[data-tm="drop"]'); hub.wait_for_timeout(400)
    # ── 0j. 정할 것 카드 = 배경 + 선택지마다 '고르면' + 같은 세션 결정은 쭉 + 전부 추천대로 (12-19) ──
    # 재생기가 유튜브 소통에 받은 말을 덧붙이면 그 세션의 블록이 '마지막 글'에서 빠진다(실제와 같음 — 세션이 다음 글에 다시 붙인다).
    # 그래서 화면 그리기는 서버가 준 모양 그대로의 항목 둘을 같은 세션으로 넣어 본다 (배경 뽑기는 tests/test_hub 가 서버에서 잰다)
    hub.goto(URL + "#/"); hub.wait_for_selector("#qCard", timeout=8000); hub.wait_for_timeout(400)
    INJ = """(() => { const base = HB.data.waiting.find((w) => w.type === 'ask'); const mk = (n, title, opts, rec, why, bg) => ({ ...base, key: 'zz:' + n, no: 90 + n,
        bundle: 'u:', ask: { kind: 'decide', title, options: opts, rec, why, label: '' }, background: bg, context: '' });
      const A = mk(1, '7~12편 정리 순서', [{k:'a',label:'올린 순'},{k:'b',label:'조회수 높은 순(9편부터)'}], 'b',
        '많이 본 편부터 노트를 찾는 사람이 많음 고르면: (a) 7편부터 차례로 — 9편 노트는 사흘 뒤 / (b) 9·8·12편 먼저 — 오늘 안에 상위 3편 끝',
        [{head:'1. 조회', lines:['9편 — 조회 3,880회 · 노트 없음']}, {head:'2. 노트를 찾는 사람', lines:['노트 링크를 누른 사람의 70%가 조회 상위 3편']}]);
      const B = mk(2, '노트 길이', [{k:'a',label:'편당 한 쪽'},{k:'b',label:'지금처럼 두세 쪽'}], 'a', '끝까지 읽은 비율이 한 쪽 노트에서 높음', []);
      HB.data.waiting = [A, B, ...HB.data.waiting.filter((w) => !String(w.key).startsWith('zz:'))]; QB.cur.set(curBundle(), 'zz:1'); paintHome(); return base.session.id ? 'bg' : 'tty'; })()"""
    kind0 = hub.evaluate(INJ); hub.wait_for_timeout(200)
    bgt = hub.inner_text("#qCard .q-bg") if hub.locator("#qCard .q-bg").count() else ""
    descs = hub.eval_on_selector_all("#qCard .q-opt small", "els => els.map(e => e.textContent)")
    check("정할 것 카드: 배경에 소제목·줄, 선택지마다 '고르면' 결과가 단추 아래에 (왜 칸에는 '고르면' 안 남음)",
          "1. 조회" in bgt and "70%" in bgt and len(descs) == 2 and "사흘 뒤" in descs[0] and "상위 3편" in descs[1]
          and "고르면" not in hub.inner_text("#qCard .q-why"), f"{bgt[:120]!r} {descs}")
    sib = hub.eval_on_selector_all("#qCard .q-sibs li", "els => els.length")
    go = hub.get_attribute("#qCard .q-sibs [data-qall]", "title") if hub.locator("#qCard .q-sibs [data-qall]").count() else (hub.get_attribute("#qCard .q-sibs .hb-copy", "data-copy") or "")
    check(f"정할 것 세션 단위: 같은 세션 결정 2개가 카드 위에 쭉 + 전부 추천대로(한 글 = 추천 둘, {kind0})",
          sib == 2 and "(b) 조회수 높은 순" in go and "(a) 편당 한 쪽" in go, f"{sib} {go!r}")
    shot(hub, "0j-session-decisions")
    # ── 0k. 살펴볼 세션 '안 보기'(까닭이 바뀔 때까지) · 프로젝트 삭제(남은 일 있으면 까닭과 거절) (12-19) ──
    hub.goto(URL + "#/"); hub.wait_for_selector("#hmF .f-sec", timeout=5000); hub.wait_for_timeout(400)
    lk = lambda: hub.eval_on_selector_all("#hmF .f-list .f-row .n", "els => els.map(e => e.innerText.split('\\n')[0])")
    # '안 보기'는 마우스를 안 올려도 보이고 줄 글·꼬리표와 겹치지 않는다 (12-19 사용자 캡처: 올려야 나오고 '넘기기 제안'과 겹침)
    hub.mouse.move(0, 0); hub.wait_for_timeout(150)
    vis = hub.evaluate("""(() => { const b = document.querySelector('#hmF .f-list li .f-hide'), t = b && b.closest('li').querySelector('.tag'), r = b && b.getBoundingClientRect();
      const o = b && getComputedStyle(b).opacity; const q = t && t.getBoundingClientRect();
      const box = b && b.closest('.f-list').getBoundingClientRect();
      return { ok: !!b && +o === 1 && r.width > 0 && r.right <= box.right + 1, overlap: !!(q && r && r.left < q.right && r.right > q.left && r.top < q.bottom && r.bottom > q.top) }; })()""")
    check("살펴볼 세션: '안 보기'가 마우스 없이도 보이고 꼬리표와 안 겹침", vis["ok"] and not vis["overlap"], str(vis))
    before = lk(); hub.click("#hmF .f-list li >> nth=0 >> .f-hide"); hub.wait_for_timeout(300)
    after = lk(); hub.reload(); hub.wait_for_selector("#hmF .f-sec", timeout=5000); hub.wait_for_timeout(400); kept = lk()
    hub.click("[data-lookshow]"); hub.wait_for_timeout(300)
    check("살펴볼 세션: '안 보기' → 그 줄만 빠지고 새로고침해도 빠진 채, '다시 보기'로 돌아옴",
          before and after == before[1:] and kept == after and lk() == before, f"{before} → {after} / {kept}")
    hub.goto(URL + bhref("b:바자르")); hub.wait_for_selector("[data-bdelopen]", timeout=5000)
    hub.click("[data-bdelopen]"); hub.wait_for_timeout(200)
    foc = hub.evaluate("document.activeElement.hasAttribute('data-bdelx')")
    hub.click("[data-bdelgo]"); err = wait_until(lambda: hub.inner_text(".one-del .hb-err") if hub.locator(".one-del .hb-err").count() else None, 5) or ""
    check("프로젝트 삭제: 확인 칸(취소에 포커스) → 남은 일 있는 바자르는 까닭과 함께 거절, 나무엔 그대로",
          foc and "진행 중 일감" in err and hub.locator('#moRail a.mo-ri[href="' + bhref("b:바자르") + '"]').count() == 1, err)
    hub.click("[data-bdelx]"); hub.wait_for_timeout(200)
    # 프로젝트 이름 바꾸기 (12-19 "나중에 바꿔도 알아서 돌아갈 수 있게") — 쓰는 동안 다시 그려도 글 유지, 있는 이름이면 '합치기',
    # 바꾸면 새 주소·나무, task 파일은 그대로인데 일감이 따라감, 옛 주소는 새 이름으로 옮겨 감, Esc 로 닫힘. 끝에 되돌려 다음 점검을 잇는다
    kids = lambda nm: hub.evaluate(f"bAll().filter((b) => b.parent === 'b:{nm}').length")
    n_kids = kids("바자르")
    hub.click("[data-brenopen]"); hub.wait_for_timeout(200)
    foc_in = hub.evaluate("document.activeElement.id") == "renIn"
    hub.fill("#renIn", "유튜브 채널 운영"); hub.wait_for_timeout(200)
    merge_lbl = hub.inner_text('.ren-form button[type="submit"]'); merge_hint = hub.inner_text(".ren-form .ren-hint")
    hub.fill("#renIn", "바자르 게임"); hub.wait_for_timeout(2600)           # 2초 다시 그리기를 지나도
    kept_val = hub.input_value("#renIn") if hub.locator("#renIn").count() else None
    hub.press("#renIn", "Enter")
    moved = wait_until(lambda: hub.evaluate("location.hash") == bhref("b:바자르 게임") and hub.locator('#moRail a.mo-ri[href="' + bhref("b:바자르 게임") + '"]').count() == 1, 6)
    check("이름 바꾸기: 칸에 포커스, 있는 이름이면 '합치기'+안내, 쓰는 동안 다시 그려도 글 유지, Enter → 새 주소·나무, 일감 그대로 따라감",
          foc_in and merge_lbl == "합치기" and "합쳐집니다" in merge_hint and kept_val == "바자르 게임" and bool(moved)
          and kids("바자르 게임") == n_kids and hub.locator('#moRail a.mo-ri[href="' + bhref("b:바자르") + '"]').count() == 0,
          f"{foc_in} {merge_lbl!r} {kept_val!r} {moved} {kids('바자르 게임')}/{n_kids}")
    hub.goto(URL + bhref("b:바자르")); old_to = wait_until(lambda: hub.evaluate("location.hash") == bhref("b:바자르 게임"), 5)
    check("이름 바꾸기: 옛 이름 주소로 들어오면 새 이름 화면으로", bool(old_to), hub.evaluate("location.hash"))
    hub.click("[data-brenopen]"); hub.wait_for_timeout(200); hub.press("#renIn", "Escape"); hub.wait_for_timeout(200)
    esc_ok = hub.locator(".ren-form").count() == 0 and hub.evaluate("document.activeElement.hasAttribute('data-brenopen')")
    hub.click("[data-brenopen]"); hub.wait_for_timeout(200); hub.fill("#renIn", "바자르"); hub.press("#renIn", "Enter")
    back = wait_until(lambda: hub.evaluate("location.hash") == bhref("b:바자르") and kids("바자르") == n_kids, 6)
    check("이름 바꾸기: Esc 로 닫히고 단추로 포커스, 원래 이름으로 되돌려 바꾸기", esc_ok and bool(back), f"{esc_ok} {back}")
    shot(hub, "10-rename")
    # ── 0i. 묶음 = 이름 붙은 주제 (12-19 재정의, structure §3.1): 나무 접기 한 번씩 · 프로젝트 미정에서 한 번 눌러 넣기 → 나무·카드가 따라감 ──
    hub.goto(URL + "#/"); hub.wait_for_selector("#qCard"); hub.wait_for_timeout(300)
    fk = hub.eval_on_selector_all("#moRail button.mo-ri.tr.fold", "els => els.map(e => e.dataset.tfold)")
    order = hub.eval_on_selector_all("#moRail a.mo-ri.tr", "els => els.map(e => [...e.classList].find(c => c.startsWith('k-')))")
    check("나무: '끝난 것' 접기는 자리마다 하나 (겹쳐 그려지지 않음) · 프로젝트 미정은 뿌리 줄 맨 아래",
          len(fk) == len(set(fk)) and order and order[-1] == "k-unsorted", f"{fk} {order}")
    n_link = hub.locator("#hmF [data-asopen]").count()
    hub.goto(URL + bhref("u:")); hub.wait_for_selector("#hmF .f-sec", timeout=5000); hub.wait_for_timeout(300)
    check("'프로젝트에 넣기'는 프로젝트 미정 한 장에서만 (전체 화면 흐름에는 없음) + 프로젝트 미정 한 장에 까닭 문단",
          n_link == 0 and hub.locator("#hmF [data-asopen]").count() >= 3 and hub.locator("#hmF .f-lead").count() == 1, f"전체 {n_link}")
    who = hub.get_attribute("#hmF [data-asopen] >> nth=0", "data-asopen")
    hub.click("#hmF [data-asopen] >> nth=0"); hub.wait_for_selector(".as-form input", timeout=3000)
    focus_ok = hub.evaluate("document.activeElement.matches('.as-form input')")
    hub.wait_for_timeout(2500)                         # 화면 새로 그리기(2초 간격)가 지나도 입력 칸이 살아 있어야 함
    hub.fill(".as-form input", ""); hub.press(".as-form input", "Enter"); hub.wait_for_timeout(300)
    empty_err = hub.inner_text("#asErr") if hub.locator("#asErr").count() else ""
    hub.fill(".as-form input", "검사 묶음"); hub.press(".as-form input", "Enter")
    moved = wait_until(lambda: hub.locator(f'#moRail a.mo-ri.tr[href="{bhref("b:검사 묶음")}"]').count() == 1, 6)
    sb = hub.evaluate(f"(HB.data.sessions.find((s) => s.session_id === {who!r}) || {{}}).bundle")
    check("프로젝트 미정 → '프로젝트에 넣기' → 입력 칸에 포커스, 새로 그려도 살아 있음, 빈 이름은 까닭, 새 이름 Enter → 나무에 그 묶음·세션이 옮겨 감",
          focus_ok and hub.locator(".as-form input").count() <= 1 and "1~40" in empty_err and bool(moved) and sb == "b:검사 묶음", f"{focus_ok} {empty_err!r} {sb}")
    shot(hub, "bundle-assigned")
    hub.close()

    # ── 0c. 관계 보기 (기본, 카드 규칙 7): 소통용 아래 작업 세션 카드, 연한 선 = 띄움, 진한 선·호 = 주고받은 메시지, 알약 = 종류별 수 ──
    # 계기: 점 총보로는 "세션들이 어떤 관계로 나눠져 있고 서로 어떤 식으로 호출하는지"가 안 읽혔음 (12-13 사용자)
    rp = browser.new_page(viewport={"width": 1280, "height": 800})     # 새 맥락 = 보기 기억 없음
    rerr: list[str] = []
    rp.on("pageerror", lambda e: rerr.append(str(e)))
    rp.on("console", lambda m: m.type == "error" and "ERR_" not in m.text and rerr.append(m.text))
    rp.goto(URL + "#/t/bazaar", wait_until="domcontentloaded"); rp.wait_for_selector("#moRel .rel-card", timeout=10000); rp.wait_for_timeout(600)
    rel = rp.evaluate("""() => ({ pressed: document.querySelector('#moHead [data-view=rel]').getAttribute('aria-pressed'),
        root: [...document.querySelectorAll('#moRel .rel-root .rel-card')].map((e) => [e.dataset.name, e.querySelector('.nm').textContent]),
        cards: [...document.querySelectorAll('#moRel .rel-row > .rel-card')].map((e) => e.dataset.name),
        sessions: [...mon.tree.values()].filter((n) => n.kind === 'session').map((n) => n.name), coord: mon.detail.task.coordinator,
        subsIn: [...document.querySelectorAll('#moRel .rel-row > .rel-card')].filter((e) => e.querySelector('.rel-subs:not([hidden]) h3')).map((e) => e.dataset.name),
        subParents: [...mon.tree.values()].filter((n) => n.kind === 'subagent').map((n) => (mon.tree.get(n.parent_key) || {}).name),
        owns: Object.fromEntries([...document.querySelectorAll('#moRel .rel-row > .rel-card')].map((e) => [e.dataset.name, (e.querySelector('.rel-owns') || {}).textContent || ''])),
        roles: Object.fromEntries((mon.detail.task.roles || []).map((r) => [r.session, r.owns || ''])),
        legend: !!document.querySelector('#moRel .mo-legend') })""")
    check("관계 보기: 처음 열면 기본 보기 = 관계 (머리 '관계' 눌림), 읽는 법 줄 있음", rel["pressed"] == "true" and rel["legend"], str(rel["pressed"]))
    check("관계 보기: 맨 위 카드 = 소통용(이름 자리 '소통용'), 그 아래 카드 = 작업 세션 전부",
          rel["root"] == [[rel["coord"], "관리"]] and sorted(rel["cards"]) == sorted(rel["sessions"]), f'{rel["root"]} {rel["cards"]}')
    sub_sess = {x for x in rel["subParents"] if x in rel["sessions"]}
    check("관계 보기: 서브에이전트는 따로 카드가 아니라 부모 카드 안 ('서브에이전트 n' 줄)", bool(sub_sess) and sub_sess <= set(rel["subsIn"]), f'{rel["subsIn"]} {sub_sess}')
    check("관계 보기: 카드에 task 역할 표의 맡은 파일 (역할 표 줄마다 그 카드가 있고 맡은 파일이 같음)",
          bool(rel["roles"]) and all(k in rel["owns"] and rel["owns"][k] == v for k, v in rel["roles"].items() if v), f'{rel["owns"]} vs {rel["roles"]}')
    # 가짜 재생은 datasync 를 working(단계 6) ↔ blocked(단계 7)로 돌린다 — 막힌 동안을 기다렸다 읽는다 (한 순간만 읽으면 시각에 따라 실패)
    rd_pills = lambda: rp.eval_on_selector_all("#moRel .rel-badge", "els => els.map((b) => [b.dataset.pair, b.textContent, b.classList.contains('blk')])")  # noqa: E731
    pills = wait_until(lambda: (lambda ps: ps if any(b for *_, b in ps) else None)(rd_pills()), 40) or rd_pills()
    want = rp.evaluate("() => [...new Set(mon.events.filter((e) => e.kind === 'message' && e.from && e.to && e.from !== e.to).map((e) => [e.from, e.to].sort().join('|')))]")
    got = sorted("|".join(sorted(p.split("\u0001"))) for p, *_ in pills)
    check("관계 보기: 메시지를 주고받은 두 세션마다 알약 하나 (화면이 받은 사건과 같은 쌍)", got == sorted(want), f"{got} vs {sorted(want)}")
    blk = [t for _, t, b in pills if b]
    check("관계 보기: 막힌 세션이 [막힘]을 보낸 쌍만 빨간 알약, 알약 글 = 종류별 수", len(blk) == 1 and "막힘" in blk[0]
          and all(any(ch.isdigit() for ch in t) for _, t, _ in pills), str(pills))
    rp.locator("#moRel .rel-badge.blk").click(); rp.wait_for_timeout(300)
    dpair = rp.get_attribute("#moRel .rel-badge.blk", "data-pair").split("\u0001")
    flt = rp.evaluate("""() => ({ open: document.getElementById('moLogBar').getAttribute('aria-expanded'), clr: !document.getElementById('moLogClr').hidden,
        who: [...document.querySelectorAll('#moEvs .mo-ev .who')].map((e) => e.title), bar: document.getElementById('moLogLast').textContent,
        pressed: document.querySelectorAll('#moRel .rel-badge[aria-pressed=true]').length })""")
    check("관계 보기: 알약 누르면 사건이 펴지고 그 두 세션 사이 메시지만 (막대에 'A ⇄ B 대화만' + '모두 보기')",
          flt["open"] == "true" and flt["clr"] and flt["pressed"] == 1 and len(flt["who"]) >= 1 and all(dpair[0] in w and dpair[1] in w for w in flt["who"])
          and "대화만" in flt["bar"], str(flt)[:300])
    shot(rp, "5-rel-pair")
    rp.click("#moLogClr"); rp.wait_for_timeout(200)
    n_all = rp.locator("#moEvs .mo-ev").count()
    check("관계 보기: '모두 보기' → 모든 사건, 알약 고름 풀림", n_all > len(flt["who"]) and rp.locator("#moLogClr").is_hidden()
          and rp.locator("#moRel .rel-badge[aria-pressed=true]").count() == 0, str(n_all))
    sa_key = rp.get_attribute("#moRel .rel-sa >> nth=0", "data-key")
    rp.locator(f'#moRel .rel-sa[data-key="{sa_key}"]').click(); rp.wait_for_timeout(200)
    sbox = rp.evaluate("""(k) => { const sa = document.querySelector(`#moRel .rel-sa[data-key="${CSS.escape(k)}"]`), b = sa.closest('.rel-card').querySelector(':scope > .mo-act');
        return { box: b ? b.textContent : '', pressed: sa.getAttribute('aria-pressed'), n: document.querySelectorAll('#moRel .mo-act').length }; }""", sa_key)
    check("관계 보기: 카드 안 서브에이전트를 누르면 고름 + 그 카드 아래 상자에 모델·못 붙는 까닭", sbox["pressed"] == "true" and sbox["n"] == 1
          and "붙을 수 없음" in sbox["box"] and "모델" in sbox["box"], str(sbox))
    rp.locator(f'#moRel .rel-sa[data-key="{sa_key}"]').click(); rp.wait_for_timeout(200)
    check("관계 보기: 다시 누르면 고름 풀리고 상자 사라짐", rp.locator("#moRel .mo-act").count() == 0)
    rp.click('#moHead [data-view="time"]'); rp.wait_for_selector("#moStaves .mo-staff", timeout=5000)
    t_store = rp.evaluate("localStorage.getItem('askp.view')")
    rp.reload(); rp.wait_for_selector("#moStaves .mo-staff", timeout=8000)
    check("보기 전환: '시간' → 총보(단·시간축·읽는 법 줄), 새로고침 뒤에도 시간", t_store == "time" and rp.locator("#moRel").count() == 0
          and rp.locator("#moScore .mo-legend").count() == 1 and rp.get_attribute('#moHead [data-view="time"]', "aria-pressed") == "true")
    rp.click('#moHead [data-view="rel"]'); rp.wait_for_selector("#moRel .rel-card", timeout=5000)
    check("보기 전환: '관계'로 돌아오고 기억", rp.evaluate("localStorage.getItem('askp.view')") == "rel")
    rp.goto(URL + "#/t/panel"); rp.wait_for_selector("#moRel .rel-row .rel-card", timeout=8000); rp.wait_for_timeout(500)
    arcs = rp.evaluate("""() => { const top = Math.min(...[...document.querySelectorAll('#moRel .rel-row > .rel-card')].map((c) => c.getBoundingClientRect().top));
        const coord = mon.detail.task.coordinator;
        return [...document.querySelectorAll('#moRel .rel-badge')].map((b) => { const [x, y] = b.dataset.pair.split('\\u0001');
          return { pair: [x, y].sort(), coord: x === coord || y === coord, above: b.getBoundingClientRect().bottom <= top + 1 }; }); }""")
    ww = [a for a in arcs if not a["coord"]]
    check("관계 보기: 작업 세션끼리 주고받은 메시지는 카드 위 호 + 알약 (panel-api ⇄ panel-ui)", len(ww) == 1 and ww[0]["above"]
          and ww[0]["pair"] == ["panel-api", "panel-ui"], str(arcs))
    sh = rp.evaluate("""() => [...document.querySelectorAll('#moRel .rel-row > .rel-card')].map((e) => [e.dataset.name,
        (e.querySelector('.rel-does') || {}).textContent || '', (e.querySelector('.rel-owns') || {}).textContent || ''])""")
    check("관계 보기: 역할 표가 짧은 이름(api·ui)이어도 카드에 맡을 일·맡은 파일 (이름이 또 나오지 않음)",
          sorted(sh) == [["panel-api", "모니터 서버 고치기", "ask_panel/*.py"], ["panel-ui", "개요 화면 다시 짜기", "ask_panel/static/**"]], str(sh))
    shot(rp, "5-rel-panel")
    rp.set_viewport_size({"width": 390, "height": 844}); rp.wait_for_timeout(600)
    over = rp.evaluate("""() => { const sh = document.getElementById('moSheet').getBoundingClientRect();
        return [...document.querySelectorAll('#moRel .rel-card, #moRel .rel-badge')].filter((e) => { const r = e.getBoundingClientRect(); return r.left < sh.left - 1 || r.right > sh.right + 1; }).map((e) => e.textContent.slice(0, 20)); }""")
    check("관계 보기 폭 390: 카드·알약이 판 밖으로 안 나감", not over, str(over))
    check("관계 보기 점검 중 화면 오류 없음", not rerr, str(rerr[:3]))
    rp.close()
    page.locator('.mo-staff:has(.mo-glyph.blocked) .mo-lab').click()
    blocked_name = page.get_attribute('.mo-staff:has(.mo-glyph.blocked) .mo-l1 .nm', 'data-name')   # 화면 글은 접두어를 뗀 것
    check("세션 고르기 → 터미널 칸 머리가 그 세션", blocked_name in page.inner_text("#moTermWho")
          and page.locator(".mo-staff.sel").count() == 1)
    shot(page, "4-task")

    # ── 0b. 터미널 칸 (tasks/askp4.md): 단 머리 → 그 세션의 attach 화면, 입력·한글 조합·창 크기·슬래시, 잠김, 닫기, 새 세션 ──
    # 가짜 claude(session_dashboard.fake_term): attach = raw 에코 ("받음: <줄>", 창이 바뀌면 "[크기 c×r]"), --bg = id 찍고 가짜 묶음에 세션 더함
    def xrows() -> str:
        return page.evaluate("[...document.querySelectorAll('#tmScreen .xterm-rows > div')].map(d => d.textContent).join('\\n')")

    def term_live() -> int:
        with urllib.request.urlopen(URL + "api/term") as f:
            return json.loads(f.read())["live"]

    tm_name = blocked_name
    tm_id = page.evaluate("() => [...mon.tree.values()].find((n) => n.name === %s).attach.id" % json.dumps(tm_name))
    opened = wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open", 8)
    check("터미널: 단 머리를 누르면 그 세션에 붙음 (붙음 표시)", bool(opened), page.get_attribute("#tmSt", "data-s") or "")
    check("터미널: 화면에 그 세션의 attach (id 일치)", bool(wait_until(lambda: f"attach {tm_id}" in xrows(), 5)), xrows()[:120])
    check("터미널: 붙은 동안 '입력이 바로 들어감' 줄 + 붙은 단에 장치 막대 + 칸 넓어짐",
          page.is_visible("#tmLive") and "입력이 바로 들어감" in page.inner_text("#tmLive")
          and page.locator(".mo-staff.tty").count() == 1 and page.evaluate("document.getElementById('moView').classList.contains('term-on')"))
    page.keyboard.type("hello")
    page.keyboard.press("Enter")
    check("터미널: 키 입력이 세션에 들어가고 답이 돌아옴", bool(wait_until(lambda: "받음: hello" in xrows(), 5)), xrows()[-200:])
    cdp = page.context.new_cdp_session(page)                 # 한글 IME 조합: ㅎ → 하 → 한 (조합 중) → 확정, 글 → 확정
    for comp in ("ㅎ", "하", "한"):
        cdp.send("Input.imeSetComposition", {"text": comp, "selectionStart": 1, "selectionEnd": 1})
        page.wait_for_timeout(40)
    cdp.send("Input.insertText", {"text": "한"})
    for comp in ("ㄱ", "그", "글"):
        cdp.send("Input.imeSetComposition", {"text": comp, "selectionStart": 1, "selectionEnd": 1})
        page.wait_for_timeout(40)
    cdp.send("Input.insertText", {"text": "글"})
    page.keyboard.press("Enter")
    got = wait_until(lambda: "받음:" in xrows().split("받음: hello", 1)[-1], 5)
    tail_line = [ln for ln in xrows().split("\n") if ln.startswith("받음:")][-1:] or [""]
    check("터미널: 한글 조합 입력이 한 번씩만 들어감 (받음: 한글)", bool(got) and tail_line[0].replace(" ", "") == "받음:한글", repr(tail_line[0]))
    page.keyboard.type("/help")
    page.keyboard.press("Enter")
    check("터미널: 슬래시 명령이 화면에 가로채이지 않고 세션으로", bool(wait_until(lambda: "받음: /help" in xrows(), 5)))
    cols0 = page.evaluate("TM.xt.cols")
    page.set_viewport_size({"width": 1440, "height": 800})
    resized = wait_until(lambda: page.evaluate("TM.xt.cols") != cols0 and f"[크기 {page.evaluate('TM.xt.cols')}×" in xrows(), 5)
    check("터미널: 창 크기를 바꾸면 세션 PTY 크기도 바뀜", bool(resized), f"{cols0} → {page.evaluate('TM.xt.cols')}")
    page.set_viewport_size({"width": 1280, "height": 800}); page.wait_for_timeout(200)
    shot(page, "5-term-attached")
    page.locator(".mo-staff").first.locator(".mo-lab").click()          # 소통용 = 대화형 → 붙을 수 없음
    check("터미널: 붙을 수 없는 단(대화형 소통용)을 누르면 까닭만, 붙은 터미널은 그대로",
          "못 붙음" in page.inner_text("#tmLive") and "대화형" in page.inner_text("#tmLive")
          and page.get_attribute("#tmSt", "data-s") == "open" and tm_name in page.inner_text("#moTermWho"))
    check("터미널: 그때도 고른 면은 붙은 단에 그대로 (고른 단 = 터미널 대상)", page.locator(".mo-staff.sel").count() == 1
          and tm_name == page.get_attribute(".mo-staff.sel .nm", "data-name") and page.locator(".mo-staff.sel.tty").count() == 1)
    shot(page, "5-term-locked-note")
    # 다른 출처 페이지는 토큰을 알아도 붙지 못한다 (실제 브라우저가 싣는 Origin 으로)
    import http.server
    evil_dir = TMP / "evil"; evil_dir.mkdir()
    tok = page.evaluate("TM.token")
    (evil_dir / "index.html").write_text(f"""<!doctype html><script>
      window.r = 'wait'; const ws = new WebSocket('ws://127.0.0.1:{PORT}/api/term/ws?t={tok}&id={tm_id}');
      ws.onopen = () => window.r = 'open'; ws.onclose = () => {{ if (window.r === 'wait') window.r = 'refused'; }};</script>""")
    evil_port = free_port()
    evil = http.server.ThreadingHTTPServer(("127.0.0.1", evil_port), lambda *a: http.server.SimpleHTTPRequestHandler(*a, directory=str(evil_dir)))
    threading.Thread(target=evil.serve_forever, daemon=True).start()
    ep = browser.new_page()
    ep.goto(f"http://127.0.0.1:{evil_port}/")
    ep.wait_for_function("window.r !== 'wait'", timeout=5000)
    check("터미널: 다른 출처 페이지의 WebSocket 은 토큰이 맞아도 거부", ep.evaluate("window.r") == "refused", ep.evaluate("window.r"))
    ep.close(); evil.shutdown()
    page.click('#tmActs [data-tm="drop"]')
    check("터미널: 닫기 → 칸이 비고 넓힘이 풀림, 서버의 attach 도 끝", page.get_attribute("#tmSt", "data-s") == "none"
          and not page.evaluate("document.getElementById('moView').classList.contains('term-on')") and bool(wait_until(lambda: term_live() == 0, 5)),
          f"live {term_live()}")
    page.locator(f'.mo-staff:has(.mo-glyph.blocked) .mo-lab').click()
    wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open", 8)
    page.reload(); page.wait_for_selector(".mo-staff", timeout=8000)
    check("터미널: 탭 새로고침(=닫기) → 서버의 attach 정리 (세션은 그대로)", bool(wait_until(lambda: term_live() == 0, 5)), f"live {term_live()}")
    check("새로고침 뒤 붙은 세션 없음 → 장치 접힘", not page.is_visible("#moTerm"))
    page.click('#moSheet [data-tm="new"]')
    check("새 세션: 총보 머리의 '새 세션' → 장치가 펴지고 이름 칸", page.is_visible("#moTerm") and page.is_visible("#tmName"))
    page.click('#moTerm [data-tm="cancel"]')
    check("새 세션: 취소 → 장치 다시 접힘", bool(wait_until(lambda: not page.is_visible("#moTerm"), 3)))
    page.click('#moSheet [data-tm="new"]')
    page.fill("#tmName", "a b")
    page.click("#tmNewGo")
    check("새 세션: 빈칸 든 이름은 화면에서 막고 까닭", "빈칸" in page.inner_text("#tmNewErr") and page.get_attribute("#tmName", "aria-invalid") == "true")
    shot(page, "5-term-new-form")
    page.fill("#tmName", "bz-term")
    page.click("#tmNewGo")
    new_open = wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open" and "bz-term" in page.inner_text("#moTermWho"), 10)
    check("새 세션: 띄우고 바로 붙음", bool(new_open), page.inner_text("#moTermWho"))
    on_score = wait_until(lambda: "bz-term" in page.eval_on_selector_all(".mo-staff .nm", "els => els.map(e => e.textContent)"), 10)
    check("새 세션: 총보에 단으로 보임 (task 파일 ## 세션 줄)", bool(on_score)
          and "띄움 `bz-term`" in (srv.app.state.monitor.task_path("bazaar").read_text(encoding="utf-8")))
    check("새 세션: 새 단에 장치 막대 + 고른 면 (터미널이 붙은 단)", bool(wait_until(lambda: page.locator(".mo-staff.tty.sel").count() == 1
          and "bz-term" in page.inner_text(".mo-staff.tty.sel .nm"), 5)))
    shot(page, "5-term-new-attached")
    page.set_viewport_size({"width": 390, "height": 800}); page.wait_for_timeout(400)
    w390t = page.evaluate("document.documentElement.scrollWidth")
    check("터미널: 폭 390 에서 붙은 채로 가로 넘침 없음", w390t <= 390, f"scrollWidth {w390t}")
    page.locator("#moTerm").scroll_into_view_if_needed(); shot(page, "5-term-390")
    page.set_viewport_size({"width": 1280, "height": 800})
    page.click('#tmActs [data-tm="drop"]')
    check("터미널 점검 중 화면 오류 없음", not errors, str(errors[:3]))
    page.locator('.mo-staff:has(.mo-glyph.blocked) .mo-lab').first.click()
    page.click('#tmActs [data-tm="drop"]')

    # ── 0c. 새 작업 (tasks/askp6.md): 목록 버튼 → task 없이 소통용을 띄우고 붙음 → 시작 중 → 그 세션이 task 파일을 쓰면 그 task 로 ──
    page.goto(URL + "#/ask"); page.wait_for_selector("#q", timeout=8000)
    page.click('[data-act="new-work"]')
    check("새 작업: 질문 화면에서 눌러도 총보 쪽으로 와 폼이 펴짐, 묶음을 아직 안 정했으니 묶음 칸에 포커스",
          bool(wait_until(lambda: page.is_visible("#tmWork"), 5)) and page.evaluate("document.activeElement.id") == "twBundle"
          and page.get_attribute('[data-act="new-work"]', "aria-expanded") == "true")
    shot(page, "6-new-work-form")
    page.keyboard.press("Escape")
    check("새 작업: Esc → 폼 닫히고 장치 접힘, 버튼에 포커스", bool(wait_until(lambda: not page.is_visible("#moTerm"), 3))
          and page.evaluate("document.activeElement.dataset.act") == "new-work")
    page.click('[data-act="new-work"]')
    page.fill("#twPrompt", "작은 일")
    page.click("#twGo")
    check("새 작업: 묶음 없이 띄우면 화면에서 막고 묶음 칸에 까닭·포커스 (묶음 필수 — 12-19)",
          "프로젝트" in page.inner_text("#twErr") and page.get_attribute("#twBundle", "aria-invalid") == "true"
          and page.evaluate("document.activeElement.id") == "twBundle")
    page.fill("#twBundle", "시험 묶음")
    page.fill("#twPrompt", "-x 해")
    page.click("#twGo")
    check("새 작업: '-' 로 시작하는 첫 지시는 화면에서 막고 까닭", "'-'" in page.inner_text("#twErr") and page.get_attribute("#twPrompt", "aria-invalid") == "true")
    page.fill("#twPrompt", "작은 일 하나 — multi-session 스킬로 나눠 진행")
    check("새 작업: 고치면 오류 글이 사라짐", bool(wait_until(lambda: page.inner_text("#twErr").strip() == "", 2)))
    page.fill("#twName", "a b")
    page.click("#twGo")
    check("새 작업: 빈칸 든 이름은 화면에서 막음", page.get_attribute("#twName", "aria-invalid") == "true")
    page.fill("#twName", "kick")
    page.select_option("#twModel", "haiku")
    page.focus("#twPrompt"); page.keyboard.press("Control+Enter")
    opened = wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open" and "kick" in page.inner_text("#moTermWho"), 10)
    check("새 작업: Ctrl+Enter 로 띄우고 바로 붙음", bool(opened), page.inner_text("#moTermWho"))
    prow = wait_until(lambda: page.locator('#moRail .mo-pi.tty [data-pend]').count() == 1, 8)
    page.click("#moRailBtn"); page.wait_for_timeout(300)        # 12-19: 1001~1399 폭에서 터미널을 붙이면 나무는 '목록' 서랍으로 (structure §4 좁은 창)
    check("새 작업: 왼쪽(붙은 동안은 '목록' 서랍) '시작 중'에 보이고 붙은 줄 표시", bool(prow) and "시작 중" in page.inner_text("#moRail")
          and "작은 일 하나" in page.inner_text("#moRail .mo-pi"))
    page.keyboard.press("Escape"); page.wait_for_timeout(200)
    shot(page, "6-new-work-attached")
    page.click('#tmActs [data-tm="drop"]')
    check("새 작업: 닫으면 붙은 줄 표시만 빠지고 시작 중은 그대로", bool(wait_until(lambda: page.locator("#moRail .mo-pi.tty").count() == 0, 3))
          and page.locator("#moRail [data-pend]").count() == 1)
    page.reload(); page.wait_for_selector("#moRail [data-pend]", timeout=8000)
    page.click("#moRail [data-pend]")
    check("새 작업: 새로고침 뒤에도 시작 중 → 눌러서 다시 붙음", bool(wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open", 8)))
    page.set_viewport_size({"width": 390, "height": 800}); page.wait_for_timeout(300)
    page.click("#moRailBtn"); page.wait_for_timeout(300)
    w390n = page.evaluate("document.documentElement.scrollWidth")
    check("새 작업: 폭 390 서랍에 시작 중·새 작업, 가로 넘침 없음", page.is_visible("#moRail [data-pend]") and page.is_visible('[data-act="new-work"]') and w390n <= 390, f"scrollWidth {w390n}")
    shot(page, "6-new-work-390")
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1280, "height": 800})
    kick_name = page.evaluate("mon.pending[0].name")
    tasks_dir = srv.app.state.monitor.tasks_dir
    (tasks_dir / "kickoff.md").write_text(f"# kickoff — 새 작업 시험\n끝 조건: 파일 하나\n소통용: {kick_name}\n\n## 역할\n\n## 결정\n\n## 상태\n\n## 세션\n", encoding="utf-8")
    kick_row = f'#moRail a.mo-ri.tr[href="{bhref("t:kickoff")}"]'
    # 12-19: 나무는 묶음(허브 다시 읽기 4초)에서 그린다 — 진행 중이면 접힌 '끝난 것' 밖에 줄이 보임. 옛 '준비 중' 글은 나무 줄에 없어(숫자·기호만) 해당 없음
    moved = wait_until(lambda: page.locator("#moRail [data-pend]").count() == 0 and page.locator(kick_row).count() == 1, 15)
    check("새 작업: 그 세션이 task 파일(소통용: 이름)을 쓰면 시작 중에서 빠지고 나무에 진행 중 묶음으로 (접힌 끝난 것 밖)", bool(moved))
    if not page.is_visible(kick_row):                         # 터미널이 붙어 있으면 나무는 '목록' 서랍 안
        page.click("#moRailBtn"); page.wait_for_timeout(300)
    page.click(kick_row); page.wait_for_selector("#hmF a.f-more", timeout=8000)
    page.click("#hmF a.f-more")                                 # 묶음 한 장 → 흐름 열 '총보 · 관계 자세히'
    page.wait_for_selector(".mo-staff", timeout=8000)
    page.locator(".mo-staff .mo-lab").first.click()
    check("새 작업: 옮겨 간 task 의 소통용 단 → 같은 세션에 붙음 (터미널 그대로)",
          bool(wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open" and "kick" in page.inner_text("#moTermWho"), 6)))
    shot(page, "6-new-work-claimed")
    page.click('#tmActs [data-tm="drop"]')
    page.click('[data-act="new-work"]')
    pre_b = page.input_value("#twBundle")
    page.click("#twGo")                 # 이름·지시 없이 → 자동 이름 (묶음은 지금 보던 총보의 묶음이 미리 채워짐)
    wait_until(lambda: page.get_attribute("#tmSt", "data-s") == "open", 10)
    auto = page.evaluate("mon.pending.map(p => [p.name, p.bundle])")
    check("새 작업: 총보(시험 묶음의 일감)를 보다 열면 그 묶음이 미리 채워지고, 이름 없이 띄우면 work-월일-시분",
          pre_b == "시험 묶음" and len(auto) == 1 and auto[0][0].startswith("work-") and auto[0][1] == "시험 묶음", f"{pre_b!r} {auto}")
    page.click('#tmActs [data-tm="drop"]')
    page.click("#moRail [data-dismiss]")
    check("새 작업: × → 시작 중에서 빠짐 (세션은 그대로)", bool(wait_until(lambda: page.locator("#moRail .mo-pi").count() == 0, 4))
          and len(srv.app.state.monitor.pending()) == 0)
    check("새 작업: 빼면 포커스가 새 작업 버튼으로", page.evaluate("document.activeElement.dataset.act") == "new-work")
    page.goto(URL + "#/t/bazaar"); page.wait_for_selector(".mo-staff", timeout=8000)
    (tasks_dir / "kickoff.md").unlink()
    wait_until(lambda: page.locator(f'#moRail a.mo-ri.tr[href="{bhref("t:kickoff")}"]').count() == 0, 8)
    check("새 작업 점검 중 화면 오류 없음", not errors, str(errors[:3]))

    page.click('.mo-range button[data-r="all"]')
    check("시간 범위 '처음부터' 눌러도 오류 없음", page.get_attribute('.mo-range button[data-r="all"]', "aria-pressed") == "true" and not errors)
    # askp3 2번: 오른쪽 끝 '지금 hh:mm' 과 앞 눈금이 겹쳤음 (1440 진짜 기록) / 3번: 단 머리 높이가 요약·도구 줄 유무로 달랐음
    TICKS = """(box) => { const t = [...document.querySelectorAll(box + ' .mo-tk')].map(e => e.getBoundingClientRect());
        return t.slice(1).filter((r, i) => r.left < t[i].right + 4).length; }"""
    overlaps, heights = [], {}
    for vw in (1440, 1280, 1100, 390):
        page.set_viewport_size({"width": vw, "height": 900}); page.wait_for_timeout(250)
        for r in ("10m", "40m", "2h", "all"):
            page.click(f'.mo-range button[data-r="{r}"]'); page.wait_for_timeout(120)
            if page.evaluate(TICKS, "#moTicks"):
                overlaps.append(f"{vw} {r}")
        heights[vw] = sorted(set(page.evaluate("() => [...document.querySelectorAll('.mo-staff:not(.sub):not(.folded) .mo-lab')].map(e => Math.round(e.getBoundingClientRect().height))")))
    page.set_viewport_size({"width": 1280, "height": 800})
    check("총보 눈금: '지금'과 앞 눈금이 겹치지 않음 (폭 4 × 범위 4)", not overlaps, str(overlaps))
    check("총보 단 머리 높이가 폭마다 한 가지 (요약·도구 줄 자리 고정)", all(len(h) == 1 for h in heights.values()), str(heights))
    page.click("#moMeterBtn")
    page.check('#moSumMenu input[value="off"]')
    off = wait_until(lambda: "꺼짐" in page.inner_text("#moMeterBtn"), 5)
    check("요약기 끄기 → 계량기에 '요약 꺼짐'", bool(off))
    page.click("#moMeterBtn") if page.is_hidden("#moSumMenu") else None
    page.check('#moSumMenu input[value="haiku"]')
    wait_until(lambda: "Haiku" in page.inner_text("#moMeterBtn"), 5)
    page.keyboard.press("Escape")
    page.goto(URL + "#/t/없는-task")
    page.wait_for_selector(".mo-empty", timeout=5000)
    check("없는 task 주소 → '찾지 못했습니다' + 개요로", "찾지 못했" in page.inner_text("#moSheet"))
    errors[:] = [e for e in errors if "404" not in e]   # 위 점검이 일부러 낸 404 (없는 task) — 다른 오류는 남김
    page.set_viewport_size({"width": 390, "height": 800})
    for hsh in ("#/", "#/t/bazaar"):
        page.goto(URL + hsh); page.wait_for_timeout(1200)
        w390 = page.evaluate("document.documentElement.scrollWidth")
        check(f"폭 390 {hsh}: 가로 넘침 없음", w390 <= 390, f"scrollWidth {w390}")
    shot(page, "4-task-390")
    # 좁은 폭: 목록은 서랍 — 머리 '목록' 단추에 지금 있는 곳 이름, 열고 task 를 누르면 그 task 로 가며 닫힘, Esc 로도 닫힘
    bz_label = page.evaluate("() => mon.tasks.find((t) => t.name === 'bazaar').label")
    check("폭 390: 목록은 숨고 머리 단추에 지금 task 이름표", not page.is_visible("#moRail a.mo-ri") and bz_label in page.inner_text("#moRailBtn"),
          f"{page.inner_text('#moRailBtn')!r} / {bz_label!r}")
    page.click("#moRailBtn")
    check("폭 390: 목록 단추 → 서랍이 열리고 고른 곳에 포커스", bool(wait_until(lambda: page.is_visible("#moRail a.mo-ri"), 2))
          and page.evaluate("document.activeElement.getAttribute('aria-current')") == "page")
    page.click(f'#moRail a.mo-ri.tr[href="{bhref("t:panel")}"]')
    check("폭 390: 서랍에서 묶음 누름 → 그 묶음 한 장으로, 서랍 닫힘", page.evaluate("location.hash") == bhref("t:panel")
          and bool(wait_until(lambda: not page.is_visible("#moRail a.mo-ri"), 2)))
    page.click("#moRailBtn"); page.wait_for_timeout(250); page.keyboard.press("Escape")
    check("폭 390: Esc → 서랍 닫히고 포커스는 목록 단추로", bool(wait_until(lambda: not page.is_visible("#moRail a.mo-ri"), 2))
          and page.evaluate("document.activeElement.id") == "moRailBtn")
    page.set_viewport_size({"width": 1280, "height": 800})

    if ARGS.part == "monitor":
        check("콘솔 오류 0건 (monitor 까지)", not errors, "; ".join(errors[:3]))
        browser.close(); srv.stop()
        print(f"\n{sum(results)}/{len(results)} PASS (monitor 만)"); sys.exit(0 if all(results) else 1)
    # ── 1. 질문 탭 (질문 총보 + 답 판) ──
    def staves() -> list[dict]:
        """질문 총보의 줄을 위(새것)부터: 상태·질문·둘째 줄·끝 시각."""
        return page.evaluate("""() => [...document.querySelectorAll('#akStaves .ak-staff[data-id]')].map(s => ({
            id: s.dataset.id, status: s.dataset.status, end: Number(s.dataset.end) || 0, backend: s.dataset.backend,
            q: s.querySelector('.qt').textContent, l2: (s.querySelector('.ak-l2') || {}).textContent || '', cls: s.className }))""")

    def staff(prefix: str) -> dict:
        return next((s for s in staves() if s["q"].startswith(prefix)), {})

    def read() -> dict:
        return page.evaluate("""() => { const r = document.getElementById('akRead'), t = (s) => (r.querySelector(s) || {}).textContent || '';
            return {id: r.dataset.id, q: t('h2'), st: t('.rd-st'), body: t('.rd-body'), tools: t('.rd-tools')}; }""")

    def open_staff(sid: str) -> None:
        page.click(f'.ak-staff[data-id="{sid}"] .ak-lab')

    page.goto(URL + "#/ask")
    page.wait_for_selector("#conn[data-state=ok]", timeout=8000)
    check("첫 화면: 빈 총보 안내", page.locator(".ak-empty").is_visible())
    check("첫 화면: 입력창에 포커스", page.evaluate("document.activeElement.id") == "q")
    check("첫 화면: Anthropic 전송 안내가 보임", "Anthropic" in page.inner_text("#padNote"))
    check("첫 화면: 답 판은 '고른 질문 없음' 안내", "고른 질문 없음" in page.inner_text("#akRead"))
    shot(page, "3-empty")

    # ── 2. 핵심 과업: 질문 3개를 연달아 (입력 수를 센다) ──
    qs = ["화자 분리 모델을 바꾸면 뭐가 달라져? [n=700] [delay=0.06]",
          "청크 크기 기본값은 왜 그렇게 정했어? [n=420] [delay=0.05]",
          "SSE 6개 제한은 HTTP/2 에서도 그래? [n=150] [delay=0.04]"]
    actions = 0
    t0 = time.time()
    for q in qs:
        page.fill("#q", q); actions += 1          # 입력
        page.keyboard.press("Enter"); actions += 1  # 넣기
        blocked = page.evaluate("document.getElementById('q').value") != "" or page.evaluate("document.activeElement.id") != "q"
        if blocked:
            break
    check("입력이 막히지 않음: Enter 직후 입력창이 비고 포커스 유지", not blocked)
    check("질문 3개를 넣는 데 걸린 시간 2초 미만", time.time() - t0 < 2, f"{time.time() - t0:.2f}초, 입력·키 {actions}번")
    both = wait_until(lambda: (lambda ss: len(ss) == 3 and all(s["status"] == "running" and s["l2"].startswith("…") for s in ss))(staves()), 4)
    check("세 답이 동시에 각 줄에 흐름 (셋 다 만드는 중 + 줄마다 답 끝부분)", bool(both), str([(s["status"], s["l2"][:20]) for s in staves()]))
    if not both:
        print("DIAG three:", [(s["q"][:16], s["status"], s["l2"][:30]) for s in staves()], page.inner_text("#padNote"), errors[-3:], reqlog[-8:])
    l2a = [s["l2"] for s in staves()]
    r1 = len(read()["body"])
    # 고정 대기 대신 셋 다 바뀔 때까지 (부하가 걸리면 0.6초 안에 못 바뀔 수 있다)
    l2b = wait_until(lambda: (lambda b: b if len(b) == 3 and all(x != y for x, y in zip(l2a, b)) else None)([s["l2"] for s in staves()]), 3) or [s["l2"] for s in staves()]
    check("세 줄 모두 답 끝부분이 바뀜 (동시 진행)", len(l2a) == 3 and all(a != b for a, b in zip(l2a, l2b)), f"{[x[-12:] for x in l2a]} → {[x[-12:] for x in l2b]}")
    # 답 판은 다음 그림 틀(rAF)에 그려진다 — 줄이 바뀐 직후에 바로 읽으면 아직 이전 글 (12-12 동시 실행 7회 중 1회)
    rd = wait_until(lambda: (lambda r: r if len(r["body"]) > r1 else None)(read()), 3) or read()
    check("처음 넣은 질문이 답 판에 뜨고 글이 흐름", rd["q"].startswith("화자") and len(rd["body"]) > r1, f"{rd['q'][:10]} {r1} → {len(rd['body'])}")
    check("총보 위가 새 질문 (넣은 순서의 반대)", [s["q"].split()[0] for s in staves()] == ["SSE", "청크", "화자"], str([s["q"].split()[0] for s in staves()]))
    shot(page, "3-streaming")
    done3 = wait_until(lambda: (lambda ss: len(ss) == 3 and all(s["status"] == "done" for s in ss))(staves()), 25)
    check("셋 다 끝남", bool(done3))
    # 줄이 'done' 이 되는 때(thread 이벤트 → 다음 그림 틀)와 그 대화를 다시 받아 총보·세기를 다시 그리고 답 판에 떠 있던 답을 '읽음' 처리하는 때
    # (loadThread → paintScore·paintRead → markSeen)는 따로다. 그 사이(받기 한 번, 느리면 수백 ms)에 읽으면 '화자' 가 아직 굵고 세기도 이전 값
    # (7회 중 1회, 12-13 — 받기를 0.25초 늦추면 매번 재현). 기다릴 것 = 답 판에 떠 있는 대화의 읽음 처리 + 세기가 3 으로 바뀜.
    settled = wait_until(lambda: (lambda ss, rid: bool(rid) and not any(s["id"] == rid and "unread" in s["cls"] for s in ss)
                                  and page.inner_text("#nDone") == "3" and page.inner_text("#nRun") == "0")(staves(), read()["id"]), 5)
    check("끝난 직후: 답 판에 떠 있던 답은 읽음 처리, 세기 3", bool(settled), f"{[(s['q'][:3], s['cls']) for s in staves()]} {page.inner_text('#akCount')}")
    order =[s["q"].split()[0] for s in sorted(staves(), key=lambda s: s["end"])]
    check("끝난 순서 = 짧은 답부터 (SSE → 청크 → 화자)", order == ["SSE", "청크", "화자"], str(order))
    check("끝난 줄: '나옴 시각 · 걸림' 둘째 줄 3개", sum("나옴" in s["l2"] and "걸림" in s["l2"] for s in staves()) == 3)
    check("세기: 만드는 중 0 · 나옴 3", page.inner_text("#nDone") == "3" and page.inner_text("#nRun") == "0")
    unread = [s["q"].split()[0] for s in staves() if "unread" in s["cls"]]
    check("안 읽은 답만 굵게 (답 판에 떠 있던 '화자'는 읽음)", sorted(unread) == ["SSE", "청크"], str(unread))
    ask_ticks = page.evaluate(TICKS, "#akTicks")
    check("질문 총보 눈금도 겹치지 않음", not ask_ticks, str(ask_ticks))
    page.evaluate("() => { st.sel = null; paintRead(); }")   # 고른 것 없음 → 안 읽은 답 목록 (먼저 나온 것부터)
    queue = page.eval_on_selector_all("#akRead .rd-queue .qt", "els => els.map(e => e.textContent.split(' ')[0])")
    check("답 판 빈 칸: 안 읽은 답을 먼저 나온 순서로", queue == ["SSE", "청크"], str(queue))
    page.click("#akRead .rd-queue button >> nth=0")
    nxt = page.inner_text("#akRead .rd-next button") if page.locator("#akRead .rd-next button").count() else ""
    check("답 판: '다음에 나온 답' = 끝난 순서의 다음 (SSE → 청크)", read()["q"].startswith("SSE") and nxt.startswith("청크"), nxt[:20])
    page.click("#akRead .rd-next button")
    all_read = wait_until(lambda: read()["q"].startswith("청크") and not [s for s in staves() if "unread" in s["cls"]], 2)
    check("'다음에 나온 답'을 누르면 그 답으로 + 읽음 처리", bool(all_read), str([s["q"][:6] for s in staves() if "unread" in s["cls"]]))
    shot(page, "3-done")

    # ── 2b. 도구를 쓰는 동안: 줄과 답 판에 '찾는 중' + 초 (진짜: 첫 글자까지 67.8초, Grep 52초 동안 빈 화면이었음) ──
    page.fill("#q", "도구를 쓰는 질문 [tool=Grep:3] [n=80]")
    page.keyboard.press("Enter")
    tool_l2 = wait_until(lambda: (lambda s: s and "찾는 중" in s["l2"] and "Grep" in s["l2"])(staff("도구를")), 4)
    check("도구 쓰는 중: 줄 둘째 줄에 '찾는 중 Grep 인자'", bool(tool_l2), staff("도구를").get("l2", ""))
    # 1초 시계가 한 번 돌 때까지 기다린다 (고정 1.2초는 부하가 걸리면 시계가 아직 안 돌아 흔들렸다 — 12-12 동시 실행)
    s1 = staff("도구를").get("l2", "")
    s2 = wait_until(lambda: (lambda v: v if v != s1 and "찾는 중" in v else None)(staff("도구를").get("l2", "")), 2.5) or staff("도구를").get("l2", "")
    check("도구 쓰는 중: 초가 늘어남", s1 != s2 and "찾는 중" in s2 and "초" in s2, f"{s1} → {s2}")
    open_staff(staff("도구를")["id"])
    check("답 판: 지금 쓰는 도구 줄 (찾는 중 Grep + 인자 + 초)", "찾는 중 Grep" in read()["tools"] and "가짜 Grep 인자" in read()["tools"], read()["tools"])
    check("총보: 도구 음표가 줄 위에", page.locator(f'.ak-staff[data-id="{staff("도구를")["id"]}"] ellipse.note').count() == 1)
    shot(page, "3-tool")
    # 줄이 done 이 된 뒤 답 판 도구 줄이 바뀌는 것은 대화를 다시 받은 뒤 — 같은 틀 (위 settled 와 같은 경합)
    tdone = wait_until(lambda: staff("도구를").get("status") == "done" and "찾는 중" not in read()["tools"] and "3초" in read()["tools"], 8)
    check("도구 끝 → 나옴 + 답 판 도구 줄에 걸린 초", bool(tdone) and "찾는 중" not in read()["tools"] and "3초" in read()["tools"], read()["tools"])

    # ── 3. 빈 질문 · 한글 조합 중 Enter ──
    n0 = len(staves())
    page.fill("#q", "   ")
    page.keyboard.press("Enter")
    time.sleep(0.4)
    check("빈 질문: 줄이 늘지 않고 안내", len(staves()) == n0 and "비어" in page.inner_text("#padNote"))
    page.fill("#q", "조합 중 확정 [n=40]")
    page.evaluate("""() => document.getElementById('q').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, keyCode: 229, bubbles: true}))""")
    time.sleep(0.5)
    check("한글 조합 중 Enter 는 넣지 않음", len(staves()) == n0 and page.input_value("#q") == "조합 중 확정 [n=40]")
    page.fill("#q", "")

    # ── 4. 같은 질문 2회 = 줄 2개 ──
    for _ in range(2):
        page.fill("#q", "같은 질문 두 번 [n=60]")
        page.keyboard.press("Enter")
    same = wait_until(lambda: sum(s["q"].startswith("같은 질문") for s in staves()) == 2, 5)
    check("같은 질문 2회 → 줄 2개", bool(same))
    wait_until(lambda: all(s["status"] == "done" for s in staves()), 10)

    # ── 5. 이어 묻기 (Enter) → 줄이 맨 위로 + 만드는 중, 같은 대화가 앞 질문 기억 ──
    first = staff("SSE")
    n_before = len(staves())
    open_staff(first["id"])
    page.fill("#moreInput", "그럼 탭을 두 개 열면? [n=120] [delay=0.03]")
    page.press("#moreInput", "Enter")
    moved = wait_until(lambda: (lambda ss: ss and ss[0]["id"] == first["id"] and ss[0]["status"] == "running")(staves()), 4)
    check("이어 묻기: 그 줄이 맨 위로 + 만드는 중", bool(moved))
    check("이어 묻기 뒤 포커스가 BODY 로 떨어지지 않음", page.evaluate("document.activeElement.tagName") != "BODY", page.evaluate("document.activeElement.tagName"))
    back = wait_until(lambda: staff("SSE").get("status") == "done" and "이어 물음" in read()["body"] and "앞 질문 1개 기억" in read()["body"], 10)   # 줄이 done 이 돼도 답 판 글은 대화를 다시 받은 뒤
    body = read()["body"]
    check("이어 묻기: 같은 답 판 안에 '이어 물음' + 앞 질문 기억", bool(back) and "이어 물음" in body and "앞 질문 1개 기억" in body)
    check("이어 묻기 뒤 줄 수 그대로 (새 줄 안 생김) + '이어 물음 1' 꼬리표", len(staves()) == n_before and "이어 물음 1" in staff("SSE").get("l2", ""), f"{n_before} → {len(staves())}")
    page.click('#akRange [data-r="today"]'); page.wait_for_timeout(200)
    lane_turns = page.locator(f'.ak-staff[data-id="{first["id"]}"] .ak-lane line[stroke-width="2.4"]').count()
    check("이어 물은 줄: 한 줄 위에 끝 표시(겹세로줄) 2개 (범위 '오늘')", lane_turns == 2, str(lane_turns))
    page.click('#akRange [data-r="auto"]')

    # ── 6. 멈추기 ──
    page.fill("#q", "길게 답할 질문 [n=3000] [delay=0.1]")
    page.keyboard.press("Enter")
    got_long = wait_until(lambda: staff("길게").get("l2", "").startswith("…"), 4)
    if not got_long:
        print("DIAG long:", [(s["q"][:12], s["status"], s["l2"][:20]) for s in staves()], page.inner_text("#padNote"), reqlog[-6:])
    open_staff(staff("길게")["id"])
    page.click("#akRead [data-act=cancel]")
    stopped = wait_until(lambda: staff("길게").get("status") == "cancelled" and "멈춤" in read()["st"], 5)
    check("멈추기 → 줄 '멈춤' + 답 판 '멈춤'", bool(stopped), staff("길게").get("status", ""))

    # ── 7. 오류 ──
    page.fill("#q", "오류 날 질문 [n=200] [error]")
    page.keyboard.press("Enter")
    err = wait_until(lambda: staff("오류").get("status") == "error" and "오류" in staff("오류").get("l2", ""), 8)
    check("오류 → 빨간 마름모 + 둘째 줄 '오류 — 까닭'", bool(err) and page.locator(f'.ak-staff[data-id="{staff("오류")["id"]}"] .mo-glyph.blocked').count() == 1)
    open_staff(staff("오류")["id"])
    check("오류 → 답 판에 오류 글", page.locator("#akRead .m-error").count() >= 1)
    shot(page, "3-states")

    # ── 8. 새로고침 = SSE 늦게 연결 → snapshot 으로 지금까지 글 ──
    page.fill("#q", "새로고침 사이에도 [n=1500] [delay=0.06]")
    page.keyboard.press("Enter")
    wait_until(lambda: len(staff("새로고침").get("l2", "")) > 40, 5)
    page.reload()
    page.wait_for_selector("#conn[data-state=ok]", timeout=8000)
    snap = wait_until(lambda: (lambda s: s.get("status") == "running" and s.get("l2", "").startswith("…"))(staff("새로고침")), 5)
    check("새로고침 뒤: 만드는 중 줄이 지금까지 글과 함께 다시 보임", bool(snap))
    rid = staff("새로고침")["id"]
    open_staff(rid)
    r1 = len(read()["body"])
    r2 = wait_until(lambda: (lambda n: n if n > r1 else None)(len(read()["body"])), 3) or len(read()["body"])
    check("새로고침 뒤: 답 판에 지금까지 글 + 계속 흘러 들어옴", r1 > 20 and r2 > r1, f"{r1} → {r2}")

    # ── 10. 재시작 → 끊긴 답은 오류, 이어 묻기 가능 ──
    srv.stop()
    srv = Server(TMP / "data", PORT)
    page.wait_for_selector("#conn[data-state=ok]", timeout=15000)
    restarted = wait_until(lambda: (lambda s: s.get("status") == "error" and "재시작" in s.get("l2", ""))(staff("새로고침")), 8)
    check("재시작 뒤: 끊긴 줄이 '서버 재시작으로 중단' 오류로", bool(restarted), staff("새로고침").get("l2", ""))
    check("재시작 뒤: 끊긴 답도 끝 표시가 그려짐", page.locator(f'.ak-staff[data-id="{rid}"] .ak-lane line[stroke="var(--block)"]').count() >= 1)
    page.click('.mo-ri[href="#/"]')
    re_mon = wait_until(lambda: page.locator("#hmOne .one").count() == 1 and {"bazaar", "youtube", "panel", T1} <= set(tree_tasks()), 8)   # task 3 + 터미널 묶음 1
    check("재시작 뒤: 첫 화면(한 장·나무)도 다시 읽힘 (나무에서 '전체'만 눌러도)", bool(re_mon), str(tree_tasks()))
    page.click('.mo-ri[href="#/ask"]'); page.wait_for_selector("#q", state="visible", timeout=3000)
    open_staff(rid)
    page.fill("#moreInput", "이어서 계속 [n=80]")
    page.press("#moreInput", "Enter")
    # 끊긴 턴은 답이 없어 서비스가 대화 기록 짝에서 뺀다 (service._start) — 진짜 Claude 는 --resume 으로 이어 간다
    resumed = wait_until(lambda: staff("새로고침").get("status") == "done" and "이어 물음" in read()["body"], 10)
    check("재시작 뒤 같은 대화에서 이어 묻기 → 나옴", bool(resumed))

    # ── 11. API 로 들어온 질문도 총보에 (A2A 자리) ──
    code, t_api = post(URL, "/api/threads", {"question": "다른 프로그램이 넣은 질문 [n=80]", "origin": "api"})
    api_seen = wait_until(lambda: page.locator(f'.ak-staff[data-id="{t_api.get("id")}"] .tg', has_text="API").count() == 1, 5)
    check("API 로 넣은 질문이 화면 총보에 'API' 꼬리표로", code == 201 and bool(api_seen))

    # ── 12. 메모: 고치기 → 저장 → 새로고침 뒤 유지 ──
    page.click("#memoEditBtn")
    page.fill("#memoInput", "지금 ask_panel 화면 점검 중. 답은 짧게.")
    page.click("#memoSave")
    page.reload(); page.wait_for_selector("#conn[data-state=ok]", timeout=8000)
    page.wait_for_function("document.getElementById('memoText').dataset.text === '지금 ask_panel 화면 점검 중. 답은 짧게.'", timeout=5000)
    check("메모 저장 → 새로고침 뒤 그대로", True)

    # ── 13. 맥락 '전체' = 세션 고르기, 로컬은 전체 잠김 ──
    page.click('#ctxSeg [data-v=full]')
    page.wait_for_selector('#forkPick option[value="00000000-0000-4000-8000-000000000001"]', state="attached", timeout=5000)
    page.fill("#q", "가지 쳐서 묻기 [n=80]")
    page.keyboard.press("Enter")
    check("전체인데 세션 안 고르면 넣지 않고 안내", "세션을 고르세요" in page.inner_text("#padNote"))
    page.select_option("#forkPick", "00000000-0000-4000-8000-000000000001")
    page.click("#send")
    full_tag = wait_until(lambda: page.locator(".ak-staff .tg", has_text="전체 · 가짜 세션").count() >= 1, 5)
    check("전체 맥락 줄에 가지 친 세션 꼬리표", bool(full_tag))
    page.click('#beSeg [data-v=local]')
    check("로컬 고르면 '전체' 잠김 + 메모로 바뀜", page.is_disabled('#ctxSeg [data-v=full]') and page.get_attribute('#ctxSeg [data-v=memo]', 'aria-pressed') == "true")
    page.fill("#q", "로컬에 묻기 [n=80]")
    page.keyboard.press("Enter")
    local_t = wait_until(lambda: (lambda s: s.get("backend") == "local" and s.get("status") == "done" and "로컬 Qwen" in s.get("l2", ""))(staff("로컬에")), 8)
    check("로컬 줄: '로컬 Qwen' 꼬리표 + 나옴", bool(local_t), staff("로컬에").get("l2", ""))
    page.click('#beSeg [data-v=claude]')

    # ── 14. 폭 390: 가로 넘침 없음, 줄을 누르면 답 판이 화면 전체로, 닫으면 그 줄로 포커스 ──
    page.set_viewport_size({"width": 390, "height": 844})
    time.sleep(0.3)
    over = page.evaluate("document.documentElement.scrollWidth")
    check("폭 390: 페이지 가로 넘침 없음", over <= 390, f"scrollWidth {over}")
    check("폭 390: 답 판은 고르기 전엔 숨김", not page.locator("#akRead").is_visible())
    sid = staves()[1]["id"]
    open_staff(sid)
    box = page.locator("#akRead").bounding_box() or {}
    check("폭 390: 줄을 누르면 답 판이 화면 전체로", page.locator("#akRead").is_visible() and box.get("width", 0) >= 389 and box.get("height", 0) >= 840, str(box))
    shot(page, "3-mobile-read")
    page.keyboard.press("Escape")
    check("폭 390: Esc 로 닫으면 답 판 숨김 + 그 줄에 포커스", not page.locator("#akRead").is_visible()
          and page.evaluate("document.activeElement.closest('.ak-staff') && document.activeElement.closest('.ak-staff').dataset.id") == sid)
    shot(page, "3-mobile")
    page.set_viewport_size({"width": 1280, "height": 800})

    # ── 15. 키보드만: Tab 으로 맥락·답할 쪽·넣기에 닿음, 총보 줄은 화살표로 ──
    page.focus("#q")
    seen = []
    for _ in range(8):
        page.keyboard.press("Tab")
        seen.append(page.evaluate("(document.activeElement.dataset.v || document.activeElement.id || document.activeElement.tagName)"))
    check("Tab 순서: 입력 → 맥락 → 답할 쪽 → 넣기", {"none", "memo", "claude", "send"} <= set(seen), str(seen))
    page.focus("#akStaves .ak-staff[data-id] .ak-lab")
    page.keyboard.press("ArrowDown")
    second = page.evaluate("document.activeElement.closest('.ak-staff') && document.activeElement.closest('.ak-staff').dataset.id")
    check("총보 줄: 아래 화살표로 다음 줄", second == staves()[1]["id"])

    check("콘솔 오류 0건", not errors, "; ".join(errors[:3]))
    browser.close()
srv.stop()

# ── 16. 백엔드 꺼짐: 서버는 뜨고 잠금 + 이유 ──
for claude_ok, local_ok, label in [(True, False, "로컬 꺼짐"), (False, True, "claude 없음"), (False, False, "둘 다 꺼짐")]:
    port = free_port()
    s2 = Server(TMP / f"data_{label}", port, claude_ok=claude_ok, local_ok=local_ok)
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception:
            b = p.chromium.launch(executable_path=str(FALLBACK[-1]))
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        pg.goto(s2.url + "#/ask")
        pg.wait_for_function("document.querySelector('#beSeg [data-v=claude]').disabled === %s && document.querySelector('#beSeg [data-v=local]').disabled === %s"
                             % (str(not claude_ok).lower(), str(not local_ok).lower()), timeout=5000)
        note = pg.inner_text("#padNote")
        reason_ok = (claude_ok or "claude 없음" in note) and (local_ok or "vLLM" in note)
        check(f"{label}: 서버 뜸 + 해당 버튼 잠김 + 켜는 법 안내", reason_ok, note[:120])
        if claude_ok != local_ok:
            want = "claude" if claude_ok else "local"
            check(f"{label}: 쓸 수 있는 쪽이 골라져 있음", pg.get_attribute(f'#beSeg [data-v={want}]', "aria-pressed") == "true")
        else:
            check(f"{label}: 넣기 버튼 잠김", pg.is_disabled("#send"))
        if label == "로컬 꺼짐":
            shot(pg, "3-local-off")
        b.close()
    s2.stop()

n_ok = sum(results)
print(f"\n{n_ok}/{len(results)} PASS")
sys.exit(0 if n_ok == len(results) else 1)
