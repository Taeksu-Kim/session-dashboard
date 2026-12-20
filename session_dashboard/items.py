"""세션 글에서 사람이 볼 항목을 잡는다 — 글 끝 블록과 글 속 질문. LLM 0 (설계 docs/design/structure.md §3.3).

글 끝 블록 (세션이 답을 다 쓴 뒤 붙이는 색인, 한 줄에 하나):
  [정할 것] 결과 파일 이름 규칙 | (a) 날짜_주제 (b) 주제_날짜 | 추천 (a) | 왜: 정렬이 시간순
  [알림] 4차 교정 끝 — 어긋남 81→67건
  [진행함] 같은 덱끼리 비교로 바꿈 (추천대로) | 되돌리면: 전체 판 비교
글 속 질문 = 블록이 없는데 글의 마지막 문단이 사람에게 묻는 문장으로 끝남 (답 없는 메일 되돌리기와 같은 구조 신호 — 쓰는 쪽 표시 없음).
  실제 대화 30건 표본(12-19)에서 물음표만으로 세면 10건이 헛경보였다 → 마지막 문단만, 묻는 꼴 끝맺음만 본다. 재현율은 §10 작은 판으로 잰다.
"""
from __future__ import annotations

import hashlib
import re

# 세션이 마크다운으로 꾸며 쓰는 꼴도 받는다 — 굵게(**[정할 것]**), 번호(1. ), 인용(> ), 전각 괄호, 붙여 쓴 "정할것", 꼬리표 뒤 콜론.
# 예전 식(줄머리 [ 만)은 이 꼴들을 조용히 버렸다 (12-19 끝 검토에서 5꼴 모두 0줄 — 블록이 사라지면 안건도 사라진다).
BLOCK = re.compile(r"^\s*(?:>\s*)?(?:[-*+]\s*|\d+[.)]\s+)?(?:\*\*|__)?[\[［]\s*(정할\s*것|알림|진행함)\s*[\]］](?:\*\*|__)?\s*[:：]?\s*(.+?)\s*$")
# 선택지 표지 '(a)' — 줄 처음이나 빈칸 뒤에서만. 고를 말 안의 괄호('고르기(topic-pick, …)')는 표지가 아니다
#   (예전 [^()] 정규식은 괄호 든 선택지를 통째로 빼서, 추천 (a) 가 화면 단추에서 사라졌다 — 12-19 실사용)
OPT = re.compile(r"(?:^|(?<=\s))\(([a-h])\)\s*")
REC = re.compile(r"추천\s*\(?([a-h])\)?")
# 사람에게 묻는 문장 끝 — "~할까요?" "~될까요?" "~좋을까요?" "~맞나요?" "~어떨까요?" "~주실래요?" "~하시겠어요?" 등. 물음표 없는 "~할까요." 도.
ASK_END = re.compile(r"(까요|나요|ㄹ래요|을래요|실래요|겠어요|시겠습니까|습니까|인가요|건가요|는지요|을지요|ㄹ지요|맞죠|될지|할지|좋을지)\s*[?？]?\s*$|[?？]\s*$")
NOT_ASK = re.compile(r"^(왜|어떻게|무엇이|뭐가)\b.*[?？]$")     # 수사·자문 ("왜 그럴까?") — 사람에게 묻는 꼴이 아님
TEXT_MAX = 400


def _clean(s: str, n: int = TEXT_MAX) -> str:
    s = re.sub(r"\*\*|`", "", s).strip()          # 굵게·코드 표시만 뺀다 (밑줄은 이름의 일부 — '날짜_주제')
    return s if len(s) <= n else s[: n - 1] + "…"


