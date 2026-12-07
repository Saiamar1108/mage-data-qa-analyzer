"""Deterministic, safe website exploration with Playwright.

Three kinds of screens are discovered:

* **pages** - reached by GET navigation to a same-origin URL (including client-side hash routes and
  GET forms such as search, which are expanded into a results URL and a no-results URL);
* **states** - reached from a page by clicking one safe trigger (tab, menu button, modal opener,
  client-side navigation button). Recorded with ``parent_id`` + ``entry`` so tests can reproduce them;
* **write states** (approved write mode only) - a page as it looks after one approved write, e.g. the
  cart after "Add to cart". Recorded with ``setup`` so tests can reproduce them.

Safety: requests are read-only (non-GET, off-origin documents and payment providers are aborted),
form submit buttons and destructive/payment/logout controls are never clicked, links to
state-changing URLs (``/cart/change?quantity=0``, ``/logout``) are never followed, browser dialogs are
dismissed and popups closed. Bot challenges stop exploration (never bypassed). Loops and wasted
budget are bounded by URL-pattern keys, canonical URLs, structural templates, element fingerprints,
a cap on triggers per page, max screens and a time budget.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from . import locators
from .egress import EgressProxy, summarize_blocked
from .models import Element, LocatorSpec, Screen
from .safety import (
    BOT_CHALLENGE_JS, in_write_scope, is_bot_challenge, is_destructive_text, is_hard_blocked_url,
    is_sensitive_input, is_soft_write_text, is_state_changing_url, may_visit_link, redact, same_origin,
    write_route_handler,
)

log = logging.getLogger(__name__)

MAX_DEPTH = 3
MAX_ELEMENTS_PER_SCREEN = 40
MAX_TRIGGERS_PER_PAGE = 10
MAX_PER_TEMPLATE = 1  # pages sharing a structural template (e.g. product pages) explored per template
MAX_SETUP_ACTIONS = 2  # approved writes performed during exploration (write mode only)
GLOBAL_NAV_SHARE = 0.6  # a link on >= 60% of pages (and >= 3 pages) is global navigation
NO_RESULTS_TERM = "zzqx-no-match-4821"
MAX_FILTER_SELECTS = 2  # filter/sort selects expanded per form
MAX_FILTER_OPTIONS = 2  # options tried per select (besides the one already selected)
DEFAULT_TIME_BUDGET_S = 240
# Same defaults as the generated test suite (config.Settings.context_options overrides both together).
DEFAULT_CONTEXT = {"viewport": {"width": 1280, "height": 800}, "locale": "en-US", "timezone_id": "UTC",
                   "reduced_motion": "reduce"}
_SIMPLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_NUMERIC_SEGMENT = re.compile(r"^\d+(\.[a-z0-9]+)?$", re.I)
_ROUTE_FRAGMENT = re.compile(r"^#!?/")
_WORD = re.compile(r"[A-Za-z]{4,}")

# Returns interactive elements inside `root` (an open modal dialog if any, else the document).
_EXTRACT_JS = """
(modalOnly) => {
  const dialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
    .filter(d => d.getClientRects().length && getComputedStyle(d).visibility !== 'hidden');
  const root = modalOnly && dialogs.length ? dialogs[dialogs.length - 1] : document;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return null; } };
  const out = [];
  const nodes = root.querySelectorAll('a[href], button, input, select, textarea, [role="button"], [role="tab"], [role="menuitem"]');
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const rects = el.getClientRects();
    if (!rects.length || getComputedStyle(el).visibility === 'hidden') continue;
    const labels = el.labels ? Array.from(el.labels).map(l => l.innerText.trim()).filter(Boolean) : [];
    const rawHref = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
    const form = el.form || null;
    out.push({
      tag: el.tagName.toLowerCase(), type, roleAttr: el.getAttribute('role') || '',
      text: (el.innerText || (['submit','button','reset'].includes(type) ? el.value : '') || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
      ariaLabel: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
      id: el.id || '', name: el.getAttribute('name') || '', testId: el.getAttribute('data-testid') || '',
      label: labels[0] || '', href: el.tagName === 'A' ? el.href : null,
      inPageHref: rawHref === '#' || rawHref.startsWith('javascript:'),
      isSubmit: (el.tagName === 'BUTTON' || el.tagName === 'INPUT') && el.type === 'submit' && !!form,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      formAction: form ? abs(form.getAttribute('action') || location.href) : null,
      formMethod: form ? (form.getAttribute('method') || 'get').toLowerCase() : null,
      required: !!el.required, minLength: el.minLength > 0 ? el.minLength : null,
      maxLength: el.maxLength > 0 ? el.maxLength : null, pattern: el.getAttribute('pattern'),
      minValue: el.tagName === 'INPUT' && el.min !== '' && !isNaN(Number(el.min)) ? Number(el.min) : null,
      maxValue: el.tagName === 'INPUT' && el.max !== '' && !isNaN(Number(el.max)) ? Number(el.max) : null,
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [],
    });
  }
  // GET forms expanded into result URLs: search boxes (one text field) and filter forms (selects only)
  const getForms = [];
  for (const f of root.querySelectorAll('form')) {
    if ((f.getAttribute('method') || 'get').toLowerCase() !== 'get') continue;
    // only search-like forms: exactly one visible field, and it is a search box
    const visible = Array.from(f.elements).filter(e => ['INPUT', 'SELECT', 'TEXTAREA'].includes(e.tagName)
      && !['hidden', 'submit', 'button', 'reset', 'image'].includes((e.type || '').toLowerCase()) && e.getClientRects().length);
    const hidden = Array.from(f.elements).filter(e => e.type === 'hidden' && e.name).map(e => [e.name, e.value]);
    // filter/sort forms: only selects, with a submit button (a select that reloads on change is not submitted)
    const selects = visible.filter(e => e.tagName === 'SELECT' && e.name && !e.multiple);
    if (selects.length && selects.length === visible.length && selects.length <= 3
        && f.querySelector('button[type="submit"], button:not([type]), input[type="submit"]')) {
      getForms.push({kind: 'filter', action: abs(f.getAttribute('action') || location.href), hidden,
        selects: selects.map(s => ({name: s.name,
          label: (s.labels && s.labels[0] ? s.labels[0].innerText.trim() : '') || s.getAttribute('aria-label') || s.name,
          options: Array.from(s.options).map(o => ({value: o.value, text: o.text.trim(), selected: o.selected}))}))});
      continue;
    }
    const fields = visible.filter(e => e.tagName === 'INPUT' && e.name && ['text', 'search'].includes(e.type));
    if (visible.length !== 1 || fields.length !== 1) continue;
    const hint = [fields[0].type, fields[0].name, fields[0].getAttribute('placeholder'), fields[0].getAttribute('aria-label'),
                  f.getAttribute('role'), f.getAttribute('action'), f.id].join(' ').toLowerCase();
    if (!/search|\bq\b|query|keyword|find/.test(hint) && fields[0].type !== 'search') continue;
    getForms.push({kind: 'search', action: abs(f.getAttribute('action') || location.href), field: fields[0].name, hidden,
                   fieldLabel: fields[0].getAttribute('placeholder') || fields[0].getAttribute('aria-label') || fields[0].name});
  }
  const canonical = document.querySelector('link[rel="canonical"]');
  return {items: out, modal: dialogs.length > 0, getForms, canonical: canonical ? canonical.href : null,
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


def _template_parent(url: str) -> str | None:
    """'/products/grey-jacket' -> '/products'. Root-level pages are never merged by template."""
    segments = [s for s in urlsplit(url).path.split("/") if s]
    if len(segments) < 2:
        return None
    return "/" + "/".join(segments[:-1])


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
        # counters such as "Cart (0)" change after an action: match any number
        out.append(LocatorSpec(strategy="role", role=role, value=name, name_pattern=locators.counter_pattern(name)))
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
    def __init__(self, elements: list[Element], raw: dict[str, dict], data: dict):
        self.elements, self.raw = elements, raw
        self.modal, self.headings = data["modal"], data["headings"]
        self.get_forms, self.canonical = data.get("getForms", []), data.get("canonical")

    def fingerprint(self, key: str) -> str:
        parts = sorted(f"{e.kind}:{e.label}:{e.disabled}" for e in self.elements)
        blob = "|".join([key, str(self.modal), *self.headings[:3], *parts])
        return hashlib.sha1(blob.encode()).hexdigest()[:16]

    def structure(self) -> str:
        """Content-independent shape: form controls, their state and where their forms post."""
        parts = []
        for e in self.elements:
            if e.kind == "link":
                continue
            action = re.sub(r"\d+", "{n}", urlsplit(e.form_action).path) if e.form_action else ""
            multi = "multi" if e.kind == "select" and len(e.options) > 1 else ""
            parts.append(f"{e.kind}:{e.input_type or ''}:{e.disabled}:{e.form_method or ''}:{action}:{multi}")
        return hashlib.sha1("|".join(sorted(parts)).encode()).hexdigest()[:12]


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
        href = None if c["inPageHref"] else c["href"]
        clickable = kind in ("link", "button")
        writes = (
            (c["isSubmit"] and c["formMethod"] == "post")
            or (kind == "link" and is_state_changing_url(href))
            or (kind == "button" and not c["isSubmit"] and is_soft_write_text(label))
        )
        el = Element(
            id=f"{screen_id}-E{len(elements) + 1:02d}",
            kind=kind, label=label, input_type=input_type, locator=spec, href=href,
            required=c["required"], min_length=c["minLength"], max_length=c["maxLength"],
            pattern=c["pattern"], min_value=c["minValue"], max_value=c["maxValue"], options=c["options"], disabled=bool(c["disabled"]),
            destructive=clickable and (is_destructive_text(label, href) or bool(href and is_hard_blocked_url(href))),
            sensitive=input_type == "password" or is_sensitive_input(c["name"], c["id"], label),
            writes=bool(writes), form_action=c["formAction"], form_method=c["formMethod"],
        )
        elements.append(el)
        raw[el.id] = c
        if len(elements) >= MAX_ELEMENTS_PER_SCREEN:
            break
    return _Extracted(elements, raw, data)


def _is_trigger(el: Element, c: dict) -> bool:
    """Safe to click during exploration: non-submit, non-destructive, non-writing, stays in the page."""
    if el.destructive or el.writes or el.disabled:
        return False
    if el.kind != "button" and not (el.kind == "link" and c["inPageHref"]):
        return False
    return not c["isSubmit"]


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
    write_scope: list[str] | None = None,
    seed_paths: list[str] | None = None,
    context_options: dict[str, Any] | None = None,
) -> list[Screen]:
    out_dir.mkdir(parents=True, exist_ok=True)
    report = progress or (lambda _m: None)
    warn = warnings if warnings is not None else []
    screens: list[Screen] = []
    key_to_screen: dict[str, str] = {}
    fingerprints: dict[str, str] = {}  # fingerprint -> screen id
    templates: Counter = Counter()  # template key -> pages explored
    trigger_targets: dict[str, str] = {}  # element id -> url key it navigated to
    form_targets: dict[str, list[str]] = {}  # GET form action path -> screen ids reached through it
    expanded_forms: set[tuple[str, str]] = set()
    queued_keys = {screen_key(start_url)}
    queue: deque[tuple[str, int, dict | None]] = deque([(normalize_url(start_url), 0, None)])
    deferred: deque[tuple[str, int, dict | None]] = deque()  # filter variants, after all distinct pages
    for path in seed_paths or []:
        url = origin + "/" + path.lstrip("/")
        if same_origin(url, origin) and screen_key(url) not in queued_keys and may_visit_link(None, url):
            queued_keys.add(screen_key(url))
            queue.append((normalize_url(url), 1, None))
    login_key = screen_key(login_url) if login_url else None
    deadline = time.monotonic() + time_budget_s
    stats = {"template_skipped": 0, "canonical_merged": 0, "fingerprint_merged": 0, "unsafe_links_skipped": 0}
    challenged = False

    def enqueue(url: str, depth: int, key: str | None = None, via: dict | None = None) -> None:
        key = key or screen_key(url)
        if same_origin(url, origin) and key not in queued_keys:
            queued_keys.add(key)
            # Search result/no-results pages exercise a real feature (the form) rather than one more static link,
            # so they go ahead of ordinary links and are not the first casualties of the screen budget. Filter
            # results are variants of a page already seen: they are explored only once every distinct page
            # has been visited and budget remains.
            if via and via.get("kind") == "filter":
                deferred.append((normalize_url(url), depth, via))
            else:
                (queue.appendleft if via else queue.append)((normalize_url(url), depth, via))

    # Every browser connection goes through the egress proxy: route handlers do not see redirect hops.
    egress = EgressProxy.for_origin(origin)
    with egress, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, proxy=egress.playwright_proxy())
        context = browser.new_context(**(context_options or DEFAULT_CONTEXT), storage_state=storage_state)
        context.route("**/*", write_route_handler(origin, []))  # exploration itself is always read-only
        context.on("page", lambda p: p.close() if len(context.pages) > 1 else None)  # no popups
        page = context.new_page()
        page.on("dialog", lambda d: d.dismiss())  # confirm()/alert(): always cancel
        page.set_default_timeout(nav_timeout_ms)

        def load(url: str, pg=None):
            pg = pg or page
            response = pg.goto(url, wait_until="domcontentloaded")
            try:
                pg.wait_for_load_state("networkidle", timeout=3000)
            except PlaywrightError:
                pass
            return response

        def snapshot(modal: bool, pg=None) -> str:
            pg = pg or page
            try:
                target = pg.locator("dialog[open], [role=dialog]").last if modal else pg.locator("body")
                return redact(target.aria_snapshot())[:4000]
            except PlaywrightError:
                return ""

        # Approved write mode keeps room for the states that only appear after an approved write (e.g. a cart
        # with items); otherwise static pages use up the budget and those states are never tested.
        page_budget = max(1, max_screens - (MAX_SETUP_ACTIONS if write_scope else 0))
        try:
            while (queue or deferred) and len(screens) < page_budget:
                if time.monotonic() > deadline:
                    warn.append(f"Exploration time budget ({time_budget_s}s) reached; {len(queue)} URLs not visited.")
                    break
                url, depth, via = queue.popleft() if queue else deferred.popleft()
                screen_id = f"S{len(screens) + 1:02d}"
                report(f"Exploring {url} ({len(screens) + 1}/{max_screens})")
                screen = Screen(id=screen_id, url=url, path=_route_path(url), via=via)
                extracted = None
                try:
                    response = load(url)
                    if is_bot_challenge(page.evaluate(BOT_CHALLENGE_JS)):
                        challenged = True
                        warn.append(f"{_route_path(url)} showed a bot-protection challenge (CAPTCHA / 'verify you are "
                                    "human'). Exploration stopped; AutoTest never bypasses these. Ask the site owner "
                                    "to allowlist the test runner or use a staging environment.")
                        break
                    final = normalize_url(page.url)
                    if not same_origin(final, origin):
                        log.info("Skipping %s: redirected off-origin", url)
                        continue
                    final_key = screen_key(final)
                    if login_key and final_key == login_key and screen_key(url) != login_key:
                        warn.append(f"{_route_path(url)} redirected to the login page: "
                                    "session missing or expired; this screen was not explored.")
                    if final_key != screen_key(url) and final_key in key_to_screen and not via:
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
                        canonical = extracted.canonical if extracted.canonical and same_origin(extracted.canonical, origin) else None
                        if canonical and not via:
                            ckey = screen_key(canonical)
                            if ckey != final_key and ckey in key_to_screen:  # alias of a page we have
                                key_to_screen[screen_key(url)] = key_to_screen[ckey]
                                stats["canonical_merged"] += 1
                                continue
                            screen.canonical = canonical
                            queued_keys.add(ckey)
                        screen.elements, screen.headings = extracted.elements, extracted.headings
                        screen.fingerprint = extracted.fingerprint(final_key.split("#")[0])
                        if screen.fingerprint in fingerprints and not via:  # same content under another URL
                            key_to_screen[screen_key(url)] = fingerprints[screen.fingerprint]
                            stats["fingerprint_merged"] += 1
                            continue
                        parent = _template_parent(canonical or final)
                        if parent and not via:
                            screen.template = f"{parent}|{extracted.structure()}"
                            if templates[screen.template] >= MAX_PER_TEMPLATE:
                                stats["template_skipped"] += 1
                                continue  # another instance of a template we already cover
                            templates[screen.template] += 1
                        screen.aria_snapshot = snapshot(False)
                    shot = out_dir / f"{screen_id}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    screen.screenshot = shot.name
                except PlaywrightError as exc:
                    screen.error = f"Navigation failed: {str(exc).splitlines()[0][:200]}"
                screens.append(screen)
                for k in {screen_key(url), screen_key(screen.url)} if not via else set():
                    key_to_screen[k] = screen_id
                if screen.canonical:
                    key_to_screen[screen_key(screen.canonical)] = screen_id
                if screen.fingerprint:
                    fingerprints[screen.fingerprint] = screen_id
                if via:
                    form_targets.setdefault(via["form_action"], []).append(screen_id)

                if screen.error or depth >= MAX_DEPTH:
                    continue
                for el in screen.elements:
                    if el.kind == "link" and el.href and same_origin(el.href, origin):
                        if may_visit_link(el.label, el.href):
                            enqueue(el.href, depth + 1)
                        else:
                            stats["unsafe_links_skipped"] += 1

                if extracted is None:
                    continue
                for form in extracted.get_forms:  # GET forms: search (results + no-results) and filters
                    action = form["action"]
                    path = urlsplit(action).path or "/"
                    kind = form.get("kind", "search")
                    if not action or not same_origin(action, origin) or (kind, path) in expanded_forms:
                        continue
                    expanded_forms.add((kind, path))
                    if kind == "filter":
                        for target, via in _filter_targets(form, path, screen.id):
                            enqueue(target, depth + 1, key=f"{screen_key(target)}#filter:{via['field']}={via['value']}",
                                    via=via)
                        continue
                    term = _search_term(screen, origin)
                    for value, tag in ((term, "results"), (NO_RESULTS_TERM, "no-results")):
                        if not value:
                            continue
                        query = urlencode([*(tuple(pair) for pair in form["hidden"]), (form["field"], value)])  # JSON lists -> tuples
                        target = urlunsplit((*urlsplit(action)[:3], query, ""))
                        enqueue(target, depth + 1, key=f"{screen_key(target)}#{tag}",
                                via={"form_action": path, "field": form["field"], "field_label": form["fieldLabel"],
                                     "value": value, "kind": tag, "from_screen": screen.id})

                if not interact:
                    continue
                triggers = [e for e in screen.elements if _is_trigger(e, extracted.raw[e.id])][:MAX_TRIGGERS_PER_PAGE]
                for trig in triggers:
                    if len(screens) >= page_budget or time.monotonic() > deadline:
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

        if write_scope and not challenged and len(screens) < max_screens:
            _discover_write_states(browser, screens, origin, write_scope, out_dir, key_to_screen, fingerprints,
                                   storage_state, max_screens, deadline, nav_timeout_ms, report, warn, load, snapshot,
                                   context_options)
        browser.close()

    if egress.blocked:
        warn.append(f"The egress guard refused {len(egress.blocked)} connection(s) to internal or link-local "
                    "addresses during exploration (SSRF protection): " + "; ".join(summarize_blocked(egress.blocked)))
    if deferred:
        warn.append(f"Screen budget reached before {len(deferred)} filter/sort result(s) were explored; "
                    "those filter options have no tests.")
    if stats["template_skipped"] or stats["canonical_merged"]:
        warn.append(f"Discovery de-duplication: {stats['canonical_merged']} alias URLs merged by canonical link, "
                    f"{stats['fingerprint_merged']} by identical content, {stats['template_skipped']} pages skipped "
                    "as further instances of an already-explored template.")
    if stats["unsafe_links_skipped"]:
        warn.append(f"{stats['unsafe_links_skipped']} links to state-changing, logout or blocked URLs were not followed.")

    # second pass: links, navigation triggers and GET forms -> discovered screen ids (traceability)
    by_id = {s.id: s for s in screens}
    for screen in screens:
        for el in screen.elements:
            if el.id in trigger_targets:
                el.target_screen_id = key_to_screen.get(trigger_targets[el.id])
            elif el.kind == "link" and el.href and same_origin(el.href, origin) and not el.target_screen_id:
                el.target_screen_id = key_to_screen.get(screen_key(el.href))
            elif el.kind == "button" and el.form_method == "get" and el.form_action:
                targets = form_targets.get(urlsplit(el.form_action).path or "/", [])
                el.target_screen_id = next((t for t in targets if by_id[t].via and by_id[t].via.get("kind") == "results"),
                                           None)
    _mark_global_nav(screens)
    return screens


