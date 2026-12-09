"""One definition of locator semantics, used both live (explorer) and as code (codegen)."""

from __future__ import annotations

import re

from .models import LocatorSpec

_DIGITS = re.compile(r"\d+")
_ID_TOKEN = re.compile(r"\d{5,}|(?=\w*\d)(?=\w*[A-Za-z])(?:[A-Za-z0-9]{12,}|[0-9a-fA-F]{8,})")


def stable_attr(value: str | None) -> bool:
    """False when the value embeds a database id (ULID, UUID, hex or long numeric id), e.g.
    data-test="category-01M98CWBGT4J...": those change when the site's data is reseeded, between
    environments, or per record, so they make brittle locators."""
    return bool(value) and not any(_ID_TOKEN.fullmatch(t) or re.search(r"\d{5,}", t)
                                   for t in re.split(r"[-_:./ ]", value))


def id_free_path(path: str) -> str:
    """The path with database-id segments replaced by '*' (/product/01M98C... -> /product/*)."""
    return "/".join(seg if not seg or stable_attr(seg) else "*" for seg in path.split("/"))



def counter_pattern(name: str) -> str | None:
    r"""'My Cart (0)' -> '^My Cart \(\d+\)$' so the locator survives the count changing."""
    if not _DIGITS.search(name or ""):
        return None
    pieces = _DIGITS.split(name)
    return "^" + r"\d+".join(re.escape(p) for p in pieces) + "$"


def resolve(page, spec: LocatorSpec):
    """Return a live Playwright locator for ``spec``."""
    if spec.frame:
        page = page.frame_locator(spec.frame)  # same API (get_by_role, locator...) scoped to the iframe
    if spec.strategy == "test_id":
        return page.get_by_test_id(spec.value)
    if spec.strategy == "role":
        if spec.name_pattern:
            return page.get_by_role(spec.role, name=re.compile(spec.name_pattern))
        return page.get_by_role(spec.role, name=spec.value, exact=True)
    if spec.strategy == "label":
        return page.get_by_label(spec.value, exact=True)
    if spec.strategy == "placeholder":
        return page.get_by_placeholder(spec.value, exact=True)
    return page.locator(spec.value)


def render(spec: LocatorSpec) -> str:
    """Return the equivalent Python source expression. Values are repr()-escaped."""
    if spec.frame:
        return _render(spec).replace("page.", f"page.frame_locator({spec.frame!r}).", 1)
    return _render(spec)


def _render(spec: LocatorSpec) -> str:
    if spec.strategy == "test_id":
        return f"page.get_by_test_id({spec.value!r})"
    if spec.strategy == "role":
        if spec.name_pattern:
            return f"page.get_by_role({spec.role!r}, name=rx({spec.name_pattern!r}))"
        return f"page.get_by_role({spec.role!r}, name={spec.value!r}, exact=True)"
    if spec.strategy == "label":
        return f"page.get_by_label({spec.value!r}, exact=True)"
    if spec.strategy == "placeholder":
        return f"page.get_by_placeholder({spec.value!r}, exact=True)"
    return f"page.locator({spec.value!r})"
