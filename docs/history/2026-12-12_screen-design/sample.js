// 시안용 표본 — 답 글은 모양을 보려고 지어낸 것이다 (값·파일:줄은 사실 확인 안 함, 인용하지 말 것). 계약(tasks/askp.md)의 thread·message 모양 그대로. 질문 5개를 1분 안에 연달아 넣은 장면:
// 3번째가 먼저 끝나고(1번째로 나옴), 1번째가 두 번째로 끝남, 나머지 3개는 답하는 중. 4번은 로컬, 5번은 기존 세션에서 가지 침.
window.SAMPLE = {
  now: "2026-12-12T04:03:10",
  memo: "지금 ask_panel 화면을 만드는 중. 답은 짧게, 근거가 있으면 파일:줄로.",
  threads: [
    { id: "t1", title: "doc_reader 청크 크기 기본값이 몇이고 왜 그렇게 정했어?", backend: "claude", context: "memo", status: "idle",
      created_at: "2026-12-12T04:01:58", done_at: "2026-12-12T04:02:49", done_rank: 2, cost_usd: 0.061,
      messages: [
        { role: "user", text: "doc_reader 청크 크기 기본값이 몇이고 왜 그렇게 정했어?" },
        { role: "assistant", status: "done", text: "기본값은 **800자, 겹침 120자**입니다 (`doc_chunker/chunker.py:41`).\n\n- 로컬 Qwen 컨텍스트가 8,192 토큰이라, 찾은 조각 6개 + 질문 + 지침이 한 번에 들어가는 크기에서 정했습니다.\n- 겹침은 표·목록이 조각 경계에서 잘릴 때 앞뒤 문맥을 잃지 않게 하려는 값입니다.\n\n바꾸려면 `chunk(text, size=…, overlap=…)` 인자로 넘기면 됩니다." } ] },
    { id: "t2", title: "stt 화자 분리에서 DiariZen 대신 pyannote 쓰면 뭐가 달라져?", backend: "claude", context: "memo", status: "running",
      created_at: "2026-12-12T04:02:09",
      messages: [
        { role: "user", text: "stt 화자 분리에서 DiariZen 대신 pyannote 쓰면 뭐가 달라져?" },
        { role: "assistant", status: "streaming", text: "stt 등록부(`stt/models.json`)를 보면 화자 분리는 DiariZen 하나만 등록돼 있습니다. pyannote 로 바꾸면 달라지는 점은 세 가지입니다.\n\n1. **설치** — pyannote 3.x 는 Hugging Face 토큰과 모델 약관 동의가 필요합니다. 비밀값은 `~/.config/side-projects/` 에만 두는 규칙이라 사람이 넣어야 합니다.\n2. **정확도** — 공개 벤치마크(AMI·AliMeeting)에서는 DiariZen 쪽 DER 이 더 낮게 보고돼 있습니다. 한국어 회의 녹음으로 잰 값은" } ] },
    { id: "t3", title: "SSE 연결이 브라우저당 6개로 막히는 거 HTTP/2 에서도 그래?", backend: "claude", context: "none", status: "idle",
      created_at: "2026-12-12T04:02:15", done_at: "2026-12-12T04:02:38", done_rank: 1, cost_usd: 0.018,
      messages: [
        { role: "user", text: "SSE 연결이 브라우저당 6개로 막히는 거 HTTP/2 에서도 그래?" },
        { role: "assistant", status: "done", text: "아니요. 6개 제한은 **HTTP/1.1 에서 같은 출처당 동시 연결 수** 제한입니다. HTTP/2 는 연결 하나에 스트림을 여러 개 싣기 때문에 기본 100개 안팎까지 열 수 있습니다.\n\n다만 `127.0.0.1` 로 띄운 uvicorn 은 TLS 없이 HTTP/1.1 로 응답하니, 이 제품에서는 SSE 를 **하나만** 열고 대화별로 이벤트를 나누는 지금 계약이 맞습니다." },
        { role: "user", text: "그럼 탭을 두 개 열면?" },
        { role: "assistant", status: "done", text: "탭마다 SSE 1개씩이라 두 탭이면 2개입니다. 6개까지는 여유가 있습니다." } ] },
    { id: "t4", title: "Qwen 27B INT4 로 8k 넘는 문서 요약할 때 앞을 줄이는 방법 추천", backend: "local", context: "memo", status: "running",
      created_at: "2026-12-12T04:02:31",
      messages: [
        { role: "user", text: "Qwen 27B INT4 로 8k 넘는 문서 요약할 때 앞을 줄이는 방법 추천" },
        { role: "assistant", status: "streaming", text: "8,192 토큰 안에서 긴 문서를 요약하려면 한 번에 넣지 말고 나눠서 줄이는 방식이 안전합니다.\n\n- 문서를 3~4천 토큰 조각으로 나눠 조각마다 요약\n- 조각 요약을 모아 한 번 더 요약 (map-reduce)\n- 표·숫자는" } ] },
    { id: "t5", title: "바자르 계산기 4차 교정에서 어긋남 129→67 줄인 핵심이 뭐였지?", backend: "claude", context: "full", fork_from: "bazaar-sim (a41c…)", status: "running",
      created_at: "2026-12-12T04:02:58",
      messages: [
        { role: "user", text: "바자르 계산기 4차 교정에서 어긋남 129→67 줄인 핵심이 뭐였지?" },
        { role: "assistant", status: "streaming", text: "" } ] }
  ]
};
