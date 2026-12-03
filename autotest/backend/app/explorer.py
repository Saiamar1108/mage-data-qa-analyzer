"""Deterministic, safe website exploration with Playwright.

Two kinds of screens are discovered:

* **pages** - reached by GET navigation to a same-origin URL (including client-side hash routes);
* **states** - reached from a page by clicking one safe trigger (tab, menu button, modal opener,
  client-side navigation button). They are recorded with ``parent_id`` + ``entry`` so tests and
  generated code can reproduce them.

Safety: requests are read-only (non-GET, off-origin documents and payment providers are aborted),
form submit buttons and destructive/payment/logout controls are never clicked, browser dialogs are
dismissed and popups closed. Loops are bounded by URL-pattern keys, element fingerprints, a cap on
triggers per page, max screens and a time budget.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from . import locators
from .models import Element, LocatorSpec, Screen
from .safety import is_destructive_text, is_sensitive_input, read_only_route_handler, redact, same_origin

log = logging.getLogger(__name__)

MAX_DEPTH = 3
MAX_ELEMENTS_PER_SCREEN = 40
MAX_TRIGGERS_PER_PAGE = 10
DEFAULT_TIME_BUDGET_S = 240
_SIMPLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_NUMERIC_SEGMENT = re.compile(r"^\d+(\.[a-z0-9]+)?$", re.I)
_ROUTE_FRAGMENT = re.compile(r"^#!?/")

# Returns interactive elements inside `root` (an open modal dialog if any, else the document).
_EXTRACT_JS = """
(modalOnly) => {
  const dialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
    .filter(d => d.getClientRects().length && getComputedStyle(d).visibility !== 'hidden');
  const root = modalOnly && dialogs.length ? dialogs[dialogs.length - 1] : document;
  const out = [];
  const nodes = root.querySelectorAll('a[href], button, input, select, textarea, [role="button"], [role="tab"], [role="menuitem"]');
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const rects = el.getClientRects();
    if (!rects.length || getComputedStyle(el).visibility === 'hidden') continue;
    const labels = el.labels ? Array.from(el.labels).map(l => l.innerText.trim()).filter(Boolean) : [];
    const rawHref = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
    out.push({
      tag: el.tagName.toLowerCase(), type, roleAttr: el.getAttribute('role') || '',
      text: (el.innerText || (['submit','button','reset'].includes(type) ? el.value : '') || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
      ariaLabel: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
      id: el.id || '', name: el.getAttribute('name') || '', testId: el.getAttribute('data-testid') || '',
      label: labels[0] || '', href: el.tagName === 'A' ? el.href : null,
      inPageHref: rawHref === '#' || rawHref.startsWith('javascript:'),
      isSubmit: (el.tagName === 'BUTTON' || el.tagName === 'INPUT') && el.type === 'submit' && !!el.form,
      required: !!el.required, minLength: el.minLength > 0 ? el.minLength : null,
      maxLength: el.maxLength > 0 ? el.maxLength : null, pattern: el.getAttribute('pattern'),
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [],
    });
  }
  return {items: out, modal: dialogs.length > 0,
          headings: Array.from(root.querySelectorAll('h1, h2, h3')).filter(h => h.getClientRects().length)
                         .map(h => h.innerText.trim()).filter(Boolean).slice(0, 10)};
}
"""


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


# ---- element extraction ------------------------------------------------------------
def _kind(c: dict) -> str | None:
    tag, typ, role = c["tag"], c["type"], c["roleAttr"]
    if role in ("tab", "menuitem", "button"):
        return "button"
    if tag == "a":
        return "link"
    if tag == "button" or typ in ("submit", "button", "reset", "image"):
        return "button"
    if tag in ("select", "textarea"):
        return tag
    if tag == "input":
        if typ == "checkbox":
            return "checkbox"
        if typ == "radio":
            return "radio"
        if typ == "file":
            return None  # uploads are out of scope
        return "input"
    return None


def _candidates(c: dict, kind: str) -> list[LocatorSpec]:
    name = c["ariaLabel"] or c["text"]
    role = c["roleAttr"] if c["roleAttr"] in ("tab", "menuitem") else kind
    out: list[LocatorSpec] = []
    if c["testId"]:
        out.append(LocatorSpec(strategy="test_id", value=c["testId"]))
    if kind in ("link", "button") and name:
        out.append(LocatorSpec(strategy="role", role=role, value=name))
    if kind not in ("link", "button") and (c["label"] or c["ariaLabel"]):
        out.append(LocatorSpec(strategy="label", value=c["label"] or c["ariaLabel"]))
    if c["placeholder"]:
        out.append(LocatorSpec(strategy="placeholder", value=c["placeholder"]))
    if c["id"] and _SIMPLE_ID.match(c["id"]):
        out.append(LocatorSpec(strategy="css", value=f"#{c['id']}"))
    if c["name"] and _SIMPLE_ID.match(c["name"]):
        out.append(LocatorSpec(strategy="css", value=f'{c["tag"]}[name="{c["name"]}"]'))
    return out


class _Extracted:
    def __init__(self, elements: list[Element], raw: dict[str, dict], modal: bool, headings: list[str]):
        self.elements, self.raw, self.modal, self.headings = elements, raw, modal, headings

    def fingerprint(self, key: str) -> str:
        parts = sorted(f"{e.kind}:{e.label}" for e in self.elements)
        blob = "|".join([key, str(self.modal), *self.headings[:3], *parts])
        return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _extract(page, screen_id: str, modal_only: bool = False) -> _Extracted:
    data = page.evaluate(_EXTRACT_JS, modal_only)
    elements: list[Element] = []
    raw: dict[str, dict] = {}
    for c in data["items"]:
        kind = _kind(c)
        if not kind:
            continue
        spec = None
        for candidate in _candidates(c, kind):
            try:
                if locators.resolve(page, candidate).count() == 1:
                    spec = candidate
                    break
            except PlaywrightError:
                continue
        if spec is None:
            continue  # no stable, unique locator: skip rather than guess
        label = c["label"] or c["ariaLabel"] or c["text"] or c["placeholder"] or c["name"] or c["id"]
        input_type = c["type"] or None
        el = Element(
            id=f"{screen_id}-E{len(elements) + 1:02d}",
            kind=kind, label=label, input_type=input_type, locator=spec,
            href=None if c["inPageHref"] else c["href"],
            required=c["required"], min_length=c["minLength"], max_length=c["maxLength"],
            pattern=c["pattern"], options=c["options"],
            destructive=kind in ("link", "button") and is_destructive_text(label, c["href"]),
            sensitive=input_type == "password" or is_sensitive_input(c["name"], c["id"], label),
        )
        elements.append(el)
        raw[el.id] = c
        if len(elements) >= MAX_ELEMENTS_PER_SCREEN:
            break
    return _Extracted(elements, raw, data["modal"], data["headings"])


def _is_trigger(el: Element, c: dict) -> bool:
    """Safe to click during exploration: non-submit, non-destructive, stays in the page."""
    if el.destructive or el.kind != "button" and not (el.kind == "link" and c["inPageHref"]):
        return False
    return not c["isSubmit"]


# ---- exploration -------------------------------------------------------------------
def explore(
    start_url: str,
    origin: str,
    out_dir: Path,
    max_screens: int = 15,
    nav_timeout_ms: int = 15000,
    progress: Callable[[str], None] | None = None,
    storage_state: dict[str, Any] | None = None,
    login_url: str | None = None,
    warnings: list[str] | None = None,
    interact: bool = True,
    time_budget_s: int = DEFAULT_TIME_BUDGET_S,
) -> list[Screen]:
    out_dir.mkdir(parents=True, exist_ok=True)
    report = progress or (lambda _m: None)
    warn = warnings if warnings is not None else []
    screens: list[Screen] = []
    key_to_screen: dict[str, str] = {}
    fingerprints: dict[str, str] = {}  # fingerprint -> screen id
    trigger_targets: dict[str, str] = {}  # element id -> url key it navigated to
    queued_keys = {screen_key(start_url)}
    queue: deque[tuple[str, int]] = deque([(normalize_url(start_url), 0)])
    login_key = screen_key(login_url) if login_url else None
    deadline = time.monotonic() + time_budget_s

    def enqueue(url: str, depth: int) -> None:
        key = screen_key(url)
        if same_origin(url, origin) and key not in queued_keys:
            queued_keys.add(key)
            queue.append((normalize_url(url), depth))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800}, storage_state=storage_state)
        context.route("**/*", read_only_route_handler(origin))
        context.on("page", lambda p: p.close() if len(context.pages) > 1 else None)  # no popups
        page = context.new_page()
        page.on("dialog", lambda d: d.dismiss())  # confirm()/alert(): always cancel
        page.set_default_timeout(nav_timeout_ms)

        def load(url: str):
            response = page.goto(url, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=3000)
            except PlaywrightError:
                pass
            return response

        def snapshot(modal: bool) -> str:
            try:
                target = page.locator("dialog[open], [role=dialog]").last if modal else page.locator("body")
                return redact(target.aria_snapshot())[:4000]
            except PlaywrightError:
                return ""

        try:
            while queue and len(screens) < max_screens:
                if time.monotonic() > deadline:
                    warn.append(f"Exploration time budget ({time_budget_s}s) reached; {len(queue)} URLs not visited.")
                    break
                url, depth = queue.popleft()
                screen_id = f"S{len(screens) + 1:02d}"
                report(f"Exploring {url} ({len(screens) + 1}/{max_screens})")
                screen = Screen(id=screen_id, url=url, path=_route_path(url))
                extracted = None
                try:
                    response = load(url)
                    final = normalize_url(page.url)
                    if not same_origin(final, origin):
                        log.info("Skipping %s: redirected off-origin", url)
                        continue
                    final_key = screen_key(final)
                    if login_key and final_key == login_key and screen_key(url) != login_key:
                        warn.append(f"{_route_path(url)} redirected to the login page: "
                                    "session missing or expired; this screen was not explored.")
                    if final_key != screen_key(url) and final_key in key_to_screen:
                        key_to_screen[screen_key(url)] = key_to_screen[final_key]
                        continue  # redirect onto a screen we already have
                    screen.url, screen.path = final, _route_path(final)
                    screen.status_code = response.status if response else None
                    screen.title = page.title()
                    if screen.status_code and screen.status_code >= 400:
                        screen.error = f"HTTP {screen.status_code}"
                        screen.headings = [h.strip() for h in page.locator("h1, h2").all_inner_texts() if h.strip()][:10]
                    else:
                        extracted = _extract(page, screen_id)
                        screen.elements, screen.headings = extracted.elements, extracted.headings
                        screen.fingerprint = extracted.fingerprint(final_key.split("#")[0])
                        if screen.fingerprint in fingerprints:  # same content under another URL
                            key_to_screen[screen_key(url)] = fingerprints[screen.fingerprint]
                            continue
                        screen.aria_snapshot = snapshot(False)
                    shot = out_dir / f"{screen_id}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    screen.screenshot = shot.name
                except PlaywrightError as exc:
                    screen.error = f"Navigation failed: {str(exc).splitlines()[0][:200]}"
                screens.append(screen)
                key_to_screen[screen_key(url)] = key_to_screen[screen_key(screen.url)] = screen_id
                if screen.fingerprint:
                    fingerprints[screen.fingerprint] = screen_id

                if screen.error or depth >= MAX_DEPTH:
                    continue
                for el in screen.elements:
                    if el.kind == "link" and el.href and not el.destructive:
                        enqueue(el.href, depth + 1)

                if not interact or extracted is None:
                    continue
                triggers = [e for e in screen.elements if _is_trigger(e, extracted.raw[e.id])][:MAX_TRIGGERS_PER_PAGE]
                for trig in triggers:
                    if len(screens) >= max_screens or time.monotonic() > deadline:
                        break
                    state_id = f"S{len(screens) + 1:02d}"
                    report(f"Trying '{trig.label}' on {screen.path} ({len(screens) + 1}/{max_screens})")
                    try:
                        page.goto("about:blank")  # force a fresh document, even for hash routes
                        load(screen.url)
                        locators.resolve(page, trig.locator).click(timeout=3000)
                        page.wait_for_timeout(400)
                        after = normalize_url(page.url)
                        if screen_key(after) != screen_key(screen.url):  # client-side or real navigation
                            if same_origin(after, origin):
                                trigger_targets[trig.id] = screen_key(after)
                                enqueue(after, depth + 1)
                            continue
                        state = _extract(page, state_id, modal_only=True)
                        fp = state.fingerprint(screen_key(screen.url).split("#")[0])
                        if fp == screen.fingerprint or fp in fingerprints or not state.elements:
                            continue  # nothing new (or a state we already have)
                        shot = out_dir / f"{state_id}.png"
                        page.screenshot(path=str(shot), full_page=True)
                        screens.append(Screen(
                            id=state_id, url=screen.url, path=screen.path, title=page.title(),
                            status_code=screen.status_code, headings=state.headings or screen.headings,
                            elements=state.elements, screenshot=shot.name, aria_snapshot=snapshot(state.modal),
                            kind="state", parent_id=screen.id, entry=[trig.id], trigger_label=trig.label,
                            fingerprint=fp,
                        ))
                        fingerprints[fp] = state_id
                        trig.target_screen_id = state_id
                    except PlaywrightError as exc:
                        log.info("Trigger %s failed: %s", trig.id, str(exc).splitlines()[0][:120])
        finally:
            context.close()
            browser.close()

    # second pass: links and navigation triggers -> discovered screen ids (traceability)
    for screen in screens:
        for el in screen.elements:
            if el.id in trigger_targets:
                el.target_screen_id = key_to_screen.get(trigger_targets[el.id])
            elif el.kind == "link" and el.href and same_origin(el.href, origin):
                el.target_screen_id = key_to_screen.get(screen_key(el.href))
    return screens
