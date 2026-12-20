"""이 컴퓨터에서의 위치 — 한 곳에서만 정한다 (공개 저장소라 개인 경로를 코드에 박지 않는다).

- WORKSPACE: task 파일 폴더(`tasks/`)와 새 세션을 띄울 폴더가 있는 작업 공간. 기본 = 이 저장소의 상위 폴더
  (작업 공간 안에 클론해 쓰는 것을 기본으로 둔다). `SESSION_DASHBOARD_WORKSPACE` 로 바꾼다.
- PY: 관리 세션에게 알려 줄 파이썬 — 서버를 띄운 그 파이썬.
- RUN: 관리 세션이 넘기기·예약을 부를 명령 머리 (`cd <저장소> && <파이썬> -m session_dashboard`).
"""
from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKSPACE = Path(os.environ.get("SESSION_DASHBOARD_WORKSPACE") or REPO.parent)
PY = sys.executable
RUN = f"cd {shlex.quote(str(REPO))} && {shlex.quote(PY)} -m session_dashboard"
