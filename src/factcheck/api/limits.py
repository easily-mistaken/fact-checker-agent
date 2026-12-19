"""The request body cap (spec 0010, AC-10).

A pure ASGI middleware that `create_app` adds inside the request log, so the log line always carries the
413 the client gets. FastAPI's own `max_body_size` wraps outside every user middleware and can swap a
handler's response for a 413 after the log recorded the handler's status, which is why it is not used.
"""

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TOO_LARGE = "request body too large"
_TOO_LARGE_BODY = b'{"detail":"request body too large"}'


class _TooLarge(HTTPException):
    """Raised from `receive` once a body passes the cap.

    An `HTTPException`, because FastAPI turns any other exception raised while it reads a body into a
    400, but raises this one again, so FastAPI's own handler answers it with `{"detail": ...}` and 413.
    """

    def __init__(self) -> None:
        super().__init__(status_code=413, detail=TOO_LARGE)


def declared_length(scope: Scope) -> int | None:
    """The request's `Content-Length`, or None when it is absent or not a plain number."""
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            text = value.decode("latin-1").strip()
            return int(text) if text.isdigit() else None
    return None


async def send_too_large(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_TOO_LARGE_BODY)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _TOO_LARGE_BODY})


class BodyLimitMiddleware:
    """Refuse a body over `max_bytes` with 413: by `Content-Length` before routing, else while it is read.

    A route that never reads its body never holds it in memory, so a streamed body sent there passes.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = declared_length(scope)
        if declared is not None and declared > self.max_bytes:
            await send_too_large(send)
            return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _TooLarge:
            # FastAPI normally answers this itself; this is the backstop for a reader outside its handler.
            if started:
                raise
            await send_too_large(send)
