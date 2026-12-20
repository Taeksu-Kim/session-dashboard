"""(사본 — 원본은 작업 공간 공용 모듈 doc_parser.local_guard. 이 저장소만 받아도 돌게 둔다 — 고치면 같이)
127.0.0.1 제품 서버를 다른 웹페이지가 부르지 못하게 — 모든 HTTP·WebSocket 요청 앞의 ASGI 검사 (도메인 코드 없음).

127.0.0.1 에만 묶어도 브라우저는 외부 페이지 대신 요청을 보낸다 (2026-12-12 ask_panel 실측):
 ① `Origin: https://evil.example` POST 가 그대로 도착 → 상태를 바꿈
 ② DNS 재바인딩(`Host: evil.example`)이면 응답까지 읽힘 → 개인 데이터가 새어 나감
막는 것 (기본 거부, 여는 목록):
 - Host 가 127.0.0.1·localhost·[::1] (+ 이 서버 포트) 가 아니면 403
 - Origin 이 있으면 같은 출처이거나 `extra_origins` 정규식에 맞아야 함 (아니면 403)
 - `Sec-Fetch-Site: cross-site` 403 (맨 위 창으로 여는 GET 링크 이동만 예외)
 - `json_only=True` 면 상태를 바꾸는 요청에 `Content-Type: application/json` 만 (415) — 업로드가 없는 서버의 덧막이.
   브라우저는 다른 출처 POST 에 늘 Origin 을 싣기 때문에 기본(json_only=False)에서도 위 Origin 검사로 막힌다.
 - `ws_origin_required=True` 면 WebSocket 에 Origin 필수 (브라우저 화면 전용 WS). 기본은 Origin 없는 프로그램(PCM 흘려 넣기 등) 허용
Origin 없는 curl·다른 에이전트의 httpx(A2A) 는 Host 만 맞으면 통과한다.
Starlette TestClient(scope server = "testserver") 는 소켓이 없는 같은 프로세스 호출이라 Host "testserver" 를 받는다 —
uvicorn 은 scope server 를 실제 소켓 주소로 채우므로 바깥 요청이 이 예외를 탈 수 없다.

쓰는 법: `app.add_middleware(LocalOnly)` (sonnun: `extra_origins=[r"chrome-extension://[a-p]{32}"]`).
ask_panel 은 json_only·ws_origin_required 를 켠 원본이고, stocks_auto/market_dashboard 는 저장소가 달라 사본을 둔다 — 고치면 같이.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger("local_guard")   # 거부한 요청 한 줄 — 왜 막혔는지 운영 중에 본다

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
TEST_HOST = "testserver"


def split_host(h: str) -> tuple[str, int | None]:
    h = h.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        host, rest = h[:end + 1], h[end + 1:]
    else:
        host, _, rest = h.partition(":")
        rest = ":" + rest if rest else ""
    port = None
    if rest.startswith(":"):
        try:
            port = int(rest[1:])
        except ValueError:
            return "", None
    return host, port


def _port_ok(port: int | None, server_port: int | None) -> bool:
    return server_port is None or port == server_port or (port is None and server_port == 80)


def check(method: str, headers: dict[str, str], server: tuple | None, *, extra_origins=(), json_only: bool = False,
          check_port: bool = True, path: str = "", frame_paths=()) -> tuple[int, str] | None:
    """문제가 있으면 (상태 코드, 이유). server = ASGI scope["server"] (host, port)."""
    s_host, s_port = (server[0], server[1]) if server else (None, None)
    in_process = s_host == TEST_HOST
    host, port = split_host(headers.get("host", ""))
    allowed_hosts = LOCAL_HOSTS | ({TEST_HOST} if in_process else set())
    if host not in allowed_hosts or (check_port and not _port_ok(port, s_port)):
        return 403, "이 서버는 127.0.0.1 에서만 씁니다 (Host 거부)"
    origin = headers.get("origin")
    if origin is not None:
        o = origin.strip().lower()
        if not any(re.fullmatch(p, o) for p in extra_origins):
            scheme, _, rest = o.partition("://")
            oh, op = split_host(rest.split("/", 1)[0]) if scheme in ("http", "https") else ("", None)
            if oh not in allowed_hosts or (check_port and not _port_ok(op, s_port)):
                return 403, "다른 출처의 요청은 받지 않습니다 (Origin 거부)"
    # 다른 사이트의 링크를 눌러 맨 위 창으로 여는 GET 은 받는다 (reviewUrl 링크 등) — 응답을 그 사이트가 읽을 수 없다.
    # iframe 에 끼우기·fetch 는 막는다. 2026-12-12 sonnun 점검에서 확장이 연 /playground/ 가 막혀 알게 됨
    dest = headers.get("sec-fetch-dest", "document").lower()
    top_nav = (method in ("GET", "HEAD") and headers.get("sec-fetch-mode", "").lower() == "navigate"
               and (dest == "document" or (dest == "iframe" and any(path.startswith(p) for p in frame_paths))))
    if headers.get("sec-fetch-site", "").lower() == "cross-site" and not top_nav:
        return 403, "다른 사이트에서 온 요청은 받지 않습니다"
    if json_only and method in WRITE_METHODS:
        ct = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if ct != "application/json":
            return 415, "상태를 바꾸는 요청은 Content-Type: application/json 이어야 합니다"
    return None


def check_ws(headers: dict[str, str], server: tuple | None, *, extra_origins=(), ws_origin_required: bool = False,
             check_port: bool = True) -> tuple[int, str] | None:
    if ws_origin_required and headers.get("origin") is None:
        return 403, "Origin 없는 WebSocket 은 받지 않습니다"
    return check("GET", headers, server, extra_origins=extra_origins, check_port=check_port)


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}


class LocalOnly:
    def __init__(self, app, *, extra_origins=(), json_only: bool = False, ws_origin_required: bool = False,
                 check_port: bool = True, frame_paths=()) -> None:
        self.app = app
        self.extra_origins = tuple(extra_origins)
        self.json_only, self.ws_origin_required, self.check_port = json_only, ws_origin_required, check_port
        self.frame_paths = tuple(frame_paths)   # 다른 사이트 iframe 에 끼워도 되는 공개 경로 (sonnun 연습 페이지)

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "websocket":
            err = check_ws(_headers(scope), scope.get("server"), extra_origins=self.extra_origins,
                           ws_origin_required=self.ws_origin_required, check_port=self.check_port)
            if err is None:
                return await self.app(scope, receive, send)
            log.warning("거부 WS %s %s host=%r origin=%r", err[0], scope.get("path"), _headers(scope).get("host"), _headers(scope).get("origin"))
            await send({"type": "websocket.close", "code": 1008})     # 수락 전 닫기 → 업그레이드 응답 403
            return
        if kind != "http":
            return await self.app(scope, receive, send)
        err = check(scope["method"].upper(), _headers(scope), scope.get("server"), extra_origins=self.extra_origins,
                    json_only=self.json_only, check_port=self.check_port, path=scope.get("path", ""),
                    frame_paths=self.frame_paths)
        if err is None:
            return await self.app(scope, receive, send)
        h = _headers(scope)
        log.warning("거부 %s %s %s host=%r origin=%r sec-fetch-site=%r", err[0], scope["method"], scope.get("path"), h.get("host"),
                    h.get("origin"), h.get("sec-fetch-site"))
        body = json.dumps({"detail": err[1]}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": err[0],
                    "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
