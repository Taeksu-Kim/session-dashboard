/* 시안용 가짜 데이터 — 진짜 기록·대화가 아니다 (사용자: "어디 올라가면 곤란해"). 지금 = 10:24:10 로 고정. */
(function () {
  const T = (hms) => Date.parse(`2026-12-12T${hms}+09:00`) / 1000;
  const tool = (name, brief, at, end) => ({ name, brief, at: T(at), end: end ? T(end) : null });
  window.SAMPLE = {
    now: T("10:24:10"),
    memo: { text: "stt 화자 분리 정확도 손보는 중. 답은 짧게, 근거 파일 경로를 붙여서.", updated_at: T("10:02:00") },
    old: 12,   // 어제 이전 질문 수 (지난 질문 서랍)
    threads: [
      { id: "q8", q: "방금 물어본 것들 한 목록으로 정리해 줘 — 질문마다 핵심 답 한 줄과 근거 파일", backend: "local", context: "memo",
        asked: T("10:23:41"), first: T("10:23:44"), end: null, status: "running", tools: [], cost: null,
        text: "앞 질문들을 정리하면:\n\n- **SSE 연결 6개 제한** — HTTP/1.1 에서만 걸림. ask_panel 은 SSE 하나로 모든 대화를 받음 (`static/index.html`)\n- **청크 크기 800** — 표가 잘리지 않는 크기로 고름, 겹침 80 (`doc_chunker/README.md`)\n- **바자르 어긋난 판** — 같은 시드로 두 계산기를 나란히" },
      { id: "q4", q: "바자르 계산기 Rust판과 파이썬판 결과가 어긋나는 판을 어떻게 찾았지?", backend: "claude", context: "full", fork: "바자르 계산기 교정",
        asked: T("10:22:30"), first: T("10:23:02"), end: null, status: "running", cost: null,
        tools: [tool("Read", "sim_rs/src/main.rs", "10:22:36", "10:22:37"), tool("Grep", "first_divergence", "10:22:40", "10:22:47"), tool("Read", "replay/compare.py", "10:22:52", "10:22:53")],
        text: "가지 친 대화(바자르 계산기 교정)에 남은 순서대로 보면, 어긋난 판은 **같은 시드로 두 계산기를 나란히 돌려 처음 갈라지는 사건**을 찾는 방식으로 골랐습니다.\n\n- `replay/compare.py` 가 파이썬판과 Rust판의 사건 목록을 한 줄씩 대 보고, 처음 갈라지는 사건 번호를 적습니다.\n- 948판 중 갈라진 판은 처음 129판이었고, 발동 순서 규칙을 고친 뒤 67판으로 줄었습니다.\n- 남은 67판은 대부분 같은 초에 두 아이템이 함께 발동하는 판이라, 순서를 정하는 규칙" },
      { id: "q3", q: "SSE 연결 6개 제한은 HTTP/2 에서도 똑같이 걸려?", backend: "claude", context: "none",
        asked: T("10:21:15"), first: T("10:21:24"), end: T("10:21:33"), status: "done", cost: 0.041,
        tools: [tool("WebSearch", "browser SSE connection limit HTTP/2", "10:21:17", "10:21:22")],
        text: "아니요 — 6개 제한은 **HTTP/1.1** 에서 브라우저가 한 도메인에 여는 연결 수 제한이라 HTTP/2 에서는 걸리지 않습니다.\n\n- HTTP/2 는 연결 하나에 스트림을 여러 개 실어 보냅니다. 동시 스트림 수는 서버가 정하고(`SETTINGS_MAX_CONCURRENT_STREAMS`), 보통 100 이상입니다.\n- uvicorn 은 HTTP/2 를 받지 않아서 ask_panel 은 HTTP/1.1 로 붙습니다. 그래서 화면은 SSE 를 하나만 열고 모든 대화를 그 줄기로 받습니다.\n- 같은 화면을 탭 여러 개로 열면 탭마다 하나씩 쓰므로, 7번째 탭부터는 연결을 기다립니다." },
      { id: "q2", q: "doc_chunker 청크 크기 기본값은 왜 800 토큰으로 정했어?", backend: "claude", context: "memo",
        asked: T("10:21:10"), first: T("10:21:31"), end: T("10:21:52"), status: "done", cost: 0.088,
        tools: [tool("Grep", "chunk_size", "10:21:13", "10:21:16"), tool("Read", "doc_chunker/README.md", "10:21:19", "10:21:20"), tool("Read", "doc_chunker/chunk.py", "10:21:24", "10:21:25")],
        text: "800 은 임베딩 모델의 입력 한도를 기준으로 잡은 값이 아니라, **표 하나가 잘리지 않는 크기**로 고른 값입니다.\n\n1. `doc_chunker/README.md` 의 '청크 크기' 절: 표·코드 블록을 한 덩어리로 두려다 보니 600 에서는 표 37개 중 9개가 잘렸고, 800 에서 2개로 줄었다고 적혀 있습니다.\n2. 겹침(overlap)은 80 토큰 — 문단 경계에서 자르므로 크게 둘 필요가 없었다는 기록입니다.\n3. 임베딩 한도를 넘는 청크는 `doc_index` 가 다시 나눠 넣습니다.\n\n바꾸려면 `chunk(text, size=…)` 인자로 넘기면 됩니다." },
      { id: "q1", q: "화자 분리 모델을 DiariZen 으로 바꾸면 회의 녹음 정확도가 얼마나 달라져?", backend: "claude", context: "memo",
        asked: T("10:21:04"), first: null, end: null, status: "running", cost: null,
        tools: [tool("Glob", "stt/**/diariz*", "10:21:08", "10:21:09"), tool("Read", "stt/engines/registry.py", "10:21:14", "10:21:15"), tool("Grep", "DER|diarizen", "10:23:29", null)],
        text: "" },
      { id: "q7", q: "health_checkup 서버를 다시 띄우는 명령 알려 줘", backend: "claude", context: "memo",
        asked: T("10:14:02"), first: null, end: T("10:14:40"), status: "error", cost: null, tools: [tool("Read", "health_checkup/README.md", "10:14:09", "10:14:10")],
        text: "", error: "Claude Code 가 결과 없이 끝났습니다 (종료 코드 1). 사용 한도에 닿았습니다 — 잠시 뒤 이어 묻기로 다시 물을 수 있습니다." },
      { id: "q6", q: "ask_panel 메모는 어느 질문에 붙어?", backend: "claude", context: "none",
        asked: T("10:12:30"), first: T("10:12:41"), end: T("10:12:58"), status: "cancelled", cost: null, tools: [],
        text: "맥락을 '메모'로 고른 질문에만 붙습니다. '없음'은 질문만, '전체'는 가지 친 세션의 대화를" },
      { id: "q5", q: "stt 서버 포트가 몇 번이었지?", backend: "local", context: "memo",
        asked: T("10:05:12"), first: T("10:05:13"), end: T("10:05:16"), status: "done", cost: null, tools: [],
        text: "stt 서버는 **8774** 입니다 (`reference/AGENT_PRODUCT.md` 포트 표). 8775 는 임시 실험용으로 잡혀 있습니다." },
    ],
  };
})();
