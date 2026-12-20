"""시안 색 만들기 — index.html 의 회색 hex 를 OKLCH 로 읽어 명도는 두고 주 색 색조를 입힌다. 토큰·덧붙일 CSS 는 시안마다 따로.

    python make_theme.py B > B.json
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

SRC = Path("<저장소>/session_dashboard/static/index.html").read_text(encoding="utf-8")


def _lin(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c):
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def hex2oklch(h):
    r, g, b = (_lin(int(h[i:i + 2], 16) / 255) for i in (1, 3, 5))
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l, m, s = (x ** (1 / 3) for x in (l, m, s))
    L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s
    a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    bb = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return L, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def oklch(L, C, H):
    a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return "#" + "".join(f"{round(_gam(x) * 255):02X}" for x in (r, g, bl))


def tint_all(hue, cmax, keep=()):
    """회색(채도 0.03 미만) hex 는 명도를 두고 hue 로 — 밝을수록 옅게. keep 은 건드리지 않음."""
    out = {}
    for h in sorted(set(x.upper() for x in re.findall(r"#[0-9A-Fa-f]{6}\b", SRC))):
        if h in keep:
            continue
        L, C, H = hex2oklch(h)
        if C < 0.03:
            c = cmax * (1 - L) ** 0.6 if L < 0.995 else 0.004
            out[h] = oklch(L, max(c, 0.004), hue)
    return out


def theme_B():
    hue = 178
    m = tint_all(hue, 0.035, keep={"#12161C", "#1B2129", "#161B22", "#262E38", "#C8D0DA", "#8A94A1"})
    tok = {
        # 층 ① 바닥 = 법랑 제어반 (어두운 청록)
        "#D6DBE2": oklch(0.37, 0.048, hue), "#2C3440": oklch(0.96, 0.012, hue), "#4E5866": oklch(0.80, 0.025, hue),
        # 고름·포커스·링크 = 짙은 청록 (경로 설정), 약한 면
        "#2A4B8D": oklch(0.43, 0.075, 190), "#213D75": oklch(0.36, 0.07, 190), "#E8EEF8": oklch(0.95, 0.025, 190),
        "#FFFFFF": oklch(0.988, 0.005, hue),
        # 일함 = 초록 램프 (어두운 바닥에서도 보이게 한 단 밝게)
        "#1F7A4A": oklch(0.60, 0.15, 150),
    }
    m.update(tok)
    amber, amber_d, amber_w = oklch(0.80, 0.15, 75), oklch(0.52, 0.11, 65), oklch(0.96, 0.04, 85)
    lamp = oklch(0.86, 0.17, 85)
    css = f"""
