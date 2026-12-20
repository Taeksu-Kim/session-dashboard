# (옛 README — ask_panel 시절, 2026-12-12~19 기록. 지금 설명은 저장소 README.md) ask_panel — 여러 세션 task 를 한눈에 보고, 질문은 연달아 던진다

세 가지를 한 서버·한 화면에서 한다.
- **task·세션 모니터**: `side_projects/tasks/*.md` 의 task 마다 소통용 세션 · 작업 세션 · 서브에이전트 나무, 각자 상태·지금 하는 일·
  한 문장 요약(Haiku), 세션끼리 주고받은 사건이 실시간으로 보인다. 기록 파일을 코드로 읽는다 — LLM 은 요약 한 문장에만.
  task 화면은 두 보기: **관계**(기본 — 소통용 아래 작업 세션 카드, 띄움 선과 주고받은 메시지 선·종류별 수 알약, 알약을 누르면 그 대화만) /
  **시간**(총보 — 세션마다 시간축 위 도구 호출·메시지 화살).
- **터미널 칸**: 관계 보기의 카드나 총보의 단 머리를 누르면 오른쪽 칸에 그 백그라운드 세션의 진짜 Claude Code 화면(`claude attach <id>`)이 열리고
  그대로 입력·승인·슬래시 명령이 된다 — **보기 전용이 아니다**. "새 세션"은 그 task 에 bg 세션을 띄우고 붙는다.
  왼쪽 목록의 **"새 작업"**은 task 없이 소통용 bg 세션을 띄우고 붙는다 — 그 세션이 multi-session 스킬로 task 파일을 만들어 `소통용: <이름>` 을 적으면
  "시작 중"에서 그 task 로 옮겨 간다. 다중 세션 작업을 터미널 대신 이 화면에서 시작할 수 있다.
- **질문**: 질문 여러 개를 기다리지 않고 던진다. 질문마다 실행이 따로 돌고, 먼저 끝난 답이 먼저 나온다.
상태는 서비스 SQLite 한 곳에 있고, 화면과 다른 세션(API) 양쪽에서 읽는다.

> 필요: `doc_parser` (doc_reader 저장소 — `pip install --config-settings editable_mode=compat -e doc_reader/doc_parser`). 서버의 127.0.0.1 허용 목록(`doc_parser.local_guard`)이 여기 있다.

## 띄우기
```bash
cd <저장소>
python -m ask_panel serve            # http://127.0.0.1:8778
#   --data-dir ~/.local/share/ask_panel (기본)  --port 8778 (기본)
ASKP_FAKE=1 python -m ask_panel serve --data-dir /tmp/askp   # 가짜 실행기 + 가짜 task·세션 기록 (화면 개발·캡처용)
#   --tasks-dir side_projects/tasks (기본)  --projects-dir ~/.claude/projects (기본)
```
- 127.0.0.1 고정. 화면은 `GET /` = `ask_panel/static/index.html` 한 장.
- 가짜 실행기는 질문 안 표식으로 동작을 고른다: `[n=글자수]` `[delay=조각 간격 초]` `[error]`. `ASKP_FAKE_LOCAL=off` 면 로컬을 꺼진 것으로.
- `claude` 가 없거나 vLLM 이 꺼져 있어도 서버는 뜬다. 그 실행기만 잠기고 `GET /api/health` 가 이유와 켜는 법을 준다.
- `ASKP_FAKE=1` 이면 `<data-dir>/fake_monitor/` 에 가짜 task 3개·세션 기록을 새로 만들고, 재생기가 `ASKP_FAKE_REPLAY` 초(기본 3, 0=끔)마다
  도구 호출·메시지·서브에이전트 시작/끝·상태 바뀜을 덧붙인다. **캡처·작업 기록은 이 가짜로만** 찍는다.

## 보안 — 127.0.0.1 에서만, 다른 웹페이지도 못 부름
- 127.0.0.1 에만 묶는다. 그래도 브라우저는 외부 페이지 대신 요청을 보낼 수 있어서(사전 확인 없는 POST·DNS 재바인딩 — 2026-12-12 실측)
  모든 요청 앞에 `guard.LocalOnly` 가 있다: Host 가 `127.0.0.1|localhost|[::1]:<이 포트>` 가 아니면 403 · Origin 이 있으면 같은 출처만 (403) ·
  `Sec-Fetch-Site: cross-site` 403 · POST·PUT·PATCH·DELETE 는 `Content-Type: application/json` 만 (415, 본문 없는 취소도 `{}` 를 보낸다).
  Origin 없는 curl·다른 세션의 httpx 는 통과.
- **터미널 칸(WebSocket)은 세 겹**: ① 같은 Host·Origin 검사 + **Origin 필수**(브라우저는 WS 에 늘 싣는다 — 없으면 화면이 아님) — 수락 전에 닫아 403
  ② 서버 시작 때 만든 무작위 토큰(`secrets.token_urlsafe(32)`) — `GET /` 의 HTML(`<meta name="askp-term-token">`)에만 실리고 다른 API 로 안 나간다.
  WS `?t=` 와 `POST /api/term/new` 의 `x-askp-term-token` 헤더로 확인(`hmac.compare_digest`), 틀리면 403. 서버를 다시 띄우면 바뀐다
  ③ 대상 id 가 8자 16진수이고 **task 총보에 있는 붙을 수 있는 bg 세션**(또는 이 서버가 방금 띄운 것)이어야 한다.
  PTY 로 띄우는 명령은 `claude attach <id>` 하나, 새 세션은 `claude --bg -n <이름>`(한 번 돌려 id 만 받음) — 인자 리스트로만(셸 없음),
  이름은 `[0-9A-Za-z가-힣][0-9A-Za-z가-힣_.-]{0,39}`. 동시 PTY 4개. xterm.js 는 `static/vendor/xterm/` 에 고정 판(5.5.0·fit 0.10.0) — 밖으로 나가는 요청 0.
  시험: 토큰 없음·틀림·한 글자 다름 / 외부·null·다른 포트 Origin / Origin 없음 / 바꾼 Host·`0.0.0.0` Host·다른 포트 Host / id 모양 틀림 → 403,
  `::1`·다른 인터페이스 주소로는 연결 자체가 안 됨, 정상 1건 101 / 실제 브라우저에서 다른 출처 페이지가 토큰을 알아도 거부.
