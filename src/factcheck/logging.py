"""structlog setup: logs go to stderr, pretty on a terminal, JSON when piped or in a container.

Bind `article_id`, `claim_id`, `prompt_id`, `model` with `structlog.contextvars`, so the
context follows each asyncio task.
"""

import logging
import sys
from typing import Literal

import structlog


def configure_logging(fmt: Literal["auto", "pretty", "json"] = "auto", level: str = "INFO") -> None:
    pretty = sys.stderr.isatty() if fmt == "auto" else fmt == "pretty"
    renderer: structlog.typing.Processor = (
        structlog.dev.ConsoleRenderer() if pretty else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        # Look up sys.stderr per logger, so a swapped stream (tests, redirects) is honoured.
        logger_factory=lambda *_: structlog.PrintLogger(file=sys.stderr),
        cache_logger_on_first_use=False,
    )
