"""`ClientGoneMiddleware`: a client that leaves an event stream ends the request quietly (spec 0014, AC-18).

FastAPI 0.168 runs an SSE generator through two tasks joined by memory streams. When the client
disconnects while a message is still in flight, FastAPI closes the receiving end before it cancels
the keep alive task, so that task raises `anyio.BrokenResourceError` and the request ends in an
`ExceptionGroup`, which uvicorn would print as "Exception in ASGI application". The stream itself has
already ended cleanly (its `finally` logged `client_gone`, its slot is released), so after a disconnect
this one error is expected and is logged at debug level. Any other error, or this one before a
disconnect, is raised as before.

Pure ASGI, like the other middlewares, so the `article_id` binding stays visible to the request log.
"""

import anyio
import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger()


def _only_broken_streams(group: BaseExceptionGroup[BaseException]) -> bool:
    """Whether every leaf of `group` is an `anyio.BrokenResourceError`."""
    _, rest = group.split(anyio.BrokenResourceError)
    return rest is None


class ClientGoneMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        gone = False

        async def tracked_receive() -> Message:
            nonlocal gone
            message = await receive()
            if message["type"] == "http.disconnect":
                gone = True
            return message

        try:
            await self.app(scope, tracked_receive, send)
        except BaseExceptionGroup as group:
            if not (gone and _only_broken_streams(group)):
                raise
            log.debug("api.stream_client_gone_late")
