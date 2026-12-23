"""An in process Server Sent Events client for the stream tests (spec 0014).

`httpx.ASGITransport` gathers the whole body before it returns, so a test could neither read a stream
event by event nor drop it partway. `open_stream` calls the ASGI app itself: body chunks reach the test
as the app sends them, the test parses the `text/event-stream` lines here (no `httpx_sse`), and
`close()` is a client that goes away (`http.disconnect`). Like `ASGITransport`, it runs no lifespan.
"""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from starlette.types import ASGIApp, Message

TIMEOUT_S = 5.0


@dataclass(frozen=True)
class SseMessage:
    event: str | None
    id: str | None
    data: Any
    """The parsed JSON of the `data:` lines, or None when there were none."""
    retry: int | None


def parse_block(block: str) -> SseMessage | None:
    """One message from the lines between two blank lines; None for a comment only block (`: ping`)."""
    fields: dict[str, str] = {}
    data: list[str] = []
    for line in block.split("\n"):
        if not line or line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "data":
            data.append(value)
        else:
            fields[name] = value
    if not data and not fields:
        return None
    retry = fields.get("retry")
    return SseMessage(
        event=fields.get("event"),
        id=fields.get("id"),
        data=json.loads("\n".join(data)) if data else None,
        retry=None if retry is None else int(retry),
    )


@dataclass
class SseStream:
    status: int
    headers: dict[str, str]
    _chunks: "asyncio.Queue[bytes | None]"
    _gone: asyncio.Event
    _task: "asyncio.Task[None]"
    _buffer: str = ""
    ended: bool = False
    """The server finished the body."""
    seen: list[SseMessage] = field(default_factory=list[SseMessage])

    async def next(self, timeout_s: float = TIMEOUT_S) -> SseMessage | None:
        """The next message, skipping comments; None once the server has closed the stream."""
        while True:
            if "\n\n" in self._buffer:
                block, self._buffer = self._buffer.split("\n\n", 1)
                message = parse_block(block)
                if message is not None:
                    self.seen.append(message)
                    return message
                continue
            if self.ended:
                return None
            chunk = await asyncio.wait_for(self._chunks.get(), timeout=timeout_s)
            if chunk is None:
                self.ended = True
            else:
                self._buffer += chunk.decode("utf-8")

    async def rest(self, timeout_s: float = TIMEOUT_S) -> list[SseMessage]:
        """Every message until the server closes the stream."""
        out: list[SseMessage] = []
        while (message := await self.next(timeout_s)) is not None:
            out.append(message)
        return out

    async def body(self, timeout_s: float = TIMEOUT_S) -> Any:
        """A refused request's JSON body."""
        raw = b""
        while (chunk := await asyncio.wait_for(self._chunks.get(), timeout=timeout_s)) is not None:
            raw += chunk
        self.ended = True
        return json.loads(raw)

    async def close(self, timeout_s: float = TIMEOUT_S) -> None:
        """The client goes away; returns when the app has finished the request."""
        self._gone.set()
        await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout_s)

    async def finished(self, timeout_s: float = TIMEOUT_S) -> None:
        """Wait for the app to finish the request (its dependency teardown included)."""
        await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout_s)


async def open_stream(app: ASGIApp, path: str, headers: Mapping[str, str] | None = None) -> SseStream:
    """Start `GET path` and return once the response has started."""
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    gone = asyncio.Event()
    started: asyncio.Future[tuple[int, dict[str, str]]] = asyncio.get_running_loop().create_future()
    asked = False

    async def receive() -> Message:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            raw: list[tuple[bytes, bytes]] = message.get("headers", [])
            started.set_result((int(message["status"]), {k.decode().lower(): v.decode() for k, v in raw}))
        elif message["type"] == "http.response.body":
            body: bytes = message.get("body", b"")
            if body:
                chunks.put_nowait(body)
            if not message.get("more_body", False):
                chunks.put_nowait(None)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "server": ("test", 80),
        "client": ("127.0.0.1", 50000),
    }

    async def run() -> None:
        await app(scope, receive, send)

    task = asyncio.create_task(run())
    done, _ = await asyncio.wait({task, started}, timeout=TIMEOUT_S, return_when=asyncio.FIRST_COMPLETED)
    if task in done and not started.done():
        task.result()  # raise the app's error
        raise AssertionError("the app returned without starting a response")
    if not started.done():
        task.cancel()
        raise AssertionError("no response started in time")
    status, response_headers = started.result()
    return SseStream(status=status, headers=response_headers, _chunks=chunks, _gone=gone, _task=task)