def key_of(*parts: str) -> str:
    """항목 키 — 같은 세션·같은 글이면 같은 키 (번호·완료 표시가 이어지게)."""
    return hashlib.sha1("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()[:16]


def _options(c: str) -> list[tuple[str, str]]:
    """'(a) X (b) Y' → [('a','X'), ('b','Y')]. 표지 사이 글을 그대로 (괄호 포함)."""
    ms = list(OPT.finditer(c))
    out = []
    for i, m in enumerate(ms):
        v = c[m.end(): ms[i + 1].start() if i + 1 < len(ms) else len(c)].strip()
        if v:
            out.append((m.group(1), v))
    return out


def parse_decide(body: str) -> dict:
    """'제목 | (a) … (b) … | 추천 (a) | 왜: …' → {title, options[{k,label}], rec, why}. 칸이 모자라도 제목은 남긴다."""
    cells = [c.strip() for c in body.split("|")]
    title, opts, rec, why, more = cells[0], [], None, "", []
    for c in cells[1:]:
        if c.startswith("왜:") or c.startswith("왜 :"):
            why = c.split(":", 1)[1].strip()
            continue
        m = REC.search(c)
        if m and not OPT.search(c.replace(m.group(0), "")):
            rec = m.group(1)
            continue
        found = _options(REC.sub("", c) if REC.search(c) else c)
        if found:
            opts += [{"k": k, "label": _clean(v, 120)} for k, v in found]
            m = REC.search(c)
            if m:
                rec = m.group(1)
        else:
            more.append(c)
    if rec and rec not in {o["k"] for o in opts}:
        rec = None
    return {"title": _clean(title, 200), "options": opts[:8], "rec": rec, "why": _clean(why or " · ".join(more), 700)}   # 왜 칸엔 '고르면: (a) … / (b) …' 이 같이 온다


def blocks(text: str) -> list[dict]:
    """글 끝 블록 줄들. 한 줄에 하나 — {kind: decide|note|did, …}."""
    out = []
    lines = (text or "").splitlines()
    for i, ln in enumerate(lines):
        m = BLOCK.match(ln)
        if not m:
            continue
        tag, body = re.sub(r"\s+", " ", m.group(1)).replace("정할것", "정할 것"), re.sub(r"(\*\*|__)\s*$", "", m.group(2)).strip()
        if not body.strip(" *_:"):
            # 머리글로만 쓴 '**[정할 것]**' + 아래 줄들 (규칙 밖 꼴 — 사람이 연 세션, 12-20 실제). 빈 카드를 만들지 않는다.
            # [정할 것]: 아래 줄(빈 줄 전까지)이 | 꼴이거나 ? 로 끝나면 정할 것 — (a)로 시작하는 줄은 앞 질문의 선택지, 그런 줄이 없으면 알림 하나
            # [알림]·[진행함]: 아래 줄을 이어 한 항목
            sub = []
            for nx in lines[i + 1:]:
                if not nx.strip() or BLOCK.match(nx) or nx.startswith("#"):
                    break
                sub.append(nx.strip().lstrip("-*•> ").strip())
            if not sub:
                continue
            if tag == "정할 것":
                qs: list[str] = []
                for x in sub:
                    if re.match(r"^\(?a\)", x) and qs:
                        qs[-1] += " | " + x
                    elif " | " in x or re.search(r"[?？]\s*$", x):
                        qs.append(x)
                if qs:
                    out += [{"kind": "decide", **parse_decide(q)} for q in qs]
                    continue
                tag = "알림"
            text = " ".join(sub)
            out.append({"kind": "note", "title": _clean(text, 300)} if tag == "알림" else {"kind": "did", "title": _clean(text, 300), "undo": ""})
            continue
        if tag == "정할 것":
            out.append({"kind": "decide", **parse_decide(body)})
        elif tag == "알림":
            out.append({"kind": "note", "title": _clean(body, 300)})
        else:
            cells = [c.strip() for c in body.split("|")]
            undo = next((c.split(":", 1)[1].strip() for c in cells[1:] if c.startswith("되돌리면")), "")
            out.append({"kind": "did", "title": _clean(cells[0], 300), "undo": _clean(undo, 200)})
    # 같은 블록을 다시 붙인 글이 꼬리에 둘 이상 (사람 말 뒤 세션이 글을 두 번 씀 — 다시 붙이기는 규칙) → 같은 종류·제목은 마지막 것 하나 (12-20 카드 두 장)
    last = {(b["kind"], b.get("title")): j for j, b in enumerate(out)}
    return [b for j, b in enumerate(out) if last[(b["kind"], b.get("title"))] == j and b.get("title")]


def _sentences(par: str) -> list[str]:
    par = re.sub(r"\s+", " ", par).strip()
    return [s.strip() for s in re.split(r"(?<=[.?？!。])\s+|(?<=요\.)\s+", par) if s.strip()]


def text_questions(text: str) -> list[str]:
    """글의 마지막 문단(블록 줄은 빼고)이 사람에게 묻는 문장으로 끝날 때 그 문장들 (최대 3). 아니면 [].
    [정할 것] 줄이 있으면 세션이 물을 것을 블록으로 냈으니 []. [진행함]·[알림]만 있는 글은 본다 — 예전엔 블록이 한 줄만 있어도 꺼서,
    본문에 "판정해 주실래요?"를 쓰고 [진행함]만 붙인 글이 카드 0이 됐다 (12-19 끝 검토)."""
    if not text:
        return []
    lines = text.splitlines()
    if any((m := BLOCK.match(ln)) and re.sub(r"\s+", "", m.group(1)) == "정할것" for ln in lines):
        return []
    body = re.sub(r"```.*?```", "", "\n".join(ln for ln in lines if not BLOCK.match(ln)), flags=re.S)
    pars = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not pars:
        return []
    last = pars[-1]
    lines = [ln.strip().lstrip("-*> ").strip() for ln in last.splitlines() if ln.strip()]
    if not lines:
        return []
    sents = _sentences(" ".join(lines))
    if not sents or not ASK_END.search(sents[-1]) or NOT_ASK.match(sents[-1]):
        return []
    qs = [s for s in sents if ASK_END.search(s) and not NOT_ASK.match(s)]
    return [_clean(q, 300) for q in qs[-3:]]


def context_of(text: str, n: int = 360) -> str:
    """항목 카드에 붙일 앞뒤 사정 — 블록·코드 뺀 글의 마지막 문단 (질문 문장이 들어 있으면 그 문단, 길면 앞을 자름).
    질문 하나만 떼어 보이면 "이 둘은 빼 둘까요?"처럼 무엇인지 안 읽힌다."""
    body = re.sub(r"```.*?```", "", text or "", flags=re.S)
    keep = [ln for ln in body.splitlines() if not BLOCK.match(ln)]
    pars = [p.strip() for p in re.split(r"\n\s*\n", "\n".join(keep)) if p.strip()]
    if not pars:
        return ""
    rows = [ln.strip() for ln in pars[-1].splitlines() if ln.strip()]
    body_rows = [ln for ln in rows if not re.match(r"#{1,6}\s", ln)]      # '## 이번에 한 일' 같은 제목 줄은 카드에 날것으로 보였다 (12-19)
    s = " ".join(ln.lstrip("-*> ").strip() for ln in (body_rows or [re.sub(r"^#{1,6}\s+", "", r) for r in rows]))
    s = _clean(s, 10_000)
    return s if len(s) <= n else "…" + s[-(n - 1):]



# ── 배경: 카드 하나만 보고 고를 수 있게, 세션 글에서 그 질문과 닿는 줄을 소제목과 함께 (12-19 사용자 "정보가 너무 압축돼서 알 수가없잖아") ──
_HEAD = re.compile(r"^(?:#{1,6}\s+(.+)|\*\*([^*]{1,40})\*\*\s*:?|\d{1,2}[.)]\s+([^.。:]{1,30}))\s*$")    # '## 제목' · '**제목**' · '4. 제작 대기'
_JOSA = re.compile(r"(으로|에서|에게|까지|부터|이고|이며|이라|이다|입니다|은|는|이|가|을|를|의|에|로|와|과|도|만)$")
_STOP = {"다음", "작업", "정리", "확인", "하기", "그대로", "다른", "것", "추천", "있음", "없음", "합니다", "입니다", "있습니다", "없습니다", "주기", "부터"}


def _terms(s: str) -> set[str]:
    out = set()
    for w in re.findall(r"[0-9A-Za-z가-힣][\w가-힣~%.-]*", s or ""):      # '·'·괄호는 낱말 경계 ('한자·찜질방' ↔ '찜질방·한자')
        w = _JOSA.sub("", w.strip(".·-~")) or w
        if len(w) >= 2 and w not in _STOP:
            out.add(w.lower())
    return out


def background_of(text: str, ask: dict, max_lines: int = 8, max_chars: int = 1100, more: str = "") -> list[dict]:
    """세션 글(블록·코드 뺀 것)의 줄 가운데 질문 제목·선택지·왜와 낱말이 겹치는 줄을, 글 순서대로 소제목 묶음으로.
    [{head, lines}] — 세션이 쓴 말 그대로(요약 아님). 겹치는 줄이 없으면 []."""
    want = _terms(" ".join([ask.get("title", "")] + [o.get("label", "") for o in ask.get("options", [])] + list(ask.get("questions", []))))
    why = _terms(ask.get("why", ""))          # 추천 까닭의 낱말은 두 배 — 그 근거 줄이 사람이 가장 먼저 찾는 것
    want |= why
    if not want:
        return []
    body = re.sub(r"```.*?```", "", text or "", flags=re.S)
    head, hb, rows, thead = None, 0, [], None   # (순서, 소제목, 줄, 점수)
    src = body.splitlines()
    leads: list[tuple[int, str]] = []          # (들여쓰기, ':' 로 끝나는 머리 줄) — 아래 하위 줄의 뜻을 정한다
    for i, raw in enumerate(src):
        ln = raw.strip()
        ind = len(raw) - len(raw.lstrip())
        while leads and leads[-1][0] >= ind:
            leads.pop()
        if ln.startswith("|") and i + 1 < len(src) and re.fullmatch(r"\|?[\s:|-]+\|?", src[i + 1].strip()):
            thead = [c.strip() for c in ln.strip("|").split("|")]       # 표 머리 줄 — 아래 줄에 칸 이름으로 붙인다
            continue
        if not ln or BLOCK.match(ln) or re.fullmatch(r"\|?[\s:|-]+\|?", ln):
            continue
        if ln.startswith("|"):                    # 표 줄 → '첫 칸 — 칸이름 값 · 칸이름 값' (근거 숫자가 표에 자주 있다, 값만 두면 무슨 칸인지 안 읽힘)
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if thead and len(thead) == len(cells) and len(cells) > 1:
                ln = cells[0] + " — " + " · ".join(f"{h} {v}" for h, v in zip(thead[1:], cells[1:]) if v)
            else:
                ln = " · ".join(c for c in cells if c)
        else:
            thead = None
        h = _HEAD.match(ln)
        if h:
            head = _clean(next(g for g in h.groups() if g), 60)
            hl = head.lower()                                            # 소제목이 질문과 닿으면 그 아래 줄도 같이 — 추천 까닭(왜)과 닿으면 더
            hb = 8 if any(t in hl for t in why) else 3 if any(t in hl for t in want) else 0
            continue
        line = _clean(ln.lstrip("-*>• ").strip(), 260)
        if line.endswith((":", "：")):
            leads.append((ind, line.rstrip(":：").strip()))      # 머리 줄은 따로 안 싣고 하위 줄에 붙인다
            continue
        if leads and ind > leads[-1][0]:
            # 하위 줄은 머리 줄과 붙여야 무엇을 센 숫자인지 읽힌다 ('찜질방 4회' 만 떼면 '0회' 와 어긋나 보였다 — 12-19 새 맥락 판정)
            line = "\x00" + leads[-1][1] + "\x00" + line
        got = {t for t in want if t in line.lower()}
        if got or hb:
            rows.append((i, head, line, got, hb))
    if not rows:
        return background_of(more, ask, max_lines, max_chars) if more else []
    # 낱말 무게 = 길이 × (왜의 낱말이면 2) ÷ √(그 낱말이 든 줄 수) — '롱폼'처럼 줄마다 나오는 말이 근거 줄을 밀어내지 않게
    df = {t: sum(1 for r in rows if t in r[3]) for t in want}
    rows = [(i, h, line, sum(min(len(t), 6) * (2 if t in why else 1) / df[t] ** 0.5 for t in got) + hb) for i, h, line, got, hb in rows]
    pick, used = [], 0
    for r in sorted(rows, key=lambda r: -r[3]):          # 점수 높은 줄부터 글자 예산 안에서 — 그다음 글 순서로 (순서대로 자르면 뒤쪽 근거가 빠졌다)
        if len(pick) >= max_lines:
            break
        if used + len(r[2]) <= max_chars or not pick:
            pick.append(r); used += len(r[2])
    out, prev = [], None
    for _, h, line, _ in sorted(pick):
        if line.startswith("\x00"):                    # 머리 줄은 바로 앞 줄과 같으면 한 번만
            _, lead, child = line.split("\x00", 2)
            line = _clean(child if lead == prev else f"{lead}: {child}", 300)
            prev = lead
        else:
            prev = None
        if out and out[-1]["head"] == h:
            out[-1]["lines"].append(line)
        else:
            out.append({"head": h, "lines": [line]})
    return out
