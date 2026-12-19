"""Store errors to HTTP codes (spec 0010, AC-14). HTTP codes are mapped here and in the routes only.

Neither response carries the exception message; the log line does.
"""

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from factcheck.store import StoreError, StoreUnavailable

RETRY_AFTER_S = 5
"""Seconds a client should wait before trying again when the database is unreachable."""

log = structlog.get_logger()


def unavailable_response() -> Response:
    return JSONResponse(
        {"detail": "database unavailable"}, status_code=503, headers={"Retry-After": str(RETRY_AFTER_S)}
    )


async def _store_unavailable(request: Request, exc: Exception) -> Response:
    log.warning("api.store_error", error_type=type(exc).__name__, error=str(exc))
    return unavailable_response()


async def _store_error(request: Request, exc: Exception) -> Response:
    log.error("api.store_error", error_type=type(exc).__name__, error=str(exc))
    return JSONResponse({"detail": "internal error"}, status_code=500)


def install_error_handlers(app: FastAPI) -> None:
    """The most specific class wins, so `StoreUnavailable` gets 503 and every other `StoreError` 500."""
    app.add_exception_handler(StoreUnavailable, _store_unavailable)
    app.add_exception_handler(StoreError, _store_error)
