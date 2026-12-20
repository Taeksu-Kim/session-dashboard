"""시안 캡처 — 가짜 서버(ASKP_FAKE=1)의 실제 화면에 색 바꾸기(옛 hex → 새 hex)와 덧붙일 CSS 를 입혀 찍는다. 저장소 코드는 안 고친다.

    python draft_shots.py --base http://127.0.0.1:8793 --theme a.json --out shots/ --prefix A
theme json: {"map": {"#D6DBE2": "#...", ...}, "css": "...", "font_css": "..."}  (map 은 대소문자 무시)
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--base", required=True)
ap.add_argument("--theme", type=Path)
ap.add_argument("--out", type=Path, required=True)
ap.add_argument("--prefix", default="shot")
ap.add_argument("--wait", type=float, default=8.0)
A = ap.parse_args()
A.out.mkdir(parents=True, exist_ok=True)
T = json.loads(A.theme.read_text(encoding="utf-8")) if A.theme else {"map": {}, "css": ""}
MAP = {k.upper(): v for k, v in T.get("map", {}).items()}


def restyle(html: str) -> str:
    html = re.sub(r"#[0-9A-Fa-f]{6}\b", lambda m: MAP.get(m.group(0).upper(), m.group(0)), html)
    if T.get("name"):
        html = html.replace("<title>ask_panel</title>", f"<title>{T['name']}</title>").replace('<span class="mo-logo">ask_panel</span>', f'<span class="mo-logo">{T["name"]}</span>')
    extra = T.get("css", "")
    return html.replace("</head>", f"<style id='draft'>{extra}</style></head>", 1) if extra else html


FALLBACK = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"))
with sync_playwright() as p:
    try:
        br = p.chromium.launch()
    except Exception:  # noqa: BLE001
        br = p.chromium.launch(executable_path=str(FALLBACK[-1]))
    errs: list[str] = []
    pg = br.new_page(viewport={"width": 1265, "height": 611})
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)

    def handle(route):
        r = route.fetch()
        if "text/html" in (r.headers.get("content-type") or ""):
            route.fulfill(response=r, body=restyle(r.text()))
        else:
            route.fulfill(response=r)
    pg.route(re.compile(r".*/(\?.*)?$"), handle)
    pg.goto(A.base + "/#/", wait_until="domcontentloaded")
    time.sleep(A.wait)
    shots = [("#/", "hub"), ("#/b/t%3Abazaar", "bazaar"), ("#/b/t%3Apanel", "panel")]
    for frag, name in shots:
        pg.goto(A.base + "/" + frag, wait_until="domcontentloaded")
        time.sleep(2.5)
        pg.screenshot(path=str(A.out / f"{A.prefix}-{name}-1265.png"))
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.goto(A.base + "/#/b/t%3Abazaar", wait_until="domcontentloaded")
    time.sleep(2.5)
    pg.screenshot(path=str(A.out / f"{A.prefix}-bazaar-390.png"))
    br.close()
    print("콘솔 오류", len(errs), errs[:3])
