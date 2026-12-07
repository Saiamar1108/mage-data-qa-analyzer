"""Classify raw browser evidence from a test attempt so that not every console error reads as a defect.

Categories:
* application  - the site itself: uncaught JS exceptions, first-party HTTP 4xx/5xx, first-party console errors
* blocked      - requests AutoTest's safety guard aborted, and their side effects (net::ERR_FAILED,
                 "Failed to fetch") - caused by the test harness, not the site
* third_party  - analytics, tracking and other off-site resources failing
* network      - first-party requests that failed at the network level without being blocked
* browser      - browser notices: deprecations, CSP reports, aborted navigations
* framework    - problems in the test harness itself (e.g. a screenshot could not be taken)
"""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from .safety import is_telemetry_url, redact

CATEGORIES = ("application", "blocked", "third_party", "network", "browser", "framework")
_STATUS = re.compile(r"status of (\d{3})")
_BROWSER_NOTICE = re.compile(r"(?i)(deprecat|content security policy|\[report only\]|preload|was preloaded|"
                             r"third-party cookie|samesite|permissions policy|devtools|"
                             r"fedcm|provider's accounts list is empty|identity provider)")  # FedCM: no IdP account in a fresh profile
_FETCH_SIDE_EFFECT = re.compile(r"(?i)(failed to fetch|networkerror|load failed|net::err_failed)")


def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def _short(url: str) -> str:
    p = urlsplit(url or "")
    path = p.path if len(p.path) <= 80 else p.path[:77] + "..."
    return f"{p.hostname or ''}{path}"


def classify(log: dict, origin: str) -> list[dict]:
    """Return de-duplicated events: {category, message, count, detail}."""
    host = _host(origin)
    events: list[tuple[str, str, str]] = []  # (category, message, detail)
    blocked_urls = set()
    for b in log.get("blocked_requests", []):
        if isinstance(b, str):  # artifacts from older runs
            events.append(("blocked", redact(b), "")); continue
        blocked_urls.add(b["url"])
        kind = ("telemetry" if b.get("telemetry") else "application write" if b.get("app_write")
                else "off-site" if not b.get("same_origin") else "request")
        events.append(("blocked", f"{b['method']} {_short(b['url'])} blocked ({kind}): {b['reason']}", kind))
    any_blocked = bool(blocked_urls)
    http_error_urls = set()
    for h in log.get("http_errors", []):
        http_error_urls.add(h["url"])
        same = _host(h["url"]) == host
        if not same:
            events.append(("third_party", f"HTTP {h['status']} from {_short(h['url'])}", "")); continue
        events.append(("application", f"HTTP {h['status']} for {h['method']} {_short(h['url'])}", h.get("resource_type", "")))
    for f in log.get("failed_requests", []):
        if isinstance(f, str):
            continue
        if f["url"] in blocked_urls:
            continue  # the abort we caused: already reported as blocked
        error = f.get("error") or "request failed"
        if _host(f["url"]) != host or is_telemetry_url(f["url"]):
            events.append(("third_party", f"{error} for {_short(f['url'])}", "")); continue
        if "ERR_ABORTED" in error:
            events.append(("browser", f"{error} for {_short(f['url'])} (request cancelled by the browser)", "")); continue
        events.append(("network", f"{error} for {f['method']} {_short(f['url'])}", ""))
    for c in log.get("console", []):
        if isinstance(c, str):
            c = {"type": "log", "text": c, "url": ""}
        if c.get("type") not in ("error", "warning", "assert"):
            continue
        text, url = c.get("text") or "", c.get("url") or ""
        if "Failed to load resource" in text:
            if url in blocked_urls or ("net::ERR_FAILED" in text and any_blocked):
                continue  # console echo of a request we blocked
            if url in http_error_urls:
                continue  # already reported from the response itself
            status = _STATUS.search(text)
            category = "application" if _host(url) == host and status else \
                "third_party" if _host(url) and _host(url) != host else "network"
            events.append((category, f"{text[:160]} ({_short(url)})", "")); continue
        if _FETCH_SIDE_EFFECT.search(text) and any_blocked:
            events.append(("blocked", f"Page script reported '{text[:120]}' after a request was blocked", "side effect"))
            continue
        if _BROWSER_NOTICE.search(text) or c.get("type") == "warning":
            events.append(("browser", text[:200], "")); continue
        if url and _host(url) != host:
            events.append(("third_party", f"{text[:160]} ({_short(url)})", "")); continue
        events.append(("application", f"Console error: {text[:200]}", ""))
    for e in log.get("page_errors", []):
        if e.startswith("screenshot failed"):
            events.append(("framework", e[:200], ""))
        elif _FETCH_SIDE_EFFECT.search(e) and any_blocked:
            events.append(("blocked", f"Uncaught '{e[:120]}' after a request was blocked", "side effect"))
        else:
            events.append(("application", f"Uncaught exception: {e[:200]}", ""))
    counts = Counter(events)
    return [{"category": cat, "message": redact(msg), "detail": detail, "count": n}
            for (cat, msg, detail), n in sorted(counts.items(), key=lambda kv: (CATEGORIES.index(kv[0][0]), -kv[1]))]


def summary(events: list[dict]) -> dict[str, int]:
    out: Counter = Counter()
    for e in events:
        out[e["category"]] += e["count"]
    return dict(out)


def app_writes_blocked(log: dict) -> list[str]:
    return [f"{b['method']} {_short(b['url'])} ({b['reason']})" for b in log.get("blocked_requests", [])
            if isinstance(b, dict) and b.get("app_write")]


_KINDS = [
    ("bot_challenge", re.compile(r"AUTOTEST_BLOCKED\[bot_challenge\]")),
    ("blocked", re.compile(r"AUTOTEST_BLOCKED")),
    ("missing_credential", re.compile(r"Credential \w+ not provided")),
    ("browser_crash", re.compile(r"(?i)AUTOTEST_BROWSER_CRASH|target crashed|page crashed|browser has (been closed|"
                                 r"disconnected)")),
    ("not_run", re.compile(r"Not run: the suite time limit")),
    ("test_timeout", re.compile(r"AUTOTEST_TEST_TIMEOUT")),
    ("http_error", re.compile(r"returned HTTP [45]\d\d")),
    ("network", re.compile(r"net::ERR|ECONN|NS_ERROR")),
    ("timeout", re.compile(r"(?i)Timeout \d+ms exceeded|timed out")),
    ("locator", re.compile(r"(?i)strict mode violation|resolved to \d+ elements")),  # ambiguous locator
    # The generated step itself cannot be performed (e.g. typing letters into a number field): a test-design
    # defect in AutoTest's output, never evidence about the application.
    ("test_design", re.compile(r"Cannot type text into|not an <input>|is not a <select>|Element is not an")),
    ("assertion", re.compile(r"(?i)assert|expected|to_have|to_be")),
]


def failure_kind(message: str) -> str:
    for kind, pattern in _KINDS:
        if pattern.search(message or ""):
            return kind
    return "error" if message else ""
