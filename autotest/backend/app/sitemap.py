"""URL keys and site structure for exploration: normalising URLs, keys that merge aliases, structural
templates, search terms and filter variants of GET forms, and which links are global navigation."""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .models import Element, Screen
from .safety import same_origin

GLOBAL_NAV_SHARE = 0.6  # a link on >= 60% of pages (and >= 3 pages) is global navigation
MAX_FILTER_SELECTS = 2  # filter/sort selects expanded per form
MAX_FILTER_OPTIONS = 2  # options tried per select (besides the one already selected)
_NUMERIC_SEGMENT = re.compile(r"^\d+(\.[a-z0-9]+)?$", re.I)
_ROUTE_FRAGMENT = re.compile(r"^#!?/")
_WORD = re.compile(r"[A-Za-z]{4,}")

# ---- URL helpers -------------------------------------------------------------------
def normalize_url(url: str) -> str:
    """Drop ordinary fragments but keep client-side routes such as ``#/reports``."""
    p = urlsplit(url)
    fragment = p.fragment if _ROUTE_FRAGMENT.match("#" + p.fragment) else ""
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, fragment))


def _route_path(url: str) -> str:
    """The part generated tests navigate to: path + query + client route."""
    p = urlsplit(url)
    out = p.path or "/"
    if p.query:
        out += "?" + p.query
    if p.fragment:
        out += "#" + p.fragment
    return out


def screen_key(url: str) -> str:
    """Group URLs that show the same screen: /products/1.html == /products/2.html."""
    parts = urlsplit(normalize_url(url))
    segments = ["{id}" if _NUMERIC_SEGMENT.match(s) else s for s in parts.path.split("/")]
    path = "/".join(segments) or "/"
    if path.endswith("/index.html"):
        path = path[: -len("index.html")]
    query_keys = sorted({k for k, _ in parse_qsl(parts.query)})
    key = path + ("?" + "&".join(query_keys) if query_keys else "")
    if parts.fragment:
        route = "/".join("{id}" if s.isdigit() else s for s in parts.fragment.split("/"))
        key += "#" + route
    return key


def _template_parent(url: str) -> str | None:
    """'/products/grey-jacket' -> '/products'. Root-level pages are never merged by template."""
    segments = [s for s in urlsplit(url).path.split("/") if s]
    if len(segments) < 2:
        return None
    return "/" + "/".join(segments[:-1])


_NOT_CONTENT = re.compile(r"(?i)/(account|login|log-in|signin|sign-in|register|signup|cart|search|checkout)\b")


def _search_term(screen: Screen, origin: str) -> str | None:
    """A query likely to match something: a content heading that is also a link label (e.g. a product
    name), else the label of a content link. Never invented."""
    links = [e for e in screen.elements if e.kind == "link" and e.href and same_origin(e.href, origin)
             and _template_parent(e.href) and not _NOT_CONTENT.search(urlsplit(e.href).path) and not e.destructive]
    labels = {e.label.strip().casefold() for e in links}
    for h in screen.headings:
        if h.strip().casefold() in labels and _WORD.search(h) and len(h) <= 40:
            return h.strip().casefold()
    for e in links:
        if _WORD.search(e.label or "") and len(e.label) <= 40:
            return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", e.label)).strip().casefold() or None
    return None


def _filter_targets(form: dict, path: str, from_screen: str) -> list[tuple[str, dict]]:
    """Result URLs for a select-only GET form: each select set, in turn, to each of its first non-selected
    options (bounded), the other selects keeping their current value, exactly as the browser would submit."""
    current = [(s["name"], next((o["value"] for o in s["options"] if o["selected"]), "")) for s in form["selects"]]
    out = []
    for sel in form["selects"][:MAX_FILTER_SELECTS]:
        options = [o for o in sel["options"] if not o["selected"] and o["text"]][:MAX_FILTER_OPTIONS]
        for opt in options:
            pairs = [*(tuple(p) for p in form["hidden"]),
                     *((name, opt["value"] if name == sel["name"] else value) for name, value in current)]
            target = urlunsplit((*urlsplit(form["action"])[:3], urlencode(pairs), ""))
            out.append((target, {"form_action": path, "field": sel["name"], "field_label": sel["label"],
                                 "value": opt["text"], "kind": "filter", "from_screen": from_screen}))
    return out


def _mark_global_nav(screens: list[Screen]) -> None:
    pages = [s for s in screens if s.kind == "page" and not s.error]
    counts: Counter = Counter()

    def ident(e: Element) -> tuple:  # counters ("Cart (0)" / "Cart (1)") are the same control
        return e.kind, re.sub(r"\d+", "#", e.label or ""), e.href

    for s in pages:
        counts.update({ident(e) for e in s.elements})
    threshold = max(3, int(len(pages) * GLOBAL_NAV_SHARE + 0.999))
    for s in screens:
        for e in s.elements:
            e.global_nav = len(pages) >= 3 and counts[ident(e)] >= threshold
