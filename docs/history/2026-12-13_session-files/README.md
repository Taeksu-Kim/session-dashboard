# 2026-12-13 세션 목록을 `claude agents` 대신 세션 파일에서 — C: 끊김 유력 원인 줄이기

task: `side_projects/tasks/askpanel-session-files.md` · 캡처는 모두 가짜 묶음(`fake_monitor.build`) — 진짜 세션 이름·기록 없음.

## 왜
C:(`/mnt/c`)가 붙은 지 4~49분 안에 EIO 로 끊기고, 그때부터 모든 Claude 세션이 "Unable to read managed policy settings" 로 멈췄다.
소통용 세션이 strace 로 잰 `claude agents --json` 1회: 정책 확인으로 `/mnt/c/Windows/System32/reg.exe` 2회 + PATH 의 Windows 폴더를 뒤지느라 /mnt/c 접근 212회.
ask_panel 모니터가 이걸 3초마다(`AGENTS_EVERY = 3.0`) 실행해 1시간에 reg.exe 약 2,400회 (소통용 측정, 인용).

사용자 말: "저걸 안건드리게하는 다른ㄴ 방식 없나" / "저렇게해도 딱히 문제는 없어?" / "더 좋은 방법없나 검토" / "해봐"

## 흐름
| 단계 | 한 일 | 캡처 | 반응·결과 |
|---|---|---|---|
| 1 | 세션 파일 칸 확인: `~/.claude/sessions/<pid>.json`(pid·sessionId·procStart·kind·name·status, bg 는 jobId), bg 상태는 `~/.claude/jobs/<jobId>/state.json` 의 `state` | — | 파일 105개 중 살아 있는 것 3개 (죽은 세션 파일이 남음) |
| 2 | `session_files.py`: `/proc/<pid>` 시작 시각 = `procStart` 로 살아 있음 판정, agents 와 같은 모양의 줄로 바꿔 넘김 | — | 한 번 읽기 0.0012초 (12-13 측정) |
| 3 | 모니터: 목록은 매 tick 파일에서, `claude agents` 는 보충 — 화면 + bg 세션 + 60초에 1번 이하. 형식이 깨지면 agents 로 넘어가고 알림 한 줄 | `1-files-ok-*` | 화면 열고 22초 동안 agents(가짜) 1회 |
| 4 | 같은 시점 대조 35회 (아래) | — | status 만 다름 → 고침 |
| 5 | 형식 깨짐 화면 캡처에서 **가짜 상태 사건** 발견 | `2-files-broken-task-1440.png` | 사건 목록에 "상태 — 정리됨 → 막힘", "정리됨 → 일하는 중" |
| 6 | 고침: 넘어간 뒤 agents 를 한 번도 못 불렀으면 목록을 "모름"으로 두고 상태를 건드리지 않음 | `3-files-broken-fixed-task-1440.png` | 가짜 상태 사건 없음 |
| 7 | 재확인 중 C: 끊김 → 대조 멈춤, [막힘] | — | 아래 "C: 끊김" |
| 8 | 시험이 진짜 `claude --version` 을 부르던 것 발견 → 막이 | — | 전체 시험 진짜 claude 45회 → 0회 |

## 같은 시점 대조 (2026-12-13 08:47:07~08:51:35, 진짜 기록)
재현: 매번 파일 방식 목록 → `claude agents --json` → 파일 방식 목록을 연달아 뽑아(앞·뒤 둘 다와 다를 때만 진짜 차이로 셈) 8초 간격 35회.
각 호출 전에 `/mnt/c` 를 먼저 보고 끊겼으면 멈춤. 스크립트는 작업 scratchpad 에만 (진짜 이름이 담겨서 저장소에 안 넣음).

| 칸 | 비교한 행 | 다른 행 |
|---|---|---|
| 살아 있는 목록 (agents 에만 / 파일에만) | 105 | 0 / 0 |
| name · kind · state · id · cwd · startedAt · pid | 105 | 0 |
| status | 105 | **35** — 파일 `shell` ↔ agents `busy` (셸 명령을 돌리는 중인 대화 세션) |

- 고침: `session_files.STATUS = {"shell": "busy"}`. 화면 판정(`agent_state`)은 원래도 `idle` 이 아니면 일하는 중이라 결과는 같았지만 모양을 맞춤.
  고친 뒤 재확인 1회: 차이 0.
- `claude agents` 1회 걸린 시간 중앙값 0.086초.
- **한계**: 그동안 살아 있던 세션은 3개(대화형 2·bg 1)뿐이라 bg 의 `blocked`·`done`, 세션이 켜지고 꺼지는 순간은 대조에 안 들어갔다.
  `state` 는 같은 상태 파일에서 오는 값이라 같을 것으로 추정 (확인 안 함). 그래서 화면이 있고 bg 가 있을 때는 60초 보충을 남겼다.

