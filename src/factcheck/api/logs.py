"""One `api.request` log line per request (spec 0010, AC-17).

A pure ASGI middleware, not `BaseHTTPMiddleware`: that one runs the app in another task, so the
`article_id` a handler binds with `structlog.contextvars` would never reach this log line.
"""

import time
from typing import Any

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger()

UNMATCHED = "unmatched"
STATIC = "static"
"""The label (and route name) for a built frontend file under `/assets` (spec 0013)."""
SPA = "spa"
"""The label (and route name) for the frontend fallback that answers `index.html` (spec 0013)."""


def route_of(scope: Scope) -> str:
    """The matched route's template, such as `/articles/{article_id}`, never the raw path.

    The two frontend routes are labelled `static` and `spa` instead: their templates match any path.
    """
    route: Any = scope.get("route")
    name = getattr(route, "name", None)
    if name in (STATIC, SPA):
        return str(name)
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else UNMATCHED


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        structlog.contextvars.clear_contextvars()
        started = time.perf_counter()
        status: int | None = None

        async def send_and_record(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        def emit(status_code: int) -> None:
            log.info(
                "api.request",
                method=scope["method"],
                route=route_of(scope),
                status_code=status_code,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

        try:
            await self.app(scope, receive, send_and_record)
        except Exception:
            # A response that already started keeps its status; otherwise the exception becomes the server's 500.
            emit(status if status is not None else 500)
            raise
        else:
            emit(status if status is not None else 500)
        finally:
            structlog.contextvars.clear_contextvars()
