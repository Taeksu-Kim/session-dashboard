"""(검사 본체는 `local_guard.py` — 작업 공간 공용 모듈의 사본, 여기선 이 서버가 켜는 두 가지만 정한다) 127.0.0.1 서버를 다른 웹페이지가 부르지 못하게 — 모든 HTTP 요청(SSE·화면 포함) 앞의 ASGI 검사.

127.0.0.1 에만 묶어도 브라우저는 외부 페이지 대신 요청을 보낸다 (2026-12-12 소통용 실측):
 ① `Origin: https://evil.example` + `Content-Type: text/plain` POST 는 사전 확인 없이 그대로 도착 → 질문 세션을 띄움
 ② DNS 재바인딩(`Host: evil.example`)이면 응답까지 읽힘 → 세션 기록이 새어 나감
막는 것: Host 가 127.0.0.1·localhost·[::1] + 이 서버 포트가 아니면 403 / Origin 이 있으면 같은 출처만 (아니면 403) /
`Sec-Fetch-Site: cross-site` 403 / 상태를 바꾸는 요청(POST·PUT·PATCH·DELETE)은 `Content-Type: application/json` 만 (아니면 415).
Origin 없는 curl·다른 세션의 httpx 는 Host 만 맞으면 통과한다.
WebSocket(터미널 칸)은 같은 검사 + Origin 필수 — 수락 전에 닫아 403 (토큰은 엔드포인트에서 한 번 더).
"""
from __future__ import annotations

from .local_guard import LocalOnly as _LocalOnly
from .local_guard import check as _check, check_ws as _check_ws


def check(method: str, headers: dict[str, str], server_port: int | None):
    return _check(method, headers, ("127.0.0.1", server_port) if server_port else None, json_only=True)


def check_ws(headers: dict[str, str], server_port: int | None):
    return _check_ws(headers, ("127.0.0.1", server_port) if server_port else None, ws_origin_required=True)


def LocalOnly(app):   # 질문 칸은 업로드가 없어 JSON 만, 터미널 WS 는 화면 전용이라 Origin 필수
    return _LocalOnly(app, json_only=True, ws_origin_required=True)
