// 시안용 가짜 묶음 — task·세션·사건은 모두 지어낸 것이다 (진짜 기록 아님, 보안: tasks/askp2.md "캡처는 가짜로만").
// 모양은 계약(tasks/askp2.md) 그대로: GET /api/tasks 행, GET /api/tasks/{name} 의 {task, tree, events}.
// 계약 밖 필드 하나: node.activity = 도구 호출 시각 목록 (시안 A 총보의 음표). A 를 고르면 API 에 추가 요청할 것.
(function () {
  const NOW = Date.parse("2026-12-12T10:40:00+09:00");
  const t = (hm) => Date.parse(`2026-12-12T${hm}:00+09:00`);
  // 결정적 의사 난수 (캡처가 매번 같게)
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  // from~to 사이 도구 호출 시각들. busy = 분당 평균 횟수, gaps = [시작, 끝] 쉬는 구간
  function calls(from, to, busy, gaps = []) {
    const out = [];
    let x = from;
    while (x < to) {
      x += (60000 / busy) * (0.3 + rnd() * 1.4);
      if (x >= to) break;
      if (gaps.some(([a, b]) => x >= a && x <= b)) continue;
      out.push(x);
    }
    return out;
  }
  const node = (o) => Object.assign({ summary: null, cost_usd: null, unknown_lines: 0, last_text: null, activity: [] }, o);

  const bzr = {
    task: {
      name: "bzr4", title: "바자르 계산기 교정 5차",
      goal: "새 판 52개를 계산기로 재현해 실제 결과와 어긋난 판을 20개 이하로 / 고친 규칙마다 재현 판 근거 / README 교정 표 갱신",
      coordinator: "바자르 소통용",
      roles: [
        { session: "bzr4-sim", does: "계산기 규칙 고치기·재현", owns: "tools/sim/**" },
        { session: "bzr4-replay", does: "판 기록 해석·재현 묶음", owns: "replay/**" },
        { session: "bzr4-docs", does: "교정 표·README", owns: "README.md, docs/**" },
      ],
      decisions: ["인챈트 태그는 장전 전 해석으로 임시 진행 (사용자 답 대기)", "재현 묶음은 새 판만 — 948판 전체는 다음 차수"],
      status: ["bzr4-docs: README 교정 표 갱신 끝", "bzr4-sim: 52판 중 31판 재현", "bzr4-replay: 태그 해석 결정 대기"],
    },
    tree: [
      node({ key: "bzr4/coord", kind: "coordinator", name: "바자르 소통용", session_id: "9f2c1a0e", parent_key: null, state: "idle", started_at: t("09:51"),
        last_tool: { name: "SendMessage", brief: "→ bzr4-replay", at: t("10:33") },
        summary: { text: "막힌 replay 세션의 질문을 정리해 사용자 답을 기다리는 중", at: t("10:38"), model: "haiku" }, cost_usd: 0.84,
        activity: calls(t("09:51"), t("10:04"), 2.2).concat(calls(t("10:20"), t("10:34"), 0.9)) }),
      node({ key: "bzr4/sim", kind: "session", name: "bzr4-sim", session_id: "c41d9a77", parent_key: "bzr4/coord", state: "working", started_at: t("10:02"),
        last_tool: { name: "Bash", brief: "pytest -q tests/test_rules.py", at: NOW - 12000 },
        summary: { text: "새 판 52개를 재현하며 어긋난 판정을 하나씩 고치는 중", at: t("10:39"), model: "haiku" }, cost_usd: 1.92,
        activity: calls(t("10:02"), NOW, 3.4, [[t("10:15"), t("10:17")]]) }),
      node({ key: "bzr4/sim/a1", kind: "subagent", name: "Explore — PVE 발동 규칙 찾기", session_id: "c41d9a77", parent_key: "bzr4/sim", state: "done", started_at: t("10:05"),
        last_tool: { name: "Grep", brief: "on_battle_start", at: t("10:11") },
        summary: { text: "PVE 발동 규칙이 적힌 곳 3곳을 찾아 보고함", at: t("10:11"), model: "haiku" }, ended_at: t("10:11"),
        activity: calls(t("10:05"), t("10:11"), 5) }),
      node({ key: "bzr4/sim/a2", kind: "subagent", name: "general-purpose — 새 판 52개 재현", session_id: "c41d9a77", parent_key: "bzr4/sim", state: "working", started_at: t("10:24"),
        last_tool: { name: "Bash", brief: "python replay.py --cases new52 --from 31", at: NOW - 40000 },
        summary: { text: "재현 스크립트로 판 52개 중 31개를 돌림", at: t("10:37"), model: "haiku" },
        activity: calls(t("10:24"), NOW, 1.6) }),
      node({ key: "bzr4/replay", kind: "session", name: "bzr4-replay", session_id: "e8a03b52", parent_key: "bzr4/coord", state: "blocked", started_at: t("10:02"),
        last_tool: { name: "SendMessage", brief: "→ 바자르 소통용 [막힘]", at: t("10:31") },
        summary: { text: "카드 태그 해석이 두 갈래라 소통용에 결정을 요청함", at: t("10:32"), model: "haiku" }, cost_usd: 0.71, blocked_at: t("10:31"),
        activity: calls(t("10:02"), t("10:31"), 2.6, [[t("10:12"), t("10:14")]]) }),
      node({ key: "bzr4/docs", kind: "session", name: "bzr4-docs", session_id: "0b77e1c9", parent_key: "bzr4/coord", state: "gone", started_at: t("10:03"),
        last_tool: { name: "SendMessage", brief: "→ 바자르 소통용 [완료]", at: t("10:21") },
        summary: { text: "교정 결과 표를 README에 옮기고 끝냄", at: t("10:21"), model: "haiku" }, cost_usd: 0.38, ended_at: t("10:22"),
        activity: calls(t("10:03"), t("10:21"), 2.0) }),
    ],
    events: [
      { at: t("10:02"), kind: "spawn", from: "바자르 소통용", to: "bzr4-sim", text: "띄움 — 계산기 규칙 고치기·재현" },
      { at: t("10:02"), kind: "spawn", from: "바자르 소통용", to: "bzr4-replay", text: "띄움 — 판 기록 해석·재현 묶음" },
      { at: t("10:03"), kind: "spawn", from: "바자르 소통용", to: "bzr4-docs", text: "띄움 — 교정 표·README" },
      { at: t("10:05"), kind: "subagent_start", from: "bzr4-sim", to: "Explore", text: "PVE 발동 규칙 찾기" },
      { at: t("10:11"), kind: "subagent_end", from: "Explore", to: "bzr4-sim", text: "PVE 발동 규칙 찾기 — 끝" },
      { at: t("10:14"), kind: "message", from: "bzr4-sim", to: "bzr4-replay", text: "[인계] 발동 규칙 3곳 정리해 둠 — 재현 묶음에 반영해 줘. tasks/bzr4.md 결정 절" },
      { at: t("10:21"), kind: "message", from: "bzr4-docs", to: "바자르 소통용", text: "[완료] README 교정 표 갱신 — 근거: 948판 어긋남 67 → 표 3행" },
      { at: t("10:22"), kind: "cleanup", from: "바자르 소통용", to: "bzr4-docs", text: "정리" },
      { at: t("10:24"), kind: "subagent_start", from: "bzr4-sim", to: "general-purpose", text: "새 판 52개 재현" },
      { at: t("10:31"), kind: "message", from: "bzr4-replay", to: "바자르 소통용", text: "[막힘] 인챈트 태그를 장전 전에 볼지 후에 볼지 — 두 해석의 결과가 7판에서 갈림" },
      { at: t("10:33"), kind: "message", from: "바자르 소통용", to: "bzr4-replay", text: "[요청] 사용자 답 올 때까지 장전 전 해석으로 나머지 21판 진행해 줘" },
      { at: t("10:36"), kind: "message", from: "bzr4-sim", to: "바자르 소통용", text: "[요청] 세션 추가: 948판 전체 회귀 / tools/sim_rs/**" },
    ],
  };

  const ytn = {
    task: {
      name: "ytn2", title: "유튜브 FDE 영상 정리",
      goal: "영상 3편을 받아 적고 정보·정리 두 층으로 / 용어 12개 예시 포함 / 화면에서 확인",
      coordinator: "유튜브 소통용",
      roles: [
        { session: "ytn2-stt", does: "받아 적기·화자 분리", owns: "stt_runs/**" },
        { session: "ytn2-notes", does: "정리 층 쓰기", owns: "notes/**" },
      ],
      decisions: ["stt 1.7B 유지 — 9B 는 과함"], status: ["ytn2-stt: 2편째 받아 적는 중"],
    },
    tree: [
      node({ key: "ytn2/coord", kind: "coordinator", name: "유튜브 소통용", session_id: "51aa0c3d", parent_key: null, state: "idle", started_at: t("09:40"),
        last_tool: { name: "Read", brief: "tasks/ytn2.md", at: t("10:18") },
        summary: { text: "작업 세션 둘의 진행을 보며 기다리는 중", at: t("10:30"), model: "haiku" }, cost_usd: 0.42,
        activity: calls(t("09:58"), t("10:06"), 2).concat(calls(t("10:16"), t("10:19"), 1.5)) }),
      node({ key: "ytn2/stt", kind: "session", name: "ytn2-stt", session_id: "7d3e90b1", parent_key: "ytn2/coord", state: "working", started_at: t("10:00"),
        last_tool: { name: "Bash", brief: "python -m stt run ep2.mp4 --diarize", at: NOW - 95000 },
        summary: { text: "2편째 영상을 받아 적으며 화자 이름을 맞추는 중", at: t("10:37"), model: "haiku" }, cost_usd: 0.66,
        activity: calls(t("10:00"), NOW, 1.2, [[t("10:22"), t("10:29")]]) }),
      node({ key: "ytn2/stt/a1", kind: "subagent", name: "general-purpose — 화자 분리 비교", session_id: "7d3e90b1", parent_key: "ytn2/stt", state: "done", started_at: t("10:08"),
        last_tool: { name: "Bash", brief: "diff spk_a.json spk_b.json", at: t("10:19") }, ended_at: t("10:19"),
        summary: { text: "DiariZen과 기본 분리 결과를 비교해 표로 보고함", at: t("10:19"), model: "haiku" },
        activity: calls(t("10:08"), t("10:19"), 3) }),
      node({ key: "ytn2/notes", kind: "session", name: "ytn2-notes", session_id: "a90c4e12", parent_key: "ytn2/coord", state: "idle", started_at: t("10:00"),
        last_tool: { name: "Write", brief: "notes/ep1.md", at: t("10:26") },
        summary: { text: "1편 정리를 끝내고 2편 받아 적기를 기다리는 중", at: t("10:27"), model: "haiku" }, cost_usd: 0.55,
        activity: calls(t("10:01"), t("10:27"), 2.4) }),
    ],
    events: [
      { at: t("10:00"), kind: "spawn", from: "유튜브 소통용", to: "ytn2-stt", text: "띄움 — 받아 적기·화자 분리" },
      { at: t("10:00"), kind: "spawn", from: "유튜브 소통용", to: "ytn2-notes", text: "띄움 — 정리 층 쓰기" },
      { at: t("10:08"), kind: "subagent_start", from: "ytn2-stt", to: "general-purpose", text: "화자 분리 비교" },
      { at: t("10:17"), kind: "message", from: "ytn2-stt", to: "ytn2-notes", text: "[인계] 1편 받아 적기 끝 — stt_runs/ep1.json, 화자 3명" },
      { at: t("10:19"), kind: "subagent_end", from: "general-purpose", to: "ytn2-stt", text: "화자 분리 비교 — 끝" },
      { at: t("10:27"), kind: "idle", from: "ytn2-notes", to: "유튜브 소통용", text: "쉬는 중 — 다음 입력 기다림" },
    ],
  };

  const askp = {
    task: { name: "askp2", title: "ask_panel 세션 오버뷰", goal: "첫 화면 = task 오버뷰, task 를 누르면 세션 나무·상태·한 문장 요약·사건이 실시간으로", coordinator: "소통용",
      roles: [{ session: "askp2-api", does: "기록 읽기·요약기·API", owns: "ask_panel/*.py" }, { session: "askp2-ui", does: "화면·browser_check", owns: "static/**" }], decisions: [], status: [] },
    tree: [
      node({ key: "askp2/coord", kind: "coordinator", name: "소통용", session_id: "2c0d8e44", parent_key: null, state: "idle", started_at: t("08:40"),
        last_tool: { name: "Write", brief: "tasks/askp2.md", at: t("08:46") }, summary: { text: "두 세션을 띄우고 결과를 기다리는 중", at: t("09:10"), model: "haiku" },
        activity: calls(t("10:00"), t("10:04"), 1) }),
      node({ key: "askp2/api", kind: "session", name: "askp2-api", session_id: "c45543c4", parent_key: "askp2/coord", state: "working", started_at: t("08:46"),
        last_tool: { name: "Edit", brief: "ask_panel/monitor.py", at: NOW - 30000 }, summary: { text: "기록 꼬리 읽기와 사건 분류를 만들고 시험하는 중", at: t("10:36"), model: "haiku" },
        activity: calls(t("09:58"), NOW, 2.8) }),
      node({ key: "askp2/ui", kind: "session", name: "askp2-ui", session_id: "b9e8d0d6", parent_key: "askp2/coord", state: "working", started_at: t("08:46"),
        last_tool: { name: "Write", brief: "docs/history/…/mock-a.html", at: NOW - 70000 }, summary: { text: "화면 콘셉트 시안 두 장을 만드는 중", at: t("10:35"), model: "haiku" },
        activity: calls(t("09:58"), NOW, 2.1) }),
    ],
    events: [{ at: t("10:12"), kind: "message", from: "askp2-api", to: "askp2-ui", text: "[인계] 가짜 기록으로 서버 뜸 — ASKP_FAKE=1" }],
  };

  const meal = {
    task: { name: "meal3", title: "식단 기록 사진 입력", goal: "사진 한 장으로 끼니 기록 / 화면에서 고침", coordinator: "식단 소통용", roles: [], decisions: [], status: [] },
    tree: [
      node({ key: "meal3/coord", kind: "coordinator", name: "식단 소통용", parent_key: null, state: "gone", started_at: t("06:10") }),
      node({ key: "meal3/vis", kind: "session", name: "meal3-vision", parent_key: "meal3/coord", state: "gone", started_at: t("06:15") }),
      node({ key: "meal3/ui", kind: "session", name: "meal3-ui", parent_key: "meal3/coord", state: "gone", started_at: t("06:15") }),
    ],
    events: [{ at: t("07:48"), kind: "message", from: "meal3-ui", to: "식단 소통용", text: "[완료] browser_check 38/38 — 사진 입력·고치기" }],
  };

  const details = { bzr4: bzr, ytn2: ytn, askp2: askp, meal3: meal };
  // GET /api/tasks 행 — 위 상세에서 계산 (손으로 옮기지 않음)
  const tasks = Object.values(details).map((d) => {
    const sessions = d.tree.filter((n) => n.kind !== "subagent");
    const live = sessions.filter((n) => n.state !== "gone" && n.state !== "done").length;
    const blocked = d.tree.filter((n) => n.state === "blocked").length;
    const last = d.events.slice().sort((a, b) => b.at - a.at)[0];
    return { name: d.task.name, title: d.task.title, goal: d.task.goal, coordinator: d.task.coordinator,
      sessions_live: live, sessions_total: sessions.length, blocked,
      last_event: last ? { at: last.at, kind: last.kind, text: last.text } : null, updated_at: last ? last.at : 0 };
  }).sort((a, b) => b.updated_at - a.updated_at);

  window.SAMPLE = { now: NOW, tasks, details,
    health: { summarizer: { kind: "haiku", ok: true, spent_hour_usd: 0.041, cap_usd: 0.5 }, agents_ok: true } };
})();
