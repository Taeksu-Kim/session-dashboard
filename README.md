# session_dashboard — 세션 대시보드

여러 Claude Code 세션이 동시에 일할 때, 사람이 할 일은 대부분 세 가지다. 세션이 묻는 것에 답하기, 프로젝트마다 지금 어디까지 왔는지 보기,
필요할 때 그 세션에 바로 들어가기. 이 저장소는 그 셋을 한 화면에 모은 로컬 대시보드다 (127.0.0.1 전용, 옛 이름 `ask_panel`).

![첫 화면 — 세션이 묻는 것이 카드로](docs/history/2026-12-19_bundle/5-card-background.png)

## 무엇을 하나
- **카드 대기열**: 세션이 글 끝에 붙인 `[정할 것]`·`[진행함]`·`[알림]` 블록(아래 "약속")을 읽어 카드로 올린다. 선택지를 고르거나, 다른 안을
  적거나, 되묻거나, 사람이 맡은 일이면 "했음 / 안 함 + 사유"로 답한다. 답은 그 세션 입력 칸에 그대로 들어간다. 한 세션이 여럿 물었으면
  다 답한 뒤 한 글로 보낸다.
- **프로젝트 화면**: 프로젝트(묶음)마다 관리 세션 · 작업 세션 · 서브에이전트, 지금 하는 일, 세션끼리 주고받은 것, task 파일의 정책·체크리스트·예약.
  관리 세션에 바로 말하기 칸이 있다 (일하는 중이어도 들어가고, 앞서 낸 `[정할 것]` 카드는 세션이 새 블록을 쓸 때까지 남는다).
- **터미널 칸**: 오른쪽 칸에 그 세션의 진짜 Claude Code 화면(`claude attach <id>`)을 연다 — 보기 전용이 아니다. `T` 는 프로젝트 관리 세션,
  `Shift+T` 는 지금 카드의 세션.
- **예약 실행기**: 관리 세션이 "내일 09:10에 깨워 줘", "이 명령이 성공하면 깨워 줘"를 task 파일 `## 예약` 줄로 걸면, 서버가 60초마다 셸로만
  확인해 그 시각·조건에 세션을 깨운다 (기다리는 동안 토큰을 쓰지 않는다).
- **관리 세션 넘기기**: 관리 세션 맥락이 커지면 `python -m session_dashboard handoff` 로 새 관리 세션을 띄우고 task 파일에 인계를 남긴다.
- **질문 칸**: 질문 여러 개를 기다리지 않고 던지고(질문마다 `claude -p` 하나 또는 로컬 LLM), 먼저 끝난 답부터 본다.

세션 기록은 Claude Code 가 남기는 파일(`~/.claude/projects/**/*.jsonl`, `~/.claude/sessions`, `~/.claude/jobs`)을 코드로 읽는다.
LLM 은 세션 한 줄 요약(Haiku, 끌 수 있음)에만 쓴다.