- 세션 기록 원문은 화면에만 간다. **공개 저장소에 넣지 않을 것**: `side_projects/tasks/`, data-dir(`~/.local/share/ask_panel` — 요약 글이 들어 있음),
  진짜 기록으로 찍은 캡처.
- 요약기 `haiku` 는 세션마다 도구 설명 10줄·마지막 말 한 줄(묶음 하나에 최대 15세션)을 Anthropic 으로 보낸다 (세션 자체가 이미 보내는 내용과 같은 범주). `local` 이면 밖으로 안 나가고,
  `off` 면 아무 데도 안 보낸다. 화면은 `summarizer.sends_outside` 로 표시한다.

## task·세션 모니터
**읽는 것** (2026-12-12, Claude Code 2.1.345~346 에서 확인):
- task 파일: 첫 줄 `# <이름> — <제목>`, `끝 조건:`, `소통용:`, `## 역할` 표, `## 결정`·`## 상태` 목록, `## 세션` 줄(`- <시각> 띄움|정리 \`<이름>\` (id <8자>) — <역할>`).
- 살아 있는 세션 목록 (`session_files.py`, 12-13): `claude agents --json` 을 반복 실행하지 않고 **세션 파일을 매 tick 직접 읽는다** (약 0.001초).
  `claude` 는 실행마다 정책 확인으로 `/mnt/c/.../reg.exe` 를 2번 띄우고 /mnt/c 를 200번 넘게 뒤져서(12-13 strace), 3초마다 돌리면 C: 끊김의 유력 원인이었다.
  - `~/.claude/sessions/<pid>.json` — 살아 있음 = `/proc/<pid>` 가 있고 그 시작 시각(stat 22번째 칸)이 파일 `procStart` 와 같음 (죽은 세션 파일이 남는다: 105개 중 3개만 살아 있음).
    bg 세션 상태(working·blocked·done)는 `~/.claude/jobs/<jobId>/state.json` 의 `state`. agents 와 같은 모양으로 바꿔 넘김: kind `bg`→`background`, `jobId`→`id`, status `shell`→`busy`.
  - 같은 시점 대조(12-13, 35회·행 105개): 살아 있는 목록·이름·종류·bg 상태·id·cwd 차이 0, status 만 `shell`↔`busy` 35건 → 위 바꿈으로 고침. 상세 `docs/history/2026-12-13_session-files/`.
  - `claude agents` 는 **보충으로만**: 화면(SSE)이 열려 있고 + **state.json 을 못 읽은** bg 세션이 있을 때 + 60초에 1번 이하(`SUPPLEMENT_EVERY`).
    12-13 부터 bg 상태·`detail`·`intent` 를 state.json 에서 다 채워서(역할 칸이 비면 `intent` 첫 줄이 맡은 일) 보통은 0번.
    세션 파일이 깨졌으면(살아 있는 pid 파일이 두 번 잇따라 JSON 아님·필수 칸 pid·sessionId·procStart·kind 없음·다른 pid 공간) agents 로 넘어가되 같은 간격,
    화면에 알림 한 줄(`/api/monitor/health` 의 `sessions.note`). 터미널 칸이 새 세션을 띄운 직후(`poke`)에도 agents 는 안 부른다.
  - task 와 연결: `소통용:` 이름 = 목록의 name, `## 세션` 줄 id = 세션 id 앞 8자.
  **연결 안 되는 세션은 읽지도 않는다.** 꺼진 세션은 기록 파일을 이름(소통용, SQLite 에 기억)·id 앞 8자로 찾는다.
- 세션 기록 `~/.claude/projects/<cwd 의 영숫자·- 밖을 - 로>/<세션 id>.jsonl` + `<세션 id>/subagents/agent-*.jsonl·meta.json`. 1초마다 크기만 보고
  늘어난 끝만 읽는다 (처음엔 끝에서 400줄, 덜 쓴 마지막 줄은 기다림, 파일이 줄면 처음부터). 진짜 기록 첫 읽기 0.38초 · 이후 0.005초 (12-12 측정).
- 쓰는 줄: `assistant` 의 tool_use·text, `user` 의 cross-session-message · idle notice · task-notification(사람·하네스가 넣은 글만 — tool_result 안은 안 봄),
  `ai-title`, `cost-state`(누적 비용). 아는데 안 쓰는 type 은 건너뛰고, **모르는 type·깨진 줄은 `unknown_lines` 로 센다** (CLI 형식이 바뀌면 이 숫자가 는다).
- 같은 메시지를 보낸 쪽(SendMessage)과 받은 쪽(cross-session-message)이 둘 다 남기므로 (보낸 이, 앞 100자, 10분 안)을 한 사건으로 친다.
  알림 구독(빈 메시지 + notify_when_idle)은 사건이 아니다. task-notification(백그라운드 명령·서브에이전트 끝)도 사건이 아니라 그 세션의 활동 줄(`bgnote`)이다.
