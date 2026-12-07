"""Structured logging: one JSON object per line, with request and run context, and secrets redacted.

AUTOTEST_LOG_FORMAT=json (default) or text. AUTOTEST_LOG_LEVEL=INFO by default.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
from datetime import datetime, timezone

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
run_id_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("run_id", default=None)

# Defence in depth: code never logs secrets on purpose, but anything that looks like one is masked.
_SECRETS = [
    (re.compile(r"(?i)(bearer\s+)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:cookie|set-cookie):\s*)[^\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:password|passwd|secret|api[_-]?key|token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+"),
     r"\1[REDACTED]"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "[REDACTED_GOOGLE_KEY]"),
]


def redact(text: str) -> str:
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text


class _Context(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.run_id = getattr(record, "run_id", None) or run_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    _EXTRA = ("method", "path", "status", "duration_ms", "client")

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        for key in ("request_id", "run_id", *self._EXTRA):
            value = getattr(record, key, None)
            if value is not None:
                out[key] = value
        if record.exc_info:
            out["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ctx = " ".join(f"{k}={getattr(record, k)}" for k in ("request_id", "run_id")
                       if getattr(record, k, None) is not None)
        line = f"{self.formatTime(record)} {record.levelname} {record.name}: {record.getMessage()}"
        if ctx:
            line += f" [{ctx}]"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return redact(line)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.addFilter(_Context())
    handler.setFormatter(TextFormatter() if os.getenv("AUTOTEST_LOG_FORMAT", "json") == "text" else JsonFormatter())
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_autotest", False):
            root.removeHandler(h)
    handler._autotest = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(os.getenv("AUTOTEST_LOG_LEVEL", "INFO").upper())
    logging.getLogger("uvicorn.access").disabled = True  # replaced by the request log (no query strings)
