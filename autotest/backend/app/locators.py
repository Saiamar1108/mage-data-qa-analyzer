"""One definition of locator semantics, used both live (explorer) and as code (codegen)."""

from __future__ import annotations

from .models import LocatorSpec


def resolve(page, spec: LocatorSpec):
    """Return a live Playwright locator for ``spec``."""
    if spec.strategy == "test_id":
        return page.get_by_test_id(spec.value)
    if spec.strategy == "role":
        return page.get_by_role(spec.role, name=spec.value, exact=True)
    if spec.strategy == "label":
        return page.get_by_label(spec.value, exact=True)
    if spec.strategy == "placeholder":
        return page.get_by_placeholder(spec.value, exact=True)
    return page.locator(spec.value)


def render(spec: LocatorSpec) -> str:
    """Return the equivalent Python source expression. Values are repr()-escaped."""
    if spec.strategy == "test_id":
        return f"page.get_by_test_id({spec.value!r})"
    if spec.strategy == "role":
        return f"page.get_by_role({spec.role!r}, name={spec.value!r}, exact=True)"
    if spec.strategy == "label":
        return f"page.get_by_label({spec.value!r}, exact=True)"
    if spec.strategy == "placeholder":
        return f"page.get_by_placeholder({spec.value!r}, exact=True)"
    return f"page.locator({spec.value!r})"
