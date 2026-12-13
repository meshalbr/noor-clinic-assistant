"""Logging with a trace id: every line written while handling one HTTP request carries the same id.

To trace a bug: find the request id (the X-Request-ID response header, or the `trace` field saved with each
message in the database), then search logs/assistant.log for it. You see every step of that request in order:
route, gates, model calls (model, tokens, ms), tool calls, checks that held a reply, errors with stack traces.
Personal numbers are masked before anything is written.
"""

from __future__ import annotations

import contextvars
import logging
import logging.handlers
import secrets
from pathlib import Path

from .text import mask_personal

trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="-")
# which clinic a log line belongs to (set per request by api/platform.py when several clinics run on one server)
tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant", default="-")


def new_trace() -> str:
    t = secrets.token_hex(6)
    trace_id.set(t)
    return t


class _TraceFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.trace = trace_id.get()
        record.tenant = tenant.get()
        record.msg = mask_personal(str(record.msg))
        return True


def setup(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    log = logging.getLogger("assistant")
    if log.handlers:
        return log
    log.setLevel(level)
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s [%(trace)s] {%(tenant)s} %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(log_dir / "assistant.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(_TraceFilter())
    log.addHandler(fh)
    log.propagate = False
    return log


def get(name: str) -> logging.Logger:
    return logging.getLogger("assistant." + name)
