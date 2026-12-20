"""작업 기록용 캡처 — 이미 떠 있는 가짜 서버(ASKP_FAKE=1)를 실제 Chromium 으로 찍는다.

    ASKP_FAKE=1 python -m session_dashboard serve --data-dir <임시> --port 8791 &
    python tools/shots.py --base http://127.0.0.1:8791 --out docs/history/<날짜_주제> --prefix 0-before [--wait 12]

찍는 것: 개요 1440·1280·390, task 하나(panel·bazaar) 1440. 진짜 기록 서버에 대고 찍은 것은 저장소에 넣지 않는다.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--base", required=True)
ap.add_argument("--out", type=Path, required=True)
ap.add_argument("--prefix", default="shot")
ap.add_argument("--wait", type=float, default=12.0, help="재생기·요약기가 돌 시간 (초)")
ap.add_argument("--tasks", default="panel,bazaar")
ap.add_argument("--extra", default="", help="추가로 찍을 주소 조각 (쉼표, 예: #/t/panel3)")
A = ap.parse_args()
A.out.mkdir(parents=True, exist_ok=True)
FALLBACK = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"))

with sync_playwright() as p:
    try:
        br = p.chromium.launch()
    except Exception:  # noqa: BLE001 — 설치된 판이 다르면 캐시의 chromium
        br = p.chromium.launch(executable_path=str(FALLBACK[-1]))
    errs: list[str] = []
    pg = br.new_page(viewport={"width": 1440, "height": 900})
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.goto(A.base + "/", wait_until="domcontentloaded")
    time.sleep(A.wait)
    pg.screenshot(path=str(A.out / f"{A.prefix}-overview-1440.png"))
    pg.screenshot(path=str(A.out / f"{A.prefix}-overview-1440-full.png"), full_page=True)
    for t in [x for x in A.tasks.split(",") if x]:
        pg.goto(A.base + f"/#/t/{t}", wait_until="domcontentloaded")
        time.sleep(2.5)
        pg.screenshot(path=str(A.out / f"{A.prefix}-task-{t}-1440.png"))
    for frag in [x for x in A.extra.split(",") if x]:
        pg.goto(A.base + "/" + frag, wait_until="domcontentloaded")
        time.sleep(2.5)
        pg.screenshot(path=str(A.out / f"{A.prefix}-{frag.strip('#/').replace('/', '-')}-1440.png"))
    for w, h in ((1280, 800), (390, 844)):
        pg.set_viewport_size({"width": w, "height": h})
        pg.goto(A.base + "/", wait_until="domcontentloaded")
        time.sleep(2.5)
        pg.screenshot(path=str(A.out / f"{A.prefix}-overview-{w}.png"))
    br.close()
    print("콘솔 오류", len(errs), errs[:3])