:root {{ --lamp: {amber}; --lamp-d: {amber_d}; --lamp-w: {amber_w}; }}
/* 사람 차례 = 호박 램프 하나: 정할 것 수 · 지금 카드 가장자리 · 고른 선택지 · 보내기 */
.q-card {{ border-left: 5px solid var(--lamp); padding-left: 16px; }}
.q-card.blk, .q-card[data-blk] {{ border-left-color: var(--block); }}
.q-opt[aria-checked="true"] {{ border-color: var(--lamp-d); box-shadow: inset 0 0 0 1px var(--lamp-d); background: var(--lamp-w); }}
.q-opt em {{ color: var(--lamp-d); }}
.q-send .btn.primary, .q-acts .btn.primary {{ background: var(--lamp); border-color: var(--lamp-d); color: #2A1E05; }}
.q-send .btn.primary:hover {{ background: {lamp}; }}
.q-send .btn.primary kbd {{ background: rgba(255,255,255,.55); color: #2A1E05; border-color: rgba(42,30,5,.25); }}
/* 맨 위 띠 = 바닥 위의 램프 단추 */
.bd-c {{ background: rgba(255,255,255,.10); border-color: rgba(255,255,255,.16); color: var(--floor-ink); }}
.bd-c b {{ color: #fff; }}
.bd-c:hover:not(:disabled) {{ background: rgba(255,255,255,.18); }}
.bd-c.blk {{ background: {oklch(0.50, 0.17, 27)}; border-color: {oklch(0.58, 0.17, 27)}; color: #fff; }}
.bd-c.blk b {{ color: #fff; }}
/* 바닥 위 찾기 칸·새 작업 = 제어반에 박힌 칸 */
.mo-rfind input {{ background: rgba(0,0,0,.18); border-color: rgba(255,255,255,.22); color: var(--floor-ink); }}
.mo-rfind input:hover {{ background: rgba(0,0,0,.24); }}
.mo-new .ico {{ color: var(--floor-ink); }}
.mo-logo {{ letter-spacing: .02em; }}
"""
    return {"map": m, "css": css, "name": "신호소"}


def theme_E():
    """안전안 — 주 색 코발트 하나가 바닥·사람 차례를 함께 맡는다 (별색 하나 = 사람이 손댈 것)."""
    hue = 264
    m = tint_all(hue, 0.03, keep={"#12161C", "#1B2129", "#161B22", "#262E38", "#C8D0DA", "#8A94A1"})
    main, main_h, main_w = oklch(0.48, 0.18, hue), oklch(0.41, 0.17, hue), oklch(0.95, 0.035, hue)
    m.update({
        "#D6DBE2": oklch(0.90, 0.05, hue), "#2C3440": oklch(0.25, 0.05, hue), "#4E5866": oklch(0.44, 0.06, hue),
        "#2A4B8D": main, "#213D75": main_h, "#E8EEF8": main_w, "#FFFFFF": oklch(0.995, 0.003, hue),
    })
    css = f"""
.q-card {{ border-left: 5px solid {main}; padding-left: 16px; }}
.q-card.blk {{ border-left-color: var(--block); }}
.q-opt em {{ color: {main}; }}
.bd-c {{ background: rgba(255,255,255,.55); border-color: rgba(40,50,120,.14); }}
.mo-rfind input {{ background: rgba(255,255,255,.6); border-color: {oklch(0.70, 0.06, hue)}; }}
"""
    return {"map": m, "css": css, "name": "교환대"}


def theme_B3():
    """2회차 — 평가자: 판 안이 사실상 흰색(화면 75%)이라 청록이 액자로만 읽힘 / 바닥 위 빨강 1.6:1·초록 2.8:1 / 호박이 넓은 면이라 경고창 / 정할 것 알약에 호박 없음.
    → 판 안에도 바닥 색조(옅은 법랑 판), 카드·입력은 더 밝은 종이로 떠 있게, 호박은 작은 램프로, 바닥 위 상태 등은 밝게."""
    hue = 178
    keep = {"#12161C", "#1B2129", "#161B22", "#262E38", "#C8D0DA", "#8A94A1"}
    m = {}
    for h in sorted(set(x.upper() for x in re.findall(r"#[0-9A-Fa-f]{6}\b", SRC))):
        if h in keep:
            continue
        L, C, H = hex2oklch(h)
        if C < 0.03:
            Ln = L - 0.03 if L > 0.9 else L          # 밝은 회색은 한 단 내려 판 색조가 보이게
            c = 0.016 if Ln > 0.85 else 0.022
            m[h] = oklch(Ln, c, hue)
    paper = oklch(0.992, 0.006, hue)
    m.update({
        "#D6DBE2": oklch(0.37, 0.048, hue), "#2C3440": oklch(0.96, 0.012, hue), "#4E5866": oklch(0.80, 0.025, hue),
        "#2A4B8D": oklch(0.43, 0.075, 190), "#213D75": oklch(0.36, 0.07, 190), "#E8EEF8": oklch(0.93, 0.03, 190),
        "#FFFFFF": oklch(0.955, 0.014, hue),                 # 판 = 옅은 법랑
        "#1F7A4A": oklch(0.58, 0.15, 150),
    })
    lamp, lamp_d, glow = oklch(0.80, 0.15, 75), oklch(0.55, 0.12, 65), oklch(0.86, 0.17, 85)
    lred, lgreen = oklch(0.70, 0.19, 27), oklch(0.82, 0.17, 150)
    enamel = oklch(0.37, 0.048, hue)
    css = f"""
:root {{ --lamp: {lamp}; --lamp-d: {lamp_d}; --paper: {paper}; }}
/* 판 위의 종이 = 카드·입력·고른 줄 — 판보다 밝아 떠 있다 */
.q-card, .q-next, .q-opt, .q-in, .hb-card, .mo-ri[aria-current="page"] {{ background: var(--paper); }}
/* 사람 차례 = 호박 램프 (작게): 띠 '정할 것' 등 · 카드 가장자리 · 고른 선택지 번호 · 보내기 단추의 등 */
.bd-c[data-band="q"]:not(:disabled)::before {{ content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--lamp); box-shadow: 0 0 0 2px rgba(245,174,57,.25), 0 0 8px var(--lamp); align-self: center; }}
.q-card {{ border-left: 5px solid var(--lamp); padding-left: 16px; }}
.q-card.blk {{ border-left-color: var(--block); }}
.q-opt[aria-checked="true"] {{ background: var(--paper); border-color: var(--lamp-d); box-shadow: inset 0 0 0 1px var(--lamp-d); }}
.q-opt[aria-checked="true"] kbd {{ background: var(--lamp); border-color: var(--lamp-d); color: #2A1E05; }}
.q-opt em {{ color: var(--lamp-d); }}
.q-send .btn.primary, .q-acts .btn.primary {{ background: {enamel}; border-color: {enamel}; color: #fff; }}
.q-send .btn.primary:hover {{ background: {oklch(0.31, 0.045, hue)}; }}
.q-send .btn.primary kbd {{ background: var(--lamp); color: #2A1E05; border-color: var(--lamp); box-shadow: 0 0 8px rgba(245,174,57,.6); }}
/* 바닥 위 = 제어반: 상태 등은 밝게 (판 위와 같은 뜻, 밝기만) */
.mo-rail {{ --block: {lred}; --work: {lgreen}; }}
.mo-rail .mo-ri[aria-current="page"] {{ --block: {oklch(0.50, 0.17, 27)}; --work: {oklch(0.55, 0.14, 150)}; }}
.bd-c {{ background: rgba(255,255,255,.10); border-color: rgba(255,255,255,.18); color: var(--floor-ink); }}
.bd-c b {{ color: #fff; }}
.bd-c:hover:not(:disabled) {{ background: rgba(255,255,255,.18); }}
.bd-c.blk {{ background: {oklch(0.50, 0.17, 27)}; border-color: {oklch(0.60, 0.18, 27)}; color: #fff; }}
.bd-c.blk b {{ color: #fff; }}
.mo-rfind input {{ background: rgba(0,0,0,.18); border-color: rgba(255,255,255,.22); color: var(--floor-ink); }}
.mo-new .ico {{ color: var(--floor-ink); }}
"""
    return {"map": m, "css": css, "name": "신호소"}


if __name__ == "__main__":
    print(json.dumps({"B": theme_B, "E": theme_E, "B3": theme_B3}[sys.argv[1]](), ensure_ascii=False, indent=1))
