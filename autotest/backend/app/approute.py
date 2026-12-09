"""Opening inner pages of apps whose server only serves the app's entry page.

Single-page apps route inside the browser. Their server should answer every inner path with the app, but some do
not: the Mage Data app answers ``/mage/`` but redirects ``/mage/screen/users`` (and every other inner path) to
``http://…/mage/login``, an HTTP address on an HTTPS port that fails with HTTP 400. A person who clicks through the
app never notices; a refresh or a bookmark of an inner page breaks, and so did AutoTest, which opens each page by
its address.

When a direct load of a same-app address ends somewhere else, AutoTest opens the app's entry page instead and asks
the app's own router to show the address (``history.pushState`` + ``popstate``, which is what the browser's Back
button does). The address counts as opened only if the app then shows that exact path. Each origin is decided
once: when routing inside the app does not reach the page either, the redirect was real and the origin keeps
direct loads. The fallback and the server behaviour behind it are reported, never hidden.
"""

from __future__ import annotations

import threading
from typing import Any
from urllib.parse import urlsplit

_lock = threading.Lock()
_entries: dict[str, str | None] = {}  # origin -> entry path (in-app routing) or None (direct loads)
_findings: dict[str, dict[str, Any]] = {}

_CONTENT_JS = "() => document.body ? document.body.innerText + '|' + document.body.children.length : ''"
_POP_JS = "() => dispatchEvent(new PopStateEvent('popstate', {state: null}))"
_ROUTE_JS = """p => { history.pushState(null, '', p); dispatchEvent(new PopStateEvent('popstate', {state: null})); }"""


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _route(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")


def entry_for(origin: str) -> str | None:
    return _entries.get(origin)


def remember(origin: str, entry: str | None) -> None:
    with _lock:
        _entries[origin] = entry


def finding(origin: str) -> dict[str, Any] | None:
    return _findings.get(origin)


def forget(origin: str | None = None) -> None:
    with _lock:
        if origin is None:
            _entries.clear()
            _findings.clear()
        else:
            _entries.pop(origin, None)
            _findings.pop(origin, None)


def candidates(url: str) -> list[str]:
    """Where the app could start: its first path segment as a folder (``/mage/``), then the site root."""
    first = (urlsplit(url).path or "/").strip("/").split("/")[0]
    return ([f"/{first}/"] if first else []) + ["/"]


def _landed(page, url: str) -> bool:
    now = urlsplit(page.url)
    want = urlsplit(url)
    return _origin(page.url) == _origin(url) and (now.path or "/").rstrip("/") == (want.path or "/").rstrip("/")


def _settle(page, timeout_ms: int) -> None:
    for state in ("load", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout=timeout_ms)
        except Exception:  # noqa: BLE001 - live feeds never go idle; the path check decides
            pass


def route_in_app(page, url: str, entry: str, timeout_ms: int = 10000):
    """Open `entry`, then let the app's router show `url`. Returns the entry response, or None when the app did not
    reach `url`."""
    response = page.goto(_origin(url) + entry, wait_until="domcontentloaded")
    if not _landed_in_origin(page, url) or (response is not None and response.status >= 400):
        return None
    _settle(page, timeout_ms)
    if _landed(page, url):  # the app went there by itself
        return response
    before = page.evaluate(_CONTENT_JS)
    page.evaluate(_ROUTE_JS, _route(url))
    # pushState alone changes the address bar on any site: only a router that re-renders the page counts. Routers
    # load the page's code first, so wait for the change (the network may already look idle). A router still busy
    # with its own start-up can miss the event: it is sent once more before giving up.
    for attempt in range(2):
        try:
            page.wait_for_function(f"before => ({_CONTENT_JS})() !== before", arg=before,
                                   timeout=timeout_ms // 2, polling=200)
            break
        except Exception:  # noqa: BLE001
            if attempt:
                return None  # nothing re-rendered: this site has no router for the address
            page.evaluate(_POP_JS)
    _settle(page, timeout_ms)
    _steady(page, timeout_ms)  # the first change is often a loading state: wait until the page stops changing
    return response if _landed(page, url) else None


def _steady(page, timeout_ms: int, quiet_ms: int = 1000) -> None:
    """Wait until the page's text and layout have not changed for `quiet_ms` (bounded by `timeout_ms`)."""
    try:
        page.wait_for_function(
            """([read, quiet]) => {
                 const now = (new Function('return ' + read))()(), t = performance.now();
                 if (window.__autotestLast !== now) { window.__autotestLast = now; window.__autotestSince = t; }
                 return t - window.__autotestSince >= quiet;
               }""", arg=[_CONTENT_JS, quiet_ms], timeout=timeout_ms, polling=200)
    except Exception:  # noqa: BLE001 - a live feed never settles: go on with what is shown
        pass


def _landed_in_origin(page, url: str) -> bool:
    return _origin(page.url) == _origin(url)


def goto(page, url: str, *, wait_until: str = "domcontentloaded", timeout_ms: int = 10000):
    """``page.goto(url)``, falling back to in-app routing for apps that do not serve their inner paths."""
    origin = _origin(url)
    entry = _entries.get(origin, "")
    if entry:  # decided: this app is opened at its entry page
        response = route_in_app(page, url, entry, timeout_ms)
        if response is not None:
            return response
        if _landed_in_origin(page, url):
            # The app showed another of its pages instead (often its login page after the session expired):
            # keep it, so the caller sees where the app went. Loading the address directly would only meet the
            # server's redirect again, which on such apps leads nowhere.
            return None
        return page.goto(url, wait_until=wait_until)
    if entry is None:
        return page.goto(url, wait_until=wait_until)
    try:
        response = page.goto(url, wait_until=wait_until)
    except Exception as exc:  # noqa: BLE001 - e.g. redirected to an address that refuses the connection
        response, failure = None, exc
    else:
        failure = None
        if _landed(page, url):
            return response
    redirected_to = page.url if failure is None else f"{page.url} ({str(failure).splitlines()[0][:120]})"
    status = response.status if response is not None else None
    for start in candidates(url):
        if start.rstrip("/") == (urlsplit(url).path or "/").rstrip("/"):
            continue
        try:
            routed = route_in_app(page, url, start, timeout_ms)
        except Exception:  # noqa: BLE001 - the entry page itself failed: keep direct loads
            routed = None
        if routed is not None:
            with _lock:
                _entries[origin] = start
                _findings.setdefault(origin, {
                    "entry": start, "example": _route(url), "redirected_to": redirected_to, "status": status})
            return routed
    with _lock:
        _entries.setdefault(origin, None)
    return page.goto(url, wait_until=wait_until)  # the redirect is real: show it as the server answers