## C: 끊김 (08:52:17)
고친 뒤 3회 재확인 중 1회째(08:52:12) 직후 `/mnt/c` 가 `Input/output error`. 대조를 멈추고 소통용에 [막힘].
이 작업의 진짜 `claude` 실행: `agents` 37회(모양 보기 1 + 대조 35 + 재확인 1). 대조 35회(8초 간격, 4분 반) 동안은 C: 가 멀쩡했다.
**정정**: 같은 무렵 `claude --version` 도 약 48회 돌았다. 가짜 모드가 아닌 `create_app` 은 켤 때 `cli_version()` 을 부르는데, 첫 전체 시험(약 08:50:23~08:52:47,
끊김 시각을 덮음)이 45회, 캡처 스크립트 2회, 단독 시험 1회. `--version` 도 reg.exe 를 띄우는지는 확인 안 함. 원인 판단은 소통용이 따로 한다.

## 진짜 `claude` 를 부르던 곳과 막은 방식
| 곳 | 언제 | 바꾼 것 |
|---|---|---|
| `monitor.claude_agents` (모니터) | 3초마다 | 세션 파일로 바꿈. agents 는 화면 + bg + 60초에 1번 이하 (형식이 깨지면 같은 간격으로 넘어감) |
| `monitor.poke` (터미널 칸이 새 세션을 띄운 직후) | 띄울 때마다 agents 즉시 | 파일 방식에선 agents 게이트를 건드리지 않음 (파일은 매 tick 읽으니까) |
| `backends.list_claude_sessions` (`GET /api/sessions`, 가지 칠 세션 고르기) | 고르기 칸을 열 때마다 | 세션 파일 먼저, 못 읽을 때만 agents |
| `app.cli_version` (`claude --version`) | 서버 켤 때 1회 | 그대로 (반복 아님). **시험에서는** 막이 claude 로 (아래) |
| 요약기 `HaikuSummarizer` (`claude -p --model haiku`) | 화면 + 새 활동 + 노드당 120초 + 시간당 $0.50 | 안 바꿈. 진짜 DB 실측 최대 72회/시(12-13 00시: 요약 56 + 이름표 16) — agents 의 1/33 |
| `term.py` (`claude attach`·`claude --bg`), 질문 실행기(`claude -p`) | 사람이 누를 때만 | 그대로 |
| 시험 전체 | 비-가짜 `create_app` 마다 `claude --version` | `tests/conftest.py` `no_real_claude`: PATH 맨 앞 막이 claude (인자 기록, 끝에 "시험 막이 claude 호출: N회"). 확인할 때는 진짜 claude 가 있는 `~/.local/bin` 도 PATH 에서 빼고 돌림 |

## 고치기 전후 (이번 세션 측정, 모의 시계는 `tests/test_session_files.py`)
| | 전 | 후 |
|---|---|---|
| 모니터의 `claude agents` 실행 (10분, 화면 열림 + bg 있음) | 200회 (3초마다) | 10회 |
| 화면 없음 또는 bg 없음 | 200회 | 0회 |
| 터미널 칸에서 새 세션을 띄움 | 띄울 때마다 +1 | +0 (poke 를 매 초 불러도 10분 10회) |
| 전체 시험 1회의 진짜 claude | 45회 (`--version`) | 0회 (막이 호출 45회) |
| 목록 한 번 만드는 시간 | 약 0.09초 (agents) | 0.0012초 (파일) |

## 남은 문제
- 형식이 깨진 채 서버가 켜지면 화면 머리의 경고가 "세션 목록 아직 없음"으로 남아 있을 수 있다 (`3-files-broken-fixed-task-1440.png`). 경고는 머리를 다시 그릴 때만 바뀌는 기존 동작이라
  개요로 갔다 오면 바뀐 알림이 보인다 (`3-files-broken-fixed-overview-1440.png`). 안 고침.
- bg `blocked`·`done` 은 대조에서 못 봤다 (위 한계).
- 세션 파일 형식은 Claude Code 내부 형식이라 바뀔 수 있다 — 바뀌면 필수 칸 검사에 걸려 agents(60초)로 넘어가고 화면에 한 줄.

## 확인
- `pytest tests` 57개 통과 (막이 claude, 진짜 claude 를 PATH 에서 뺀 채) · `tests/test_session_files.py` 6개.
- 헛통과 점검: 화면 조건·60초 간격·가짜 상태 사건 고침을 하나씩 끈 판에서 시험이 각각 실패. 처음엔 가짜 상태 사건 시험이 고침을 꺼도 통과했다 —
  시험에 기록 파일이 없어 목록에 없는 세션이 다른 노드(`n:<이름>`)로 갈라졌기 때문. 기록 파일을 두고 다시 확인.
- `tools/browser_check.py` (가짜 모드·임시 포트) 166/166 PASS, 막이 claude 호출 0회. 캡처 두 상태 모두 콘솔 오류 0건.