def _discover_write_states(browser, screens, origin, write_scope, out_dir, key_to_screen, fingerprints,
                           storage_state, max_screens, deadline, nav_timeout_ms, report, warn, load, snapshot,
                           context_options=None) -> None:
    """Approved write mode: perform up to MAX_SETUP_ACTIONS in-scope writes (one per template), each in a
    fresh browser context, and record pages whose content changed as reproducible write states."""
    performed, seen_templates = 0, set()
    for screen in list(screens):
        if performed >= MAX_SETUP_ACTIONS or len(screens) >= max_screens or time.monotonic() > deadline:
            break
        if screen.kind != "page" or screen.error or (screen.template or screen.path) in seen_templates:
            continue
        action = next((e for e in screen.elements
                       if e.writes and e.kind == "button" and not e.disabled and not e.destructive
                       and e.form_action and in_write_scope(e.form_action, origin, write_scope)), None)
        if action is None:
            continue
        seen_templates.add(screen.template or screen.path)
        performed += 1
        report(f"Approved write: '{action.label}' on {screen.path}")
        context = browser.new_context(**(context_options or DEFAULT_CONTEXT), storage_state=storage_state)
        context.route("**/*", write_route_handler(origin, write_scope))
        page = context.new_page()
        page.on("dialog", lambda d: d.dismiss())
        page.set_default_timeout(nav_timeout_ms)
        try:
            load(screen.url, page)
            links_js = "() => Array.from(document.querySelectorAll('a[href]')).map(a => [a.href, a.innerText.trim()])"
            before = dict(page.evaluate(links_js))
            locators.resolve(page, action.locator).click(timeout=5000)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except PlaywrightError:
                pass
            page.wait_for_timeout(500)
            after_links = dict(page.evaluate(links_js))
            targets = [normalize_url(page.url)] if screen_key(page.url) != screen_key(screen.url) else []
            targets += [normalize_url(h) for h, text in after_links.items()
                        if h in before and before[h] != text and same_origin(h, origin) and may_visit_link(text, h)]
            for target in dict.fromkeys(targets):
                if len(screens) >= max_screens:
                    break
                state_id = f"S{len(screens) + 1:02d}"
                load(target, page)
                state = _extract(page, state_id)
                fp = state.fingerprint(screen_key(target))
                if fp in fingerprints or not state.elements:
                    continue
                shot = out_dir / f"{state_id}.png"
                page.screenshot(path=str(shot), full_page=True)
                original = key_to_screen.get(screen_key(target))
                screens.append(Screen(
                    id=state_id, url=target, path=_route_path(target), title=page.title(), status_code=200,
                    headings=state.headings, elements=state.elements, screenshot=shot.name,
                    aria_snapshot=snapshot(False, page), kind="state", parent_id=original,
                    trigger_label=f"after '{action.label}' on {screen.id}", fingerprint=fp,
                    setup=[{"screen_id": screen.id, "element_id": action.id}],
                ))
                fingerprints[fp] = state_id
                warn.append(f"Approved write state {state_id}: {_route_path(target)} after '{action.label}' "
                            f"on {screen.id} ({screen.path}).")
        except PlaywrightError as exc:
            warn.append(f"Approved write '{action.label}' on {screen.path} failed: {str(exc).splitlines()[0][:150]}")
        finally:
            context.close()
