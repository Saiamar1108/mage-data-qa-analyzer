"""Sample files for upload fields: tiny, harmless files AutoTest makes itself (never user data).

Exploring picks one sample the field's ``accept`` attribute allows and, when ``accept`` is set, one it does not
(the "wrong type" check). The same bytes are written next to a generated suite, so a test uploads exactly the
file that exploring observed.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path

# 1x1 transparent PNG and a one-page empty PDF
_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")

SAMPLES: dict[str, tuple[bytes, tuple[str, ...]]] = {
    # name: (content, MIME types it satisfies)
    "autotest-sample.csv": (b"name,value\nautotest,1\n", ("text/csv", "application/vnd.ms-excel", "text/*")),
    "autotest-sample.txt": (b"AutoTest sample file\n", ("text/plain", "text/*")),
    "autotest-sample.json": (b'{"autotest": true}\n', ("application/json",)),
    "autotest-sample.png": (_PNG, ("image/png", "image/*")),
    "autotest-sample.pdf": (_PDF, ("application/pdf",)),
}
WRONG_TYPE = "autotest-wrong-type.txt"  # used only when the field's accept list leaves text files out


def _tokens(accept: str | None) -> list[str]:
    return [t.strip().lower() for t in (accept or "").split(",") if t.strip()]


def allows(accept: str | None, name: str) -> bool:
    tokens = _tokens(accept)
    if not tokens:
        return True
    ext = "." + name.rsplit(".", 1)[-1]
    types = SAMPLES.get(name, (b"", ("text/plain", "text/*")))[1]
    return any(t == ext or t in types or (t.endswith("/*") and any(m.startswith(t[:-1]) for m in types))
               for t in tokens)


def pick(accept: str | None) -> tuple[str | None, str | None]:
    """(an accepted sample, a wrong-type sample) for the field; either may be None. With no accept list any
    file is allowed, so there is no wrong type to try."""
    good = next((n for n in SAMPLES if allows(accept, n)), None)
    wrong = WRONG_TYPE if _tokens(accept) and not allows(accept, WRONG_TYPE) else None
    return good, wrong


def content(name: str) -> bytes:
    if name == WRONG_TYPE:
        return b"AutoTest wrong-type sample\n"
    return SAMPLES[name][0]


def known(name: str | None) -> bool:
    return name == WRONG_TYPE or name in SAMPLES


def write_all(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in [*SAMPLES, WRONG_TYPE]:
        (directory / name).write_bytes(content(name))
    return directory


# ---- values for filling a form step before "Next" (multi-step forms, read-only) ---------------------------
NEXT_TEXT = re.compile(r"(?i)^\s*(next|continue|proceed|next step|go to step \d+|forward)\b|^\s*(→|›|»)\s*$")


def field_value(el) -> str | None:
    """A harmless, valid-looking value for a form field so a multi-step form can move on; None when AutoTest should
    leave the field alone (passwords and other secrets, file fields, fields it cannot fill sensibly)."""
    from . import dates

    if el.disabled or el.readonly or el.sensitive or el.kind in ("file", "slider", "draggable", "button", "link"):
        return None
    if el.kind == "select":
        options = [o for o in el.options if o.strip() and not re.match(r"(?i)^\W*(select|choose|please|--)", o)]
        return options[0] if options else None
    if el.kind == "checkbox":
        return "check" if el.required else None
    if el.kind == "radio":
        return None
    if el.kind == "textarea":
        return "Entered by AutoTest"
    t = (el.input_type or "text").lower()
    if dates.date_format(el):
        return dates.valid_sample(el)
    value = {"email": "autotest@example.test", "tel": "5550100", "url": "https://example.test",
             "number": str(int(el.min_value)) if el.min_value is not None else "1", "search": "AutoTest",
             "text": "AutoTest"}.get(t)
    if value and el.max_length and len(value) > el.max_length:
        value = value[: el.max_length]
    if value and el.min_length and len(value) < el.min_length:
        value = value + "x" * (el.min_length - len(value))
    return value
