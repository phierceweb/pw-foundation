"""The console and JSON-lines handlers that ``pw_foundation.log`` installs."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

import structlog

shared_processors: list = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.stdlib.PositionalArgumentsFormatter(),
    structlog.processors.StackInfoRenderer(),
    # No format_exc_info here: ConsoleRenderer renders exceptions itself and warns
    # on a pre-formatted one. The file handler adds it.
]


def console_handler(level: int) -> tuple[logging.Handler, structlog.dev.RichTracebackFormatter]:
    """The stderr handler, and the traceback formatter whose ``show_locals`` the caller sets."""
    traceback_formatter = structlog.dev.RichTracebackFormatter(show_locals=False)
    renderer = structlog.dev.ConsoleRenderer(
        sort_keys=False, exception_formatter=traceback_formatter
    )
    if not renderer.colors:  # structlog does this only for its own default formatter
        traceback_formatter.color_system = None
    handler = logging.StreamHandler()
    handler.setLevel(level)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processor=renderer,
            foreign_pre_chain=shared_processors,
        )
    )
    return handler, traceback_formatter


def file_handler(path: Path) -> logging.Handler:
    """The rotating JSON-lines handler; creates the parent directory and opens the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ],
            foreign_pre_chain=shared_processors,
        )
    )
    return handler