## 약속 — 세션과 화면 사이
화면은 세션의 글과 task 파일만 읽는다. 세션이 지킬 형식은 둘이다 (자세히는 [multi-session 스킬](https://github.com/Taeksu-Kim/claude-skills/tree/main/.claude/skills/multi-session)의
[`protocol.md`](https://github.com/Taeksu-Kim/claude-skills/blob/main/.claude/skills/multi-session/protocol.md) — 관리 세션 절차(`manage.md`)도 그 스킬에 있다):
1. **글 끝 블록** — 사람이 정하거나 해 줘야 할 것이 남으면 글 맨 끝에 한 줄에 하나:
   ```
   [정할 것] <무엇을 정하나> | (a) … (b) … | 추천 (a) | 왜: <한 줄> 고르면: (a) <그러면 무엇이 일어나나> / (b) <…>
   [진행함] <무엇을 어떻게 했나> | 되돌리면: <다른 쪽>
   [알림] <사람이 알아야 할 결과·위험 한 줄>
   ```
   블록은 그때까지 열린 것 전부다 — 화면은 마지막 글의 블록만 보고, 빠진 것은 끝난 것으로 본다. 이 규칙은 모든 세션이 지켜야 해서
   작업 공간의 `CLAUDE.md` 에 옮겨 둔다 (`protocol.md` §1을 그대로).
2. **task 파일** (`<작업 공간>/tasks/<이름>.md`) — 머리에 `관리: <관리 세션 이름> (id <bg id>)` 와 `묶음: <프로젝트 이름>`,
   본문에 `## 정책`·`## 체크리스트`·`## 세션`·`## 예약`·`## 상태`. 관리 세션은 이름이 아니라 id 로 알아본다 — 이름은 프로젝트끼리 겹치고,
   bg 세션 프로세스는 턴이 끝나면 내려가기 때문이다. job 기록이 남아 있으면 끝난 관리 세션도 목록에 '잠든 세션'으로 두고, 붙거나 글을 넣으면 다시 뜬다.

## Claude Code에 맡기기
새 PC에서 Claude Code를 켜고 아래를 붙여 넣으면 다음 절("처음 설정")을 순서대로 한다.

````
세션 대시보드와 multi-session 스킬을 이 PC에 세팅해 줘.

- 작업 공간: <세션을 띄울 프로젝트 폴더들의 부모 폴더, 예: ~/work>
- 대시보드: https://github.com/Taeksu-Kim/session-dashboard
- 스킬: https://github.com/Taeksu-Kim/claude-skills (.claude/skills/multi-session)

대시보드 README의 "처음 설정" 절을 먼저 읽고 그 순서대로 해:
1. 작업 공간 바로 아래에 대시보드를 clone한다. 스킬 레포는 다른 곳에 clone하고, multi-session 폴더만
   ~/.claude/skills/ 로 복사한다.
2. 스킬의 protocol.md §1(글 끝 블록 규칙)을 작업 공간 CLAUDE.md에 옮긴다. 파일이 이미 있으면 덧붙인다.
3. ~/.claude/multi-session.local.md 에 "- task 폴더: <작업 공간>/tasks/" 줄을 넣는다.
   파이썬 경로와 이 PC 자원(RAM·GPU)도 적는다.
4. 가상환경을 만들어 `pip install -e .`
5. 먼저 ASKP_FAKE=1 로 띄워 http://127.0.0.1:8778 이 열리는지 확인한 뒤 끈다.
   그다음 진짜 모드로 띄워 /api/health 결과를 보여 준다.
6. 스킬 README의 "multi-session 쓸 때" 절대로, model·effort 없이 서브에이전트를 띄우면 막는 훅을
   ~/.claude/settings.json 에 넣는다. 기존 설정은 그대로 둔다.
7. 상시 실행을 원하면 README의 systemd 예시대로 사용자 서비스를 만든다 — 이건 만들기 전에 나에게 묻는다.

끝나면 무엇을 어디에 했는지, 안 된 것과 그 이유를 표로 알려 줘.
````

세팅 뒤에는 작업 공간에서 Claude Code를 켜고 `관리 세션으로 진행해: <맡길 일>` — 관리 세션이 정책 인터뷰를 하고 task 파일을 만들면
화면에 그 프로젝트가 뜨고, 세션이 묻는 것이 카드로 올라온다. 화면은 그 PC 안에서만 열린다(127.0.0.1) — 다른 기기에서는 SSH 터널.

## 처음 설정 — 다른 PC에서
필요한 것: Linux·macOS·WSL, Python 3.11+, 로그인된 Claude Code (백그라운드 세션 — `claude agents --json` 이 돌아야 한다).
1. 받기 — 대시보드는 **작업 공간**(세션을 띄울 프로젝트 폴더들의 부모, Claude Code 가 믿는 폴더) 바로 아래에 두면 기본값이 맞는다.
   ```bash
   cd <작업 공간>
   git clone https://github.com/Taeksu-Kim/session-dashboard.git
   git clone https://github.com/Taeksu-Kim/claude-skills.git /tmp/claude-skills
   cp -r /tmp/claude-skills/.claude/skills/multi-session ~/.claude/skills/     # 관리 세션 절차
   ```
2. 글 끝 블록 규칙을 작업 공간 `CLAUDE.md` 에 옮긴다 — 스킬의 `protocol.md` §1. 이게 없으면 세션이 묻는 것이 카드로 안 올라온다.
3. task 폴더를 하나로 맞춘다. 대시보드는 `<작업 공간>/tasks/` 를 읽고, 스킬은 따로 정하지 않으면 `~/.claude/multi-session-tasks/` 에 쓴다 —
   그대로면 화면에 프로젝트가 안 보인다. `~/.claude/multi-session.local.md` 에 한 줄:
   ```
   - task 폴더: <작업 공간>/tasks/   (git 저장소 밖이어야 한다)
   ```
   (반대로 대시보드를 `ASKP_TASKS_DIR=~/.claude/multi-session-tasks` 로 띄워도 된다.)
4. `cd session-dashboard && pip install -e . && python -m session_dashboard serve` → http://127.0.0.1:8778 .
   처음엔 `ASKP_FAKE=1` 로 가짜 데이터 화면을 둘러봐도 된다. Claude Code 에서 "관리 세션으로 진행해"라고 하면 task 파일이 생기고 화면에 뜬다.

| 환경 변수 | 뜻 |
|---|---|
| `SESSION_DASHBOARD_WORKSPACE` | 작업 공간 (기본: 이 저장소의 상위 폴더) |
| `ASKP_TASKS_DIR` | task 폴더 (기본 `<작업 공간>/tasks`) |
| `ASKP_LLM_URL` · `ASKP_LLM_MODEL` | 질문 칸의 로컬 LLM (OpenAI 호환, 기본 `http://<이 머신 IP>:8002/v1`). 없으면 그 선택지만 잠긴다 |
| `ASKP_FAKE=1` | 가짜 세션·기록 (화면 개발·캡처용) |

## 띄우기
```bash
pip install -e .                      # fastapi · uvicorn · httpx · websockets
python -m session_dashboard serve     # http://127.0.0.1:8778
#   --data-dir ~/.local/share/ask_panel (기본, 옛 이름 그대로)  --port 8778
ASKP_FAKE=1 python -m session_dashboard serve --port 8793 --data-dir /tmp/sd-fake   # 가짜 세션·task 기록 (화면 개발·캡처용)
```
- **작업 공간**: task 파일 폴더(`tasks/`)와 새 세션을 띄울 폴더. 기본은 이 저장소의 상위 폴더 — `SESSION_DASHBOARD_WORKSPACE` 로 바꾼다.
  새 세션을 띄울 폴더는 Claude Code 가 믿는 폴더여야 한다.
- `claude` 가 없거나 로컬 LLM 이 꺼져 있어도 서버는 뜬다. 그 기능만 잠기고 `GET /api/health` 가 이유와 켜는 법을 준다.
- 상시 실행(예약 실행기가 돌게): systemd 사용자 서비스 예 —
  ```ini
  [Service]
  WorkingDirectory=<이 저장소>
  Environment=PATH=<claude·node 가 있는 폴더들>:/usr/bin:/bin
  ExecStart=<파이썬> -m session_dashboard serve
  Restart=on-failure
  ```
  서비스는 로그인 셸의 PATH 를 받지 않는다 — `claude`(터미널 칸·넘기기)와 훅이 부르는 `node` 경로를 넣는다.

## 명령
```bash
python -m session_dashboard handoff --task <task 파일> [--check] [--waiting]   # 관리 세션 넘기기 (--check: 넘길 때인지만)
python -m session_dashboard schedule add --task <task 파일> --at "12-21 09:10" --say "<깨어나 할 일>"
python -m session_dashboard schedule add --task <task 파일> --when '<성공하면 깨울 셸 명령>' --every 30m
python -m session_dashboard schedule list | cancel <id>
```

## 보안 — 127.0.0.1 에서만, 다른 웹페이지도 못 부름
- 127.0.0.1 에만 묶는다. 그래도 브라우저는 다른 페이지 대신 요청을 보낼 수 있어서(사전 확인 없는 POST·DNS 재바인딩) 모든 요청 앞에
  `local_guard.LocalOnly` 가 있다: Host 가 `127.0.0.1|localhost|[::1]:<포트>` 가 아니면 403 · Origin 이 있으면 같은 출처만 ·
  `Sec-Fetch-Site: cross-site` 403 · 상태를 바꾸는 요청은 `Content-Type: application/json` 만.
- **터미널 칸(WebSocket)은 세 겹**: Origin 필수 / 서버 시작 때 만든 무작위 토큰(화면 HTML 에만 실림) / 대상이 task 파일에 있는 bg 세션 id.
  PTY 로 띄우는 명령은 `claude attach <id>` 와 `claude --bg -n <이름>` 뿐(셸 없이 인자 리스트로).
- 질문 칸의 `claude -p` 는 읽기 도구 다섯(`Read,Grep,Glob,WebSearch,WebFetch`)만 싣고, 사용자 훅·자동 메모리를 물려받지 않는다.
- **올리지 말 것**: task 파일, 데이터 폴더(세션 요약이 들어 있음), 진짜 기록으로 찍은 캡처. 이 저장소의 캡처는 모두 `ASKP_FAKE=1` 가짜 데이터다.

## 구조
| 파일 | 하는 일 |
|---|---|
| `monitor.py` | 세션 기록 꼬리 읽기 · task 파일과 세션 잇기 · 카드(`waiting`) · 프로젝트 판(`/api/hub`) — 상태의 주인 |
| `session_files.py` | 살아 있는 세션(`~/.claude/sessions`)과 bg job(`~/.claude/jobs`) — 잠든 세션 줄 포함 |
| `items.py` · `usage.py` | 글 끝 블록 읽기 · 세션마다 마지막 사람 말 뒤의 글·맥락 크기 |
| `taskfile.py` | task 파일 읽기 (관리 세션 id · 정책 · 체크리스트 · 세션 줄) |
| `term.py` | 터미널 칸 PTY · 세션에 입력 넣기(답·말하기) · 새 bg 세션 |
| `terminal.py` · `records.py` | 터미널에서 연 세션이 multi-session 스킬을 부른 자리 찾기 · 기록 한 줄 → 쓸 것 |
| `schedule.py` · `handoff.py` | 예약 실행기 · 관리 세션 넘기기 |
| `service.py` · `backends.py` | 질문 칸 (Claude · 로컬 LLM · 가짜 실행기) |
| `summarizer.py` | 세션 한 줄 요약 (Haiku · 로컬 · 끔, 시간당 상한) |
| `app.py` · `static/index.html` | API · 화면 한 장 |
| `where.py` | 작업 공간·파이썬 위치 (이 컴퓨터 경로를 코드에 박지 않는다) |

## 시험
```bash
python -m pytest -q              # 104개, 약 5분 (2026-12-20 측정). 진짜 claude 는 실행하지 않는다 (PATH 앞에 막이)
python tools/browser_check.py    # 실제 Chromium 으로 화면 점검 (playwright)
```
시험은 실제 uvicorn·실제 PTY 로 HTTP·SSE·WebSocket 을 부르고, 모델과 `claude` 만 가짜다. 옛 시험 설명·실측 기록은
`docs/design/README-ask_panel-era.md`.

## 만들며 겪은 것
`docs/history/` — 단계마다 화면 캡처와 무엇이 문제였고 어떻게 고쳤나 (사용자 말 그대로 인용). 설계 메모는 `docs/design/`.

## 글꼴
화면 글꼴 Pretendard·D2Coding 은 SIL Open Font License 1.1 — 라이선스 전문은 `session_dashboard/static/fonts/*-OFL.txt`.
