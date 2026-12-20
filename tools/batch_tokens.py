"""묶음 입력이 로컬 LLM(Qwen, 컨텍스트 8,192 토큰) 안에 드나 — 상한까지 꽉 채운 최악 묶음을 Qwen 토크나이저로 센다.

    python tools/batch_tokens.py [토크나이저 json 경로]

노드 글은 한국어 위주 가짜 글 (진짜 기록 아님). 이름표 15개 + 노드를 LocalSummarizer.batch_chars 까지 담는다 (SummaryWorker._pack 과 같은 규칙).
입력 토큰 + 답 상한(max_tokens) + 채팅 틀 여유 ≤ 8,192 인지 본다.
"""
from __future__ import annotations

import sys
import types
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tokenizers import Tokenizer  # noqa: E402

from session_dashboard.summarizer import BATCH_LABELS, BATCH_NODES, LocalSummarizer, SummaryWorker, build_batch  # noqa: E402

CTX = 8192
TEMPLATE_PAD = 64            # 채팅 틀 토큰 (system·user 머리)
tok_path = sys.argv[1] if len(sys.argv) > 1 else str(Path.home() / "models/Qwen3.8-27B-INT4/tokenizer.json")
tok = Tokenizer.from_file(tok_path)

line = ("도구 Bash: 교정 시험을 다시 돌려 판 어긋남이 몇 건 남았는지 세기 — sim/engine.py·rules.py 를 고친 뒤 "
        "tests/test_calibration.py 전체를 돌리고 결과 표를 task 파일에 적는다")
last = "4차 교정: 판 어긋남 81건 → 67건으로 줄었습니다. 남은 것은 대부분 장전 순서 문제라 다음 차례에 rules.py 의 발동 순서를 고칩니다. " * 2


def node(i: int):
    return types.SimpleNamespace(key=f"s:{i:036d}", kind="session", name=f"bazaar-sim-{i}", role="계산기 교정(sim/engine.py·rules.py)",
                                 activity=deque(f"10:{j:02d} {line}" for j in range(40)), last_text=last, job_detail=None,
                                 seq=1, last_at=float(i))


nodes = [node(i) for i in range(BATCH_NODES)]
labels = [(f"task-{i}", "바자르 계산기 교정과 덱 페이지 다시 만들기: 교정 판 어긋남 50건 이하 / 덱 페이지 재탐색 결과 표 / 시험 통과 " * 2)
          for i in range(BATCH_LABELS)]
mon = types.SimpleNamespace(task_nodes=lambda: [(n, "바자르 계산기 교정과 덱 페이지 다시 만들기") for n in nodes])
w = SummaryWorker.__new__(SummaryWorker)
w.monitor, w.batch_nodes, w.batch_labels = mon, BATCH_NODES, BATCH_LABELS
for name, budget in (("local", LocalSummarizer.batch_chars), ("haiku(참고)", 24_000)):
    inputs, labs = w._pack(nodes, labels, budget)
    prompt, _ = build_batch(inputs, labs)
    n_tok = len(tok.encode(prompt).ids)
    total = n_tok + LocalSummarizer.max_tokens + TEMPLATE_PAD
    tail = (f"+ 답 상한 {LocalSummarizer.max_tokens} + 틀 {TEMPLATE_PAD} = {total:,} / {CTX} {'OK' if total <= CTX else '넘침'}"
            if name == "local" else "(Haiku 는 8k 한도 해당 없음 — Qwen 토큰 수는 크기 짐작용)")
    print(f"{name}: 노드 {len(inputs)} · 이름표 {len(labs)} · {len(prompt):,}자 → 입력 {n_tok:,} 토큰 {tail}")
