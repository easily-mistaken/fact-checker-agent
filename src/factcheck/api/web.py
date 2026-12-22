"""The built frontend, served from the API's own address (spec 0013, AC-14).

Two routes, added after every API route so they never shadow one:

- `GET|HEAD /assets/{file_path:path}`: a hashed build file, cached for a year. A miss is 404 JSON.
- `GET|HEAD /{path:path}`: the fallback. It answers `index.html` (no cache, with the CSP) for a frontend
  path, and 404 JSON for an API prefix or a client that prefers JSON, so spec 0010's errors stay JSON.

Files come only from inside `web_dir`: `StaticFiles.lookup_path` refuses a path that escapes it.
"""

import stat as stat_mode
from pathlib import Path

import structlog
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from factcheck.api.logs import SPA, STATIC

log = structlog.get_logger()

ASSET_CACHE = "public, max-age=31536000, immutable"
PAGE_CACHE = "no-cache"
CSP = "default-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
NOT_BUILT = "frontend not built: run pnpm --dir web build"

API_PREFIXES = ("/articles", "/health", "/assets")
"""Paths the fallback never answers with the page: an unknown one there is an API miss."""


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _quality(accept: str, media_type: str) -> tuple[float, int]:
    """The `q` the `Accept` header gives `media_type` (the most specific matching range wins), with that rank."""
    kind = media_type.split("/", 1)[0]
    best: tuple[int, float] = (-1, 0.0)
    for part in accept.split(","):
        fields = [f.strip() for f in part.split(";")]
        media_range = fields[0].lower()
        if media_range == media_type:
            rank = 2
        elif media_range == f"{kind}/*":
            rank = 1
        elif media_range == "*/*":
            rank = 0
        else:
            continue
        q = 1.0
        for param in fields[1:]:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if rank > best[0]:
            best = (rank, q)
    return best[1], best[0]


def prefers_json(accept: str | None) -> bool:
    """True when `Accept` ranks `application/json` above `text/html`: a higher `q`, or the same `q` from a
    more specific range (`application/json, */*` names JSON, so it wins). No header, or a full tie, is the page."""
    if not accept:
        return False
    json_q = _quality(accept, "application/json")
    return json_q[0] > 0 and json_q > _quality(accept, "text/html")


def mount_web(app: FastAPI, web_dir: Path) -> None:
    """Add the asset and fallback routes for the build in `web_dir`, resolved here once."""
    root = web_dir.resolve()
    index = root / "index.html"
    if not index.is_file():
        log.warning("api.web_missing", path=str(root))
    assets = StaticFiles(directory=root / "assets", check_dir=False)

    async def asset(file_path: str) -> FileResponse:
        full_path, stat = await run_in_threadpool(assets.lookup_path, file_path)
        if stat is None or not stat_mode.S_ISREG(stat.st_mode):
            raise HTTPException(status_code=404)
        return FileResponse(full_path, stat_result=stat, headers={"Cache-Control": ASSET_CACHE})

    async def page(path: str, request: Request) -> FileResponse:
        url_path = request.url.path
        if any(_under(url_path, prefix) for prefix in API_PREFIXES) or prefers_json(request.headers.get("accept")):
            raise HTTPException(status_code=404)
        if not await run_in_threadpool(index.is_file):  # checked per request: a rebuild may remove it
            raise HTTPException(status_code=404, detail=NOT_BUILT)
        return FileResponse(
            index,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": PAGE_CACHE, "Content-Security-Policy": CSP},
        )

    app.add_api_route("/assets/{file_path:path}", asset, methods=["GET", "HEAD"], name=STATIC, include_in_schema=False)
    app.add_api_route("/{path:path}", page, methods=["GET", "HEAD"], name=SPA, include_in_schema=False)