- 소통용 하나가 task 여럿을 맡으므로 task 마다 **소통용 보기**(`<소통용 key>@<task>`)를 둔다 — 그 task 이름이나 그 task 작업 세션 이름을 언급한 활동만 담고,
  개요·총보·한 줄 요약은 이 보기를 쓴다. 소통용의 사건은 그 task 세션과 주고받은 것 + 첫 띄움 10분 전부터 그 task 얘기인 것만, 서브에이전트도 그 task 얘기로 띄운 것만.
- 한 줄 요약은 한국어만 — 한글이 없는 요약은 버리고, 요약이 없을 때 대신 보이는 마지막 글도 한국어일 때만.

**터미널 묶음 — 터미널에서 연 세션이 multi-session 스킬을 부른 경우** (`terminal.py`, 2026-12-13): task 파일 없이 서브에이전트로 일을 나누면
위 규칙으로는 아무것도 안 보였다 (바자르 세션: 담당자 다섯·통합전략 여섯). 그래서 스킬 호출 자체를 찾는다.
- `~/.claude/projects/*/*.jsonl`(최근 7일 안에 고친 것) 의 assistant `tool_use` 중 `name == "Skill"` · `input.skill == "multi-session"` **정확히 일치**만.
  문자열 "multi-session" 이 든 줄을 다 잡으면 skill-craft 호출 args 에 그 낱말이 있는 세션이 잡힌다. bg 세션의 줄(`sessionKind: "bg"`)·agents 가
  background 인 세션·'새 작업'으로 띄운 세션·이미 task 의 소통용인 세션은 뺀다 — 그 세션이 나중에 task 파일을 쓰면 그 task 쪽으로 옮겨 가 두 번 안 나온다.
- 파일마다 읽은 위치를 기억해 늘어난 끝만 읽는다 (처음 한 번은 전체를 8MB 씩, 바이트에서 낱말을 먼저 찾고 맞는 줄만 JSON 으로). 5초마다, 모니터 lock 밖에서.
- 스킬 호출 하나 = 묶음 하나 (`terminal-<세션 id 8자>-<n>`). 그 호출 **뒤**(다음 호출 전)에 띄운 서브에이전트와 그 세션이 Bash 로 직접 띄운
  `claude --bg … -n <이름>` 세션만 담는다. 이름표 재료는 스킬 args, 비었으면 그 대화의 첫 사람 말 (기존 이름표 길 그대로).
- 진행 판정은 task 와 같은 규칙: 일꾼(서브에이전트·bg 세션)이 하나라도 살아 있으면 진행 중. 끝 표시 없이 30분 넘게 조용한 서브에이전트는 일꾼으로 안 센다.
- 서브에이전트마다 설명·모델·effort(`agent-*.meta.json`)·상태·끝 보고 앞부분(`SubagentHandback` 의 message). **보기만**: 대화형 세션 안의
  서브에이전트라 붙기·보내기·새 세션이 없다 (서버가 `attach.ok=false, why=readonly` 로 막음).

**"방금" 줄 — LLM 없이 늘 보이는 층** (`records.tool_brief`): 노드마다 마지막 도구를 Claude 가 스스로 단 설명으로 한 줄. Agent·Bash 는 description
(Bash 는 없으면 명령 앞부분), Read·Edit·Write 는 "파일명 읽기/편집/작성", SendMessage 는 summary 나 첫 줄. 요약이 없거나 오래돼도 보인다.
끝난 bg 세션(state.json `failed`·`stopped`)은 그 자리에 `detail` 한 줄(영어, 160자)이 "실패:/멈춤:" 으로 붉게.

