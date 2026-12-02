"""Best-effort redaction for untrusted values rendered by the Streamlit UI.

This protects recognizable credential fields and common inline credential
formats. It cannot identify arbitrary confidential text or undocumented secret
formats; source workbooks should still be reviewed before display.
"""

from __future__ import annotations

import json
import re
from typing import Any


REDACTED = "[REDACTED]"
_SENSITIVE_FIELD = re.compile(
    r"(?i)(?:password|passwd|secret|token|credential|api[_ -]?key|private[_ -]?key|authorization|auth(?:entication|orization)?)\b"
)
_INLINE_CREDENTIALS = (
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|credential|api[_ -]?key|authorization)\s*([:=])\s*([^\s,;]+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)(https?://)[^/@:\s]+:[^/@\s]+@"), r"\1[REDACTED]@"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), REDACTED),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL), REDACTED),
)


def safe_display_text(value: Any, *, field_name: str | None = None) -> str:
    """Return a display-only redacted string without changing source records."""
    if value is None:
        return ""
    if field_name and _SENSITIVE_FIELD.search(field_name):
        return REDACTED if value not in (None, "") else ""
    text = value if isinstance(value, str) else str(value)
    for pattern, replacement in _INLINE_CREDENTIALS:
        text = pattern.sub(replacement, text)
    return text


def safe_display_value(value: Any, *, field_name: str | None = None) -> Any:
    """Recursively redact structured values while retaining safe structure."""
    if field_name and _SENSITIVE_FIELD.search(field_name):
        return REDACTED if value not in (None, "", [], {}) else value
    if isinstance(value, dict):
        return {
            str(key): safe_display_value(child, field_name=str(key))
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple)):
        converted = [safe_display_value(child) for child in value]
        return tuple(converted) if isinstance(value, tuple) else converted
    if isinstance(value, str):
        return safe_display_text(value)
    return value


def safe_display_json(value: Any) -> str:
    """Serialize a display-only redacted copy of a structured value."""
    return json.dumps(safe_display_value(value), ensure_ascii=False, indent=2, default=str)
