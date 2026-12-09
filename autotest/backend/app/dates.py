"""Date and time fields: which format a field wants, and valid / invalid sample values in that format.

Native ``<input type=date|datetime-local|month|week|time>`` fields take one fixed format and the browser refuses
anything else (Playwright raises "Malformed value"), so they get valid values only. A text field built into a
custom date picker usually says its format in the placeholder or label ("dd/mm/yyyy", "MM-DD-YYYY",
"DD-MMM-YYYY"); that format is used. A field that only *looks* like a date ("Date of birth") with no stated
format is not guessed: no value is typed.
"""

from __future__ import annotations

import re
from datetime import datetime

from .models import Element

SAMPLE = datetime(2030, 1, 15, 9, 30)  # far enough ahead for "must be in the future"; day > 12 tells d/m from m/d
NATIVE = {"date": "%Y-%m-%d", "datetime-local": "%Y-%m-%dT%H:%M", "month": "%Y-%m", "week": "%G-W%V", "time": "%H:%M"}
_TOKENS = [("yyyy", "%Y"), ("yy", "%y"), ("mmmm", "%B"), ("mmm", "%b"), ("mm", "%m"), ("dd", "%d"),
           ("hh", "%H"), ("mi", "%M")]
_FORMAT_HINT = re.compile(
    r"(?i)\b((?:dd|mm|yyyy|yy|mmm)[/.\- ](?:dd|mm|mmm|yyyy|yy)[/.\- ](?:dd|mm|yyyy|yy))(?:\s+hh:mm)?\b")
_DATE_WORD = re.compile(r"(?i)\b(date|dob|birth|from|until|expir|deadline|due)\b")


def _strftime(pattern: str) -> str | None:
    """'dd/mm/yyyy' -> '%d/%m/%Y'. None for anything that is not a plain token pattern."""
    out, rest = "", pattern.lower()
    while rest:
        for token, code in _TOKENS:
            if rest.startswith(token):
                out, rest = out + code, rest[len(token):]
                break
        else:
            if rest[0] in "/.- :":
                out, rest = out + rest[0], rest[1:]
            else:
                return None
    return out if "%d" in out and ("%m" in out or "%b" in out or "%B" in out) else None


def date_format(el: Element) -> str | None:
    """strftime format the field accepts, or None when it is not a date field or its format is not stated."""
    t = (el.input_type or "").lower()
    if el.kind == "input" and t in NATIVE:
        return NATIVE[t]
    if el.kind != "input" or t not in ("", "text"):
        return None
    hint = f"{el.placeholder or ''} {el.label}"
    m = _FORMAT_HINT.search(hint)
    if not m:
        return None
    fmt = _strftime(m.group(1).replace(" ", ""))
    if fmt and "hh:mm" in m.group(0).lower():
        fmt += " %H:%M"
    return fmt


def is_native(el: Element) -> bool:
    return el.kind == "input" and (el.input_type or "").lower() in NATIVE


def looks_like_date(el: Element) -> bool:
    return date_format(el) is not None or bool(_DATE_WORD.search(el.label or ""))


def valid_sample(el: Element) -> str | None:
    fmt = date_format(el)
    return SAMPLE.strftime(fmt) if fmt else None


def invalid_sample(el: Element) -> str | None:
    """A value in the field's own shape that no calendar has (month 13, day 32). None for native fields (the
    browser itself prevents it) and for fields whose format is not stated."""
    fmt = date_format(el)
    if not fmt or is_native(el):
        return None
    return (fmt.replace("%d", "32").replace("%m", "13").replace("%Y", "2030").replace("%y", "30")
            .replace("%b", "Abc").replace("%B", "Abcember").replace("%H", "09").replace("%M", "30"))