**요약 — 세션마다 "지금 하는 일" 한 줄** (`summarizer.py`, 12-13 묶음으로 바꿈): 화면(SSE)이 열려 있을 때만 · **3분(`BATCH_EVERY`)마다 요청 하나** ·
새 활동이 있는 노드 전부(최대 15, 최근 것 먼저)와 새 이름표를 한 요청에 묶는다 · 지난 한 시간 합계 상한(기본 $0.50). 노드마다 입력 = 이름·맡은 일(역할/
서브에이전트 설명·task 제목) + "방금" 줄 최근 10개 + 마지막 말 한 줄 (bg 는 state.json `detail` 도 — 화면엔 안 보임). 답은 노드별 키의 JSON 하나 —
키가 없거나 한국어가 아닌 노드만 버리고, 묶음이 통째로 실패하면 다음 차례에 다시, 같은 노드가 두 번 잇따라 실패하면 10분 쉼. 수동 요약은 같은 프로세스로 바로.
Haiku 는 **띄워 둔 프로세스 하나**: `claude -p --input-format stream-json --output-format stream-json --verbose --model haiku --setting-sources "" --tools ""
--strict-mcp-config --no-session-persistence`, 요청 하나씩 stdin 에 넣고 `type: result` 의 `result`·`total_cost_usd`(프로세스 누적 → 차이로 요청 비용) 를 읽는다.
20요청마다·쌓인 입력 4만 토큰 넘음(`CONTEXT_LIMIT` — 한 프로세스 안에선 앞 요청이 대화로 쌓인다)·죽음·90초 시간 초과면 다시 띄움. 실패 뒤 30초 → 2분, 3번 잇따르면 잠그고 화면에 이유 한 줄 (요약기를 끄고 켜면 풀림).
서버 종료·요약기 바꿈(off/local)·화면 없음 10분이면 프로세스를 내린다. 프롬프트 첫 줄 "요청마다 독립이다 — 앞 요청의 내용은 쓰지 않는다".
로컬 요약기는 같은 묶음을 12,000자까지 (Qwen 토크나이저로 꽉 찬 묶음 입력 4,652 + 답 1,200 토큰 < 8,192, `tools/batch_tokens.py`).
`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, cwd = data-dir. 묶음 비용은 `summary_batch` 표, 결과·고른 요약기·상한은 SQLite (재시작 뒤에도).
전후 수치(모의 1시간·노드 20: 띄우기 610 → 5, 요청 610 → 20)·진짜 Haiku 실측은 `docs/history/2026-12-13_summary-batch/`.
task 폴더(`side_projects/tasks/*.md`, /mnt/d)는 매 tick 이 아니라 5초(`TASKS_EVERY`)마다 읽는다 — 터미널 칸이 세션을 띄운 직후(`poke`)는 바로.

**task 이름표 — task 마다 짧은 한국어 이름** (`summarizer.py` 의 `SummaryWorker.run_label`): 스킬이 지은 줄임 이름(askp6·dbt5)만으론 무슨 일인지 안 읽혀서.
task 제목(첫 줄 `— ` 뒤)으로 요약기를 한 번 부르고 `task_label` 표에 (task, 제목, 이름표)를 남긴다 — **제목이 바뀔 때만 다시**. 요약과 같은 실행기·고른 요약기·
시간당 상한·끔·화면이 열려 있을 때만을 그대로 쓰고, 한 바퀴에서 이름표를 요약보다 먼저 돈다. 실측(12-13, 진짜 task 16개): Haiku 16건 약 35초·합계 $0.002 안팎.
Haiku 는 "프로젝트 이름·괄호를 빼라"를 자주 어겨서(16건 중 6건) 맨 앞 snake_case 이름(`ask_panel`)·괄호 설명·줄임 이름은 코드로 뗀다.
요약 묶음에 같이 실려 간다 (12-13 부터 따로 안 부름). 한국어가 아닌 답은 빈 이름표로 남겨 같은 제목으로는 다시 안 부르고, 실패는 다음 묶음에 다시(두 번 잇따르면 10분 쉼). 이름표가 없거나 꺼져 있는 동안은 `taskfile.title_label`
(제목의 첫 `:` 앞이 22자 안이면 그것, 아니면 앞 18자 + …)이 대신 — 화면에 빈칸이 없다. 이름표는 화면용만이고 task 파일·세션 이름은 고치지 않는다.
화면: 왼쪽 목록·개요·task 머리에서 이름표가 주, 줄임 이름은 옆에 작게(진행 중 목록 줄은 둘째 줄 앞). task 안에서는 작업 세션 이름의 task 접두어를 뗀다
(askp6-ui → ui, 원래 이름은 마우스를 올리면·`data-name`, 터미널·attach 는 원래 이름). 찾기 칸은 이름표·줄임 이름·제목 모두로 찾는다.

## 질문마다 고르는 것
| | 값 | 뜻 |
|---|---|---|
| 실행기 `backend` | `claude`(기본) / `local` | Claude Code headless / 로컬 Qwen (vLLM :8002) |
| 맥락 `context` | `none` / `memo`(기본) / `full` | 없음 / 메모 한 장을 시스템 프롬프트에 / 기존 Claude Code 세션에서 가지 치기(`fork_from`, Claude 만) |
| 폴더 `cwd` | 기본 `<작업 공간>` | Claude 가 읽을 수 있는 범위 |

**Claude 로 고르면 질문과 메모가 Anthropic 으로 나간다** (화면이 처음 쓸 때 알린다).

## API (요약)
| | |
|---|---|
| `GET /api/health` | `{"backends": {"claude": {ok, reason}, "local": {ok, reason}}, "fake"}` |
| `GET /api/threads` | 대화 목록, 최근 것 먼저, 각자 `last` (마지막 메시지 앞 200자) |
| `POST /api/threads` | `{question, backend?, context?, fork_from?, cwd?, origin?}` → 201, 바로 실행. 빈 질문 400 · 못 쓰는 실행기 409 · full 인데 fork_from 없음 400 · 로컬+full 400 |
| `GET /api/threads/{id}` | `{thread, messages}` · 없으면 404 |
| `POST /api/threads/{id}/messages` | 이어 묻기 `{text}` → 202 `{message_id}` · 답하는 중이면 409 |
| `POST /api/threads/{id}/cancel` | `{ok}` — 프로세스 그룹까지 끝냄 |
| `GET /api/events` | SSE 하나로 모든 대화: `snapshot`(연결 직후 실행 중인 답의 지금까지 글·`tools`·`first_at`) · `thread` · `delta` · `tool` · `done` · `error` |
| `GET·PUT /api/memo` | 메모 한 장 |
| `GET /api/sessions` | 가지 칠 수 있는 Claude Code 세션 (세션 파일에서, 못 읽을 때만 `claude agents --json`) |
| `GET /api/tasks` | task 줄 목록, 최근 것 먼저: `{name, title, label, label_model, goal, coordinator, sessions_live, sessions_total, working, blocked, subagents_live, last_event, updated_at}` |
| `GET /api/tasks/{name}` | `{task: {…, roles, decisions, status, sessions}, tree: [노드], events: [최근 100]}` · 없으면 404 |
| `GET /api/monitor/health` | `{agents_ok, agents_error, projects_dir, tasks_dir, summarizer: {kind, ok, reason, spent_hour_usd, cap_usd, sends_outside}, unknown_lines_total, cli_version, fake, term, sessions: {source: files\|agents, note, agents_calls, agents_last_at, agents_every}}` — `note` 가 있으면 화면 머리에 한 줄 |
| `PUT /api/monitor/summarizer` | `{kind: haiku\|local\|off, cap_usd?}` · 잘못된 값 400 · 못 쓰는 요약기 409 (+ 켜는 법) |
| `POST /api/monitor/summarize/{key}` | 지금 한 번 (상한 안에서) · 없는 노드 404 · 꺼짐·상한·요약 중 409 · 모델 실패 502 |

노드 = `{key, kind: coordinator|session|subagent, name, session_id, parent_key, state: working|idle|done|blocked|gone, started_at, state_since, ended_at,
last_tool: {name, brief, at}, last_text, summary: {text, at, model}, cost_usd, unknown_lines, tool_times: [최근 2시간 도구 호출 시각], title, role, agent_type, model, last_at,
attach: {ok, id, why: null|subagent|interactive|gone}}` — `attach` 는 터미널 칸이 붙을 수 있나 (bg 세션만, 정리된 세션은 붙으면 다시 깨우므로 막음).
`state_since` 는 서버가 처음 본 상태면 어림(일하는 중 = 시작 시각, 멈춤 = 마지막 기록·정리 시각).
사건 = `{id, at, task, kind: message|idle|notice|spawn|cleanup|state|subagent_start|subagent_end, from, to, text(첫 줄 200자)}`.
SSE 에 더해지는 것: `task` = `{task: 줄}` (지워지면 `{task: {name, removed: true}}`) · `node` = `{task, node}` · `event` = 사건.
모니터 자체는 기록을 **보기만** 한다. 세션에 입력하는 길은 터미널 칸 하나이고, 파일에 쓰는 것은 "새 세션"이 task 파일에 남기는 한 줄뿐.

### 터미널 칸
| | |
|---|---|
| `GET /api/term` | `{ok, reason, live, max, cwd}` — `claude` 가 없으면 `ok:false` + 켜는 법 (`/api/monitor/health` 의 `term` 도 같음) |
| `POST /api/term/new` | `{task, name}` + 헤더 `x-askp-term-token` → 201 `{id, name, task, line}`. `claude --bg -n <이름>` 을 `cwd`(side_projects)에서 띄우고 task 파일 `## 세션` 절 끝에 `- <시각> 띄움 \`<이름>\` (id <8자>) — 터미널 — 폴더 … — ask_panel 화면에서 띄움` 한 줄 → 총보에 단으로 보임. 토큰 없음·틀림 403 · 이름 모양 400 · 없는 task 404 · 이미 쓰는 이름 409 · claude 없음 503 · 띄우기 실패 502 |
| `POST /api/term/new` (task 없음 = **새 작업**) | `{name?, prompt?, model?, mode?}` + 같은 헤더 → 201 `{id, name, task: null}`. `claude --bg -n <이름> [--model sonnet\|haiku\|opus] [--permission-mode auto\|manual] [첫 지시]` 를 side_projects 에서 띄우고 SQLite `launch_pending` 에 남김 → **시작 중**. 이름이 없으면 `work-월일-시분`. 첫 지시는 4000자까지·`-` 로 시작하면 400(옵션으로 읽힘) · 모르는 모델·모드 400 · 이미 쓰는 이름(작업 세션·task 소통용·시작 중) 409 |
| `GET /api/pending` | 시작 중 목록 (새것이 위): `{id, name(지금 이름), launch_name, prompt(160자), model, mode, created_at, state, attach}`. SSE `pending` 으로도 옴 |
| `POST /api/pending/<id>/dismiss` | `{}` + 토큰 헤더 → 시작 중에서만 뺀다 (세션은 그대로). 없는·옮겨 간 id 404 |
| `WS /api/term/ws?t=<토큰>&id=<8자>&cols=&rows=` | 들어오는 것: 바이너리 = 키 입력, 글 `{"t":"in","d"}` · `{"t":"resize","cols","rows"}` / 나가는 것: 바이너리 = 화면 바이트, 글 `{"t":"exit","code"}` · `{"t":"error","status","reason"}` (붙을 수 없는 세션 403 · 상한 429 · claude 없음 503) |
- 소켓이 끊기면(닫기·탭 닫기·새로고침) attach 프로세스 그룹에 SIGHUP → SIGTERM → SIGKILL. **bg 세션은 계속 돈다** (12-12 실측: 진짜 attach 가 SIGHUP 0.01초에 끝나고 세션은 agents 에 그대로). 서버가 내려갈 때도 같음.
- 대화형 세션(터미널에서 직접 연 것, 보통 소통용)·서브에이전트·정리된 세션은 "붙을 수 없음 + 까닭". 붙은 터미널은 다른 단을 골라도 그대로이고 '끊기'로만 닫힌다.
- 새로 띄운 bg 세션은 프롬프트를 기다리는 동안 `claude agents` 가 `state: blocked` 로 알려서 총보에 '막힘'으로 보인다 (12-12 실측 — 첫 프롬프트를 넣으면 바뀜).
- `ASKP_FAKE=1` 이면 가짜 claude(`python -m ask_panel.fake_term`: attach = raw 에코, `--bg` = 가짜 묶음에 세션을 더함)로 돈다.
- **새 작업 → task 로 옮겨 감** (`monitor._claim`): 잇는 열쇠는 bg id. 매 tick agents 줄(id → 지금 이름·세션 id)로 맞추고, 어느 task 의 `소통용:` 이
  띄운 이름 / 지금 이름 / 그 task 소통용 노드의 세션 id 중 하나면 그 task 로 옮긴다(`claimed_task`, 재시작 뒤에도 다시 안 나타남).
  이름이 바뀐 소통용도 단에 붙는다: `소통용:` 이름이 agents 에 없으면 예전에 본 그 이름의 세션 id → 그 이름으로 띄운 새 작업의 bg id 순으로 찾는다 (`_row_for_name`).
  소통용만 있고 작업 세션을 아직 안 띄운 task 는 화면에서 '준비 중'으로 진행 중에 둔다.
- 새 작업의 권한 모드 기본은 auto — multi-session 스킬의 작업 세션(`sessions.py spawn`)이 auto 라, 모드가 다르면 작업 세션이 보낸 메시지가 승인 대기에 걸린다.
- 시작 중 세션이 작업 세션을 띄울 때 `--add-dir` 에 신뢰 안 된 폴더(예: 작업 scratchpad)를 주면 `claude --bg` 가 "Added folder not trusted" 로 거부한다 (12-13 실측).

다른 세션에서 질문을 맡길 때는 `origin: "api"` 를 주면 화면 목록에 표시된다. 답은 `GET /api/threads/{id}` 로 읽는다.

메시지(답) 한 개: `{id, role, text, status, cost_usd, error, created_at, tools: [{id, name, brief, at, end, error}], first_at, ended_at}` —
`tools` 는 답하는 동안 쓴 도구(쓰는 중이면 `end: null`, 200개까지), `first_at` 첫 글자 시각, `ended_at` 끝난 시각. 옛 DB 는 열 때 열을 더한다 (옛 메시지는 `[]`·`null`).
SSE `tool` = `{thread_id, message_id, tool}` — 도구를 부를 때(`brief` 빈 값 → 인자가 오면 채움)와 끝날 때. 실행기 이벤트는 `delta`·`tool {id,name,brief}`·`tool_end {id,error}`·`done`·`error`.
진짜 Claude 는 `stream-json` 의 `content_block_start`(tool_use) → `assistant` 의 tool_use(인자 전체) → `user` 의 tool_result 순으로 온다 (12-12 실측).

## 구조
- `backends.py` — `ChatBackend` Protocol 뒤의 실행기: `ClaudeBackend`(질문마다 `claude -p … --output-format stream-json --include-partial-messages`),
  `LocalBackend`(vLLM 스트리밍, `enable_thinking: false`, 8,192 토큰을 넘으면 앞 대화를 빼고 `message.note` 에 표시), `FakeBackend`.
- `service.py` — 상태의 유일한 주인. 질문마다 스레드 하나가 실행을 끝까지 돌린다 (화면이 끊겨도 계속). 이벤트는 구독자마다 큐.
  재시작하면 답하던 메시지는 `error: 서버 재시작으로 중단`, 대화는 `idle` — Claude 세션 id 가 있으면 이어 묻기 가능.
- `app.py` — `create_app(data_dir, *, backends=None, sessions=None, tasks_dir=None, projects_dir=None, agents=None, summarizers=None, session_files=None, …) -> FastAPI`.
  `agents` 를 안 주면 세션 파일(`session_files.default_files()`) + `claude agents` 드문 보충, `agents` 만 주면(가짜 묶음·시험) 그것이 목록.
  서비스 함수를 그대로 내보낸다. `guard.py` — 모든 요청 앞의 Host·Origin·Content-Type 검사 (WebSocket 은 Origin 필수).
- `term.py` — 터미널 칸: 토큰·id/이름 검사·PTY(`openpty` + 새 세션 리더가 PTY 를 제어 터미널로 → 창 크기가 SIGWINCH 로 감)·동시 상한·새 세션 띄우기.
  `fake_term.py` — 가짜 claude. `taskfile.add_session_line` — 새 세션 줄 쓰기 (읽고 바로 임시 파일 + 교체).
- `session_files.py` — 살아 있는 세션 목록을 세션 파일에서 (`SessionFiles` → `SessionScan`, agents 와 같은 모양의 줄). `backends.list_claude_sessions` 도 이것을 쓴다.
- `taskfile.py` (task 파일) · `records.py` (jsonl 한 줄 → 쓸 것, 순수 함수) · `monitor.py` (꼬리 읽기·task 연결·나무·사건, 바뀐 것만 SSE) ·
  `summarizer.py` (Haiku·로컬·가짜 요약기 + 일정·상한) · `fake_monitor.py` (가짜 묶음·재생기, `python -m ask_panel.fake_monitor <폴더>`).

### Claude 질문 세션의 울타리
- 도구는 `--tools Read,Grep,Glob,WebSearch,WebFetch` + `--strict-mcp-config` 로 이 다섯만 싣는다. 읽기·찾기는 `(<cwd>/**)` 로 묶고
  `~/.config/**` 는 명시 거부 (경로 없는 Read·Grep 은 디스크 전체를 허용한다 — `REF/AGENT_PRODUCT.md`).
- 자식 프로세스에 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` — 이걸 빼면 질문 세션이 사용자 자동 메모리에 쓴다
  (시험 질문 "내 이름은 ○○"이 `MEMORY.md` 에 들어감, 2026-12-12 실측 — 지우고 막음).
- `--setting-sources project,local` — 사용자 설정(`~/.claude/settings.json`)의 훅·값을 안 물려받는다 (답마다 토스트·소리 훅의 PowerShell 이 돌았다).
  물려받던 값은 `--model opus --effort low` 로 고정 (`backends.QUESTION_MODEL`·`QUESTION_EFFORT`, 12-13 사용자 설정값). 프로젝트 `CLAUDE.md` 는 그대로 실린다 (소통용 12-13 측정).
- 첫 턴은 `--session-id <새 uuid>` (full 이면 `--resume <fork_from> --fork-session`), 이후는 `system/init` 에서 받은 세션 id 로 `--resume`.

## 시험
```bash
python -m pytest -q     # 67개, 약 190초 (12-13 측정)
python tools/browser_check.py   # 실제 Chromium, 170개
```
요약 묶음 시험(`tests/test_summary_batch.py`, 9개)은 claude 대신 stream-json 을 말하는 가짜 실행 파일: 프로세스 하나에 요청 여럿 / 20요청마다·쌓인 입력이 상한을 넘으면 다시 띄움 /
죽음·멈춤·is_error → 30초·2분 뒤 다시, 3번째 잠금·이유 / 성공하면 실패 횟수 0 / 키 빠짐·영어·통째 실패 → 그 노드만 버림·다음 차례·두 번이면 쉼 /
15개 상한·최근 것 먼저 / 요약기 바꿈·화면 없음 10분 → 프로세스 내림 / 수동 요약은 바로·한 번만. 세션 파일 시험에 state.json 끝 까닭·intent 와
task 폴더 5초 간격(10분 = 120번, 간격을 0으로 되돌린 판에서 600번으로 실패 — 헛통과 아님, 12-13).
터미널 묶음 시험(`tests/test_terminal_sessions.py`, 4개): skill-craft args 의 낱말·소통용의 호출·bg 세션의 호출·background 세션은 묶음 아님 / 호출 전 서브에이전트 안 나옴 /
같은 요청 2회 / task 파일을 쓰면 그쪽으로 옮겨 감·지우면 돌아옴 / 덜 쓴 줄·파일 잘림·늘어난 끝만 읽음 / 새 호출 → 묶음 둘(앞 묶음 시각은 다음 호출까지) / 붙기·새 세션 거부 / 재시작.
browser_check 터미널 묶음 절(14개): 개요 카드·끝남 줄의 '터미널' 표 / 총보 단(호출 뒤 것만) / 머리 '보기만'·'새 세션' 없음 / 모델·effort·끝 보고 / 못 붙는 까닭 / 390.
이름표 시험(`tests/test_task_label.py`, 4개): 제목 앞부분 대신 쓰기·다듬기(프로젝트 이름·괄호·머리 떼기) / 화면 없을 때 안 부름 · task 마다 한 번 · 같은 제목은 다시 안 부름 ·
제목 바뀜·새 task 만 다시 · SSE 로 감 · 비용이 요약 상한에 들어감 · 재시작 뒤 SQLite 에서 / 끔 · 상한에서 멈춤(못 만든 것은 제목 앞부분) / 영어 답 버림·다시 안 부름 · 실패 뒤 간격.
헛통과 아님: 같은 제목 다시 부르기·제목 앞부분 없음·이름표 비용을 상한에서 뺌·영어 답 그대로 쓰기 — 넷을 하나씩 끈 판에서 각각 실패 (12-13).
browser_check 이름표 절(12개): 요약기가 채움 / 목록·개요·머리의 이름표·작은 줄임 이름 / 찾기 셋 / label 빈 경우 / 둘 다 긴 이름 안 잘림 / 세션 접두어 떼기·사건 줄 / 390 머리 단추.
터미널 칸 시험(`tests/test_term.py`, 5개)은 실제 uvicorn + 실제 PTY, claude 만 가짜(`fake_term`): 위 보안 시험 전부 / 키 입력·한글·바이너리 입력·
창 크기(범위 밖은 자름)·깨진 제어 글 무시·`/exit` 코드 / 같은 세션 두 번·상한 4·5번째 429 / 소켓 끊기 → PTY 정리 / 총보에 없는 id 403 /
서버 종료 때 열린 터미널 정리(프로세스가 남지 않음) / 새 세션: 이름 400·없는 task·`../` 404·이미 쓰는 이름 409·같은 요청 2회 409, task 파일 줄 → 총보에 단 →
그 id 로 붙음 / claude 없음 503. 보안 시험이 헛통과가 아닌지: 토큰 검사·WS Origin 검사·id 형식 검사를 하나씩 끈 판에서 시험이 각각 실패함 (12-12).
browser_check 터미널 절: 단 머리 → 붙음·id 일치·'입력이 바로 들어감' 줄·장치 막대 / 키 입력 / 한글 IME 조합(CDP `imeSetComposition`, 한 번씩만) /
슬래시 명령 / 창 크기 → PTY / 잠긴 단은 까닭만 / 다른 출처 페이지 거부 / 닫기·새로고침 → 서버 attach 0 / 새 세션 이름 검사·띄우고 붙음·총보에 단 / 390 넘침 없음.
새 작업 시험(`tests/test_new_work.py`): 토큰 없음 403 / `-` 로 시작하는 첫 지시·4001자·모르는 모델·모드·빈칸 이름 400 / 작업 세션·옛 소통용 이름 409 — 거부한 요청은 claude 를 안 부름 /
자동 이름 / 받은 인자 그대로(`--model haiku --permission-mode auto <지시>`) / 시작 중에 보임·task 없이 붙음 / 이름이 바뀐 뒤 지금 이름으로·띄운 이름으로 task 를 적어도 옮겨 감 /
재시작 뒤 남음·붙음 / 빼기·빼기 2회 404·옮겨 간 것 못 뺌·뺀 것은 재시작 뒤에도 빠짐. 헛통과 아님: id 로 찾기·옮기기·시작 중 붙기를 하나씩 끈 판에서 각각 실패 (12-13).
browser_check 새 작업 절(16개): 질문 화면에서 눌러도 폼·포커스 / Esc / 화면 검사 / Ctrl+Enter 로 띄우고 붙음 / 시작 중·붙은 줄 / 끊기 / 새로고침 뒤 다시 붙기 / 390 서랍 / task 파일 → 진행 중 '준비 중' /
옮겨 간 소통용 단에 붙음 / 자동 이름 / × 빼기·포커스.
모니터 시험(`tests/test_monitor.py`, 11개)은 가짜 묶음 + 실제 uvicorn. 가짜는 agents 목록·요약 모델(가짜 `claude` 실행 파일 포함)뿐:
나무·사건·중복 제거·task 밖 세션 제외 / SSE 실시간(메시지·서브에이전트 시작·끝·상태 바뀜·도구 시각이 자람) / 덜 쓴 줄·파일 잘림·task 파일 추가·삭제 /
빈 폴더 / agents 실패 / 재시작(요약·소통용 기억) / 화면 없을 때 요약 안 함·묶음 하나·묶음 간격·상한·끔·로컬 꺼짐·실패 502·잘못된 값 /
보안(나쁜 Host·Origin·null·cross-site·text/plain·form POST·SSE 403, Origin 없는 클라이언트·같은 출처·localhost 허용) /
동시 요청(4×25, 화면·요약기·재생기 같이 돎) + **DB execute 가 전부 lock 안인지 구문 검사** (SQLite 연결 하나를 API·실행 스레드·모니터·요약기가 같이 써서,
lock 밖 읽기 하나가 동시 요청에서 500·방금 만든 대화 404 를 냈다 — 12-12 askp2-ui 재현. 동시 요청 시험만으로는 고치기 전 모양을 못 잡아서 구문 검사를 둠).
기존 질문 시험은 모니터가 진짜 기록을 읽지 않게 빈 폴더를 가리킨다 (conftest `ASKP_TASKS_DIR`·`ASKP_PROJECTS_DIR`).
**시험은 진짜 `claude` 를 실행하지 않는다** (conftest `no_real_claude`, 12-13): PATH 맨 앞에 막이 `claude`(받은 인자 기록, `--version`·`agents --json` 만 답함)를 둔다.
가짜 모드가 아닌 `create_app` 은 켤 때 `claude --version`(cli_version)을 부르므로 막이가 없으면 전체 시험 한 번에 진짜 claude 가 45번 돌았다. 끝에 "시험 막이 claude 호출: N회" 를 찍는다.
자기 가짜 claude 가 필요한 시험(fake_claude 등)은 그 뒤에 PATH 앞에 다시 끼우니 그쪽이 이긴다.
세션 파일 시험(`tests/test_session_files.py`, 6개): 진짜 /proc 로 살아 있음(이 시험·자식 sleep 의 pid) / 죽은 pid·pid 재사용(procStart 다름)·옛 형식·같은 세션 id 두 파일·
상태 파일 없는 bg·다른 pid 공간·깨진 JSON(한 번은 봐줌, 두 번이면 문제)·필수 칸 없음·폴더 없음 / **모의 시계 10분 호출 횟수**: 화면+bg 10회, poke 를 매 초 불러도 10회,
bg 없음 0회, 화면 없음 0회, 형식이 깨짐 10회 + 알림 / 켤 때 화면 없이 형식이 깨짐 → 가짜 상태 사건 없음 / API: 화면이 열려도 bg 없으면 0회, 깨지면 health 알림.
헛통과 아님: 화면 조건·60초 간격·가짜 상태 사건 고침을 하나씩 끈 판에서 각각 실패 (12-13).
실제 uvicorn 을 띄워 HTTP·SSE 로 부른다. 가짜는 모델뿐: `FakeBackend`, PATH 앞의 가짜 `claude` 실행 파일(받은 인자 기록·자식 프로세스),
가짜 vLLM 서버. 질문 3개 동시(끝난 순서로 done) · 같은 질문 2회 · 답하는 중 이어 묻기 409 · 취소(자식 프로세스까지) · 재시작 후 이어 묻기 ·
실행기 꺼짐 · SSE 가 열린 채 Ctrl+C(4초 안에 종료) · 늦게 붙은 SSE 의 snapshot(겹침·빠짐 없음) · 빈·잘못된 요청 · 맥락 3단계 · 로컬 컨텍스트 줄이기·400 재시도 ·
도구 진행(가짜 claude 가 stream-json 도구 줄을 냄: 늦게 붙은 SSE·중간 GET 에 쓰는 중 도구, 끝 시각·첫 글자 시각·ended_at, 도구 없는 답은 `[]`) · 옛 DB 에 열 더하기.

### 실측 (2026-12-12, Claude Code 2.1.345)
| 무엇 | 결과 |
|---|---|
| 진짜 Claude 3개 동시 (도구 제한 전) | 0.6초 안에 셋 다 던짐, 첫 글 3.3~8.9초, 끝난 순서 = 짧은 답 먼저. 질문당 $0.26~0.35 |
| 도구 5개 + MCP 끔 + 자동 메모리 끔 | 질문당 $0.088 / 이어 묻기 $0.110, 앞 답 기억, 메모리 폴더 변화 없음 |
| 로컬 Qwen (vLLM 켬) | 2개 동시 2.7초·11.3초, 이어 묻기가 앞 대화 기억, 취소 → cancelled |
| 로컬 Qwen (vLLM 꺼짐) | 서버 뜸, health `ok:false` + 켜는 법, 질문 409 |
| 모니터 진짜 기록 (askp2 자체, CLI 2.1.346) | task 2개, askp2 = 소통용 + 작업 세션 2개 모두 working, 세션끼리 메시지 6건·띄움 2건, unknown_lines 0 |
| Haiku 요약 (진짜) | 자동(SSE 연결 200초) 4건 $0.0025 → 2건이 40자 넘어 프롬프트에 형식·예시 추가 → 수동 3건 각 1.9~2.0초·26~44자·$0.0003~0.0010 |
| 로컬 요약기 (vLLM 꺼짐) | `PUT kind=local` 409 + 켜는 법, off/haiku 전환 200 |
