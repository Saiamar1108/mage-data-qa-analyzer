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
    is_sensitive_input, is_soft_write_text, is_state_changing_url, is_telemetry_url, may_visit_link, redact,
    SAFE_METHODS, TELEMETRY_PATTERN, request_decision, same_origin, write_route_handler,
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
# "full" coverage: explore every page first, then probe every safe control (buttons, checkboxes, options,
# slider keys, field input) and record what visibly changed. Standard runs keep the limits above.
FULL_LIMITS = {"max_elements": 400, "max_triggers": 60, "max_depth": 5, "small_template_group": 6,
               "per_large_template": 2, "max_select_options": 8, "filter_selects": 6, "filter_options": 6,
               "state_share": 0.5}
MAX_EFFECT_TEXTS = 5
_VOLATILE_TEXT = re.compile(r"(?i)\b(ago|just now|seconds?|minutes?|hours?)\b|\d{1,2}:\d{2}")
_KEYS = ("End", "Home")
SPECIAL_CHARS = "!@#$%^&*"
# Same defaults as the generated test suite (config.Settings.context_options overrides both together).
DEFAULT_CONTEXT = {"viewport": {"width": 1280, "height": 800}, "locale": "en-US", "timezone_id": "UTC",
                   "reduced_motion": "reduce"}
_SIMPLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_SAFE_ATTR = re.compile(r"^[\w .:/-]{1,60}$")
stable_attr = locators.stable_attr
_NUMERIC_SEGMENT = re.compile(r"^\d+(\.[a-z0-9]+)?$", re.I)
_ROUTE_FRAGMENT = re.compile(r"^#!?/")
_WORD = re.compile(r"[A-Za-z]{4,}")

# Returns interactive elements inside `root` (an open modal dialog if any, else the document).
_EXTRACT_JS = """
(opts) => {
  const modalOnly = opts.modalOnly, full = opts.full;
  const dialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
    .filter(d => d.getClientRects().length && getComputedStyle(d).visibility !== 'hidden');
  const root = modalOnly && dialogs.length ? dialogs[dialogs.length - 1] : document;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return null; } };
  const out = [];
  const sel = 'a[href], button, input, select, textarea, [role="button"], [role="tab"], [role="menuitem"]'
    + (full ? ', [role="slider"], a:not([href])' : '');
  const nodes = root.querySelectorAll(sel);
  for (const el of nodes) {
    if (el.tagName === 'A' && !el.hasAttribute('href') && el.getAttribute('role') !== 'button'
        && getComputedStyle(el).cursor !== 'pointer') continue;  // an anchor with no href that is not clickable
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
      firstLine: ((el.innerText || '').trim().split('\\n')[0] || '').trim().slice(0, 80),
      ariaLabel: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
      id: el.id || '', name: el.getAttribute('name') || '', testId: el.getAttribute('data-testid') || '',
      dataTest: el.getAttribute('data-test') || el.getAttribute('data-cy') || el.getAttribute('data-qa') || '',
      dataAttr: el.hasAttribute('data-test') ? 'data-test' : (el.hasAttribute('data-cy') ? 'data-cy' : 'data-qa'),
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
      noHref: el.tagName === 'A' && !el.hasAttribute('href'),
      value: (['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) && type !== 'password')
        ? (el.tagName === 'SELECT' ? (el.selectedOptions[0] ? el.selectedOptions[0].text.trim() : '') : el.value)
        : (el.getAttribute('role') === 'slider' ? (el.getAttribute('aria-valuenow') || '') : null),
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
    if role == "slider":
        return "slider"
    if role in ("tab", "menuitem", "button") or c.get("noHref"):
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
    no_role = c.get("noHref") and c["roleAttr"] != "button"  # <a> without href has no link/button role
    out: list[LocatorSpec] = []
    if c["testId"] and stable_attr(c["testId"]):
        out.append(LocatorSpec(strategy="test_id", value=c["testId"]))
    if c.get("dataTest") and _SAFE_ATTR.match(c["dataTest"]) and stable_attr(c["dataTest"]):
        out.append(LocatorSpec(strategy="css", value=f'[{c["dataAttr"]}="{c["dataTest"]}"]'))
    if kind == "slider" and name:
        out.append(LocatorSpec(strategy="role", role="slider", value=name))
    if kind in ("link", "button") and name and not no_role:
        # counters such as "Cart (0)" change after an action: match any number
        out.append(LocatorSpec(strategy="role", role=role, value=name, name_pattern=locators.counter_pattern(name)))
        first = c.get("firstLine") or ""
        if kind == "link" and not c["ariaLabel"] and first and first != name and len(first) >= 3:
            # Cards: the accessible name also holds image alt text and nested buttons ("Compare"), so it
            # differs from the visible text. Anchor on the first visible line (the product name) instead.
            out.append(LocatorSpec(strategy="role", role="link", value=first,
                                   name_pattern="^" + re.escape(first) + r"(\s|$)"))
    if kind not in ("link", "button") and (c["label"] or c["ariaLabel"]):
        out.append(LocatorSpec(strategy="label", value=c["label"] or c["ariaLabel"]))
    if c["placeholder"]:
        out.append(LocatorSpec(strategy="placeholder", value=c["placeholder"]))
    if c["id"] and _SIMPLE_ID.match(c["id"]) and stable_attr(c["id"]):
        out.append(LocatorSpec(strategy="css", value=f"#{c['id']}"))
    if c["name"] and _SIMPLE_ID.match(c["name"]):
        out.append(LocatorSpec(strategy="css", value=f'{c["tag"]}[name="{c["name"]}"]'))
    if no_role and c["text"] and _SAFE_ATTR.match(c["text"]):
        out.append(LocatorSpec(strategy="css", value=f'a:not([href]):text-is("{c["text"]}")'))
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


def _extract(page, screen_id: str, modal_only: bool = False, max_elements: int = MAX_ELEMENTS_PER_SCREEN,
             full: bool = False) -> _Extracted:
    data = page.evaluate(_EXTRACT_JS, {"modalOnly": modal_only, "full": full})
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
        if len(elements) >= max_elements:
            break
    return _Extracted(elements, raw, data)


_LOADING_GONE_JS = """() => ![...document.querySelectorAll(
  '[aria-busy=true], [class*=skeleton], [class*=shimmer], [class*=placeholder], [class*=spinner], [class*=loading]')]
  .some(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0
               && getComputedStyle(e).visibility !== 'hidden'; })"""

_SETTLE_JS = """(o) => new Promise(resolve => {
  let timer = null, done = false;
  const finish = () => { if (!done) { done = true; observer.disconnect(); resolve(true); } };
  const observer = new MutationObserver(muts => {
    // elements added or removed (a grid, results); text-only updates such as clocks and live counters are ignored
    const el = n => n.nodeType === 1;
    if (muts.some(m => [...m.addedNodes].some(el) || [...m.removedNodes].some(el))) {
      clearTimeout(timer); timer = setTimeout(finish, o.quiet);
    }
  });
  observer.observe(document.documentElement, {subtree: true, childList: true});
  timer = setTimeout(finish, o.quiet);
  setTimeout(finish, o.max);
})"""


_TEXTS_JS = """() => {
  const out = [], seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode() && out.length < 1500) {
    const node = walker.currentNode;
    const t = node.textContent.replace(/\\s+/g, ' ').trim();
    if (t.length < 2 || t.length > 80 || seen.has(t)) continue;
    const el = node.parentElement;
    if (!el || !el.getClientRects().length || ['SCRIPT', 'STYLE', 'OPTION', 'NOSCRIPT'].includes(el.tagName)) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || Number(cs.opacity) === 0) continue;
    seen.add(t);
    out.push(t);
  }
  return out;
}"""


def invalid_sample(el: Element) -> str | None:
    """A value the field's own hints say is wrong (email, phone, date, number, postcode), or None."""
    hint = f"{el.label} {el.input_type or ''} {el.locator.value}".casefold()
    if (el.input_type or "") == "email" or "email" in hint or "e-mail" in hint:
        return "not-an-email"
    if (el.input_type or "") == "tel" or re.search(r"phone|mobile|tel\b", hint):
        return "abc"
    if (el.input_type or "") == "date" or re.search(r"date|birth|dob|yyyy", hint):
        return "31-31-1999"
    if re.search(r"post.?code|zip", hint):
        return "!!"
    if (el.input_type or "") == "number" or re.search(r"quantity|qty|number", hint):
        return "-1"
    if el.max_length:
        return "x" * (el.max_length + 1)
    return None


def order_change(before: list[str], after: list[str], noise: set[str]) -> list[list[str]]:
    """[[first, second]] when the action reversed two items: `second` came before `first` and now comes
    after it (a sort). Only texts that occur exactly once on both pages, are not part of other text and do
    not change on their own are used. Empty when nothing was reordered."""
    def usable(texts: list[str]) -> dict[str, int]:
        blob = "\n".join(texts).casefold()
        return {t: i for i, t in enumerate(texts)
                if len(t) >= 3 and re.search(r"[A-Za-z]", t) and t not in noise and not _VOLATILE_TEXT.search(t)
                and blob.count(t.casefold()) == 1}

    was, now = usable(before), usable(after)
    common = sorted(set(was) & set(now), key=now.get)
    for i, first in enumerate(common):  # earliest item that moved ahead of something
        for second in common[i + 1:]:
            if was[second] < was[first]:
                return [[first, second]]
    return []


def value_changes(page_ex: "_Extracted", state_ex: "_Extracted", probed: Element | None = None) -> dict[str, str]:
    """Fields whose value the page changed (e.g. a quantity stepper), keyed by the state's element id.
    The probed control itself is excluded: "I typed X and the field holds X" verifies nothing. Password
    fields never carry values."""
    def ident(e: Element) -> tuple:
        return e.kind, e.label, e.locator.value

    skip = ident(probed) if probed else None

    before = {ident(e): page_ex.raw[e.id].get("value") for e in page_ex.elements}
    out = {}
    for e in state_ex.elements:
        now = state_ex.raw[e.id].get("value")
        was = before.get(ident(e))
        if ident(e) == skip:
            continue
        if e.kind in ("input", "textarea", "select", "slider") and not e.sensitive and now is not None \
                and was is not None and now != was and len(now) <= 80:
            out[e.id] = now
    return out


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
    coverage: str = "standard",
    write_mode: str = "read_only",
) -> list[Screen]:
    out_dir.mkdir(parents=True, exist_ok=True)
    full = coverage == "full"
    max_elements = FULL_LIMITS["max_elements"] if full else MAX_ELEMENTS_PER_SCREEN
    max_triggers = FULL_LIMITS["max_triggers"] if full else MAX_TRIGGERS_PER_PAGE
    max_depth = FULL_LIMITS["max_depth"] if full else MAX_DEPTH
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
    stats = {"template_skipped": 0, "canonical_merged": 0, "fingerprint_merged": 0, "unsafe_links_skipped": 0,
             "write_probes": 0, "probes": 0, "probes_without_effect": 0, "site_wide_skipped": 0}
    challenged = False
    probe_queue: deque[tuple[Screen, _Extracted, int]] = deque()  # full coverage: pages first, probes after
    tried_triggers: set[tuple] = set()  # site-wide controls (chat, menus, filters) are probed once
    template_links: dict[str, set[str]] = {}  # template parent -> distinct URLs seen in links
    blocked_writes: list[str] = []  # writes the read-only guard aborted (a probe that tries one is a write)

    def enqueue(url: str, depth: int, key: str | None = None, via: dict | None = None) -> None:
        parent = _template_parent(url)
        if parent and not via:
            template_links.setdefault(parent, set()).add(screen_key(url))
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
        read_only = write_route_handler(origin, [])  # exploration itself is always read-only
        inflight: set = set()  # fetch/XHR requests not finished yet (full coverage waits for them)
        last_net = [time.monotonic()]

        def guard(route) -> None:
            req = route.request
            if req.method.upper() not in SAFE_METHODS and not is_telemetry_url(req.url) \
                    and request_decision(req.method, req.url, req.resource_type, origin, []):
                blocked_writes.append(f"{req.method} {urlsplit(req.url).path}")
            read_only(route)

        def net_start(req) -> None:
            if req.resource_type in ("fetch", "xhr"):
                inflight.add(req)
                last_net[0] = time.monotonic()

        def net_end(req) -> None:
            if req in inflight:
                inflight.discard(req)
                last_net[0] = time.monotonic()

        def new_page():
            ctx = browser.new_context(**(context_options or DEFAULT_CONTEXT), storage_state=storage_state)
            ctx.route("**/*", guard)
            ctx.on("page", lambda p: p.close() if len(ctx.pages) > 1 else None)  # no popups
            ctx.on("request", net_start)
            ctx.on("requestfinished", net_end)
            ctx.on("requestfailed", net_end)
            pg = ctx.new_page()
            pg.on("dialog", lambda d: d.dismiss())  # confirm()/alert(): always cancel
            pg.set_default_timeout(nav_timeout_ms)
            return ctx, pg

        context, page = new_page()

        def fresh() -> None:
            """Full coverage: a new browser context (same session) for every page and probe, so state that
            one probe leaves in local storage (an opened panel, a chosen language) does not leak into the
            next page or probe."""
            nonlocal context, page
            if not full:
                return
            try:
                context.close()
            except PlaywrightError:
                pass
            inflight.clear()
            context, page = new_page()

        def wait_network_quiet(quiet_ms: int = 500, max_ms: int = 10000) -> None:
            """Until no fetch/XHR has been in flight for `quiet_ms` (bounded: polling feeds never go quiet)."""
            end = time.monotonic() + max_ms / 1000
            while time.monotonic() < end:
                if not inflight and time.monotonic() - last_net[0] >= quiet_ms / 1000:
                    return
                page.wait_for_timeout(100)

        def load(url: str, pg=None):
            pg = pg or page
            response = pg.goto(url, wait_until="domcontentloaded")
            if full:  # live feeds keep the network busy: wait for API answers, then for the content to settle
                try:
                    pg.wait_for_load_state("load", timeout=10000)  # scripts ran: the app has started its requests
                except PlaywrightError:
                    pass
                if pg is page:
                    last_net[0] = time.monotonic()  # quiet is measured from now, not from an earlier page
                    wait_network_quiet(quiet_ms=600)
                try:  # skeleton placeholders / spinners still shown: the data is not on the page yet
                    pg.wait_for_function(_LOADING_GONE_JS, timeout=6000, polling=200)
                except PlaywrightError:
                    pass
                settle_dom(pg, quiet_ms=500, max_ms=8000)
                return response
            try:
                pg.wait_for_load_state("networkidle", timeout=3000)
            except PlaywrightError:
                pass
            return response

        def settle_dom(pg=None, quiet_ms: int = 400, max_ms: int = 4000) -> None:
            """Return once no element was added or removed for `quiet_ms` (bounded by `max_ms`): content
            fetched after load (product grids, filter results) is then on the page."""
            try:
                (pg or page).evaluate(_SETTLE_JS, {"quiet": quiet_ms, "max": max_ms})
            except PlaywrightError:
                pass

        def snapshot(modal: bool, pg=None) -> str:
            pg = pg or page
            try:
                target = pg.locator("dialog[open], [role=dialog]").last if modal else pg.locator("body")
                return redact(target.aria_snapshot())[:4000]
            except PlaywrightError:
                return ""

        def visible_texts(pg=None) -> list[str]:
            try:
                return (pg or page).evaluate(_TEXTS_JS)
            except PlaywrightError:
                return []

        def stable_texts() -> tuple[list[str], set[str]]:
            """Visible text twice, 0.6 s apart: fragments that changed in between (clocks, live feeds) are
            volatile and are never used as expectations."""
            first = visible_texts()
            page.wait_for_timeout(600)
            second = visible_texts()
            return second, set(first) ^ set(second)

        def probe_list(screen: Screen, extracted: _Extracted) -> list[tuple[Element, str, str | None]]:
            out: list[tuple[Element, str, str | None]] = []
            for el in screen.elements:
                raw = extracted.raw[el.id]
                if _is_trigger(el, raw):
                    out.append((el, "click", None))
                    continue
                if not full or el.disabled or el.destructive or el.writes:
                    continue
                if el.kind in ("checkbox", "radio"):
                    out.append((el, "click", None))
                elif el.kind == "select":  # also inside GET forms: single-page apps sort/filter without submitting
                    current = raw.get("value") or ""
                    opts = [o for o in el.options if o and o != current][:FULL_LIMITS["max_select_options"]]
                    out += [(el, "select", o) for o in opts]
                elif el.kind == "slider":
                    out += [(el, "press", k) for k in _KEYS]
                elif el.kind in ("input", "textarea") and (el.input_type or "text") not in ("hidden",):
                    out.append((el, "fill", ""))
                    if not el.sensitive:
                        bad = invalid_sample(el)
                        if bad:
                            out.append((el, "fill", bad))
                        if (el.input_type or "text") in ("text", "search", "email", "tel", "url") \
                                or el.kind == "textarea":
                            out.append((el, "fill", SPECIAL_CHARS))  # QA practice: special characters alone
            return out

        def run_probes(screen: Screen, extracted: _Extracted, depth: int) -> None:
            for trig, action, value in probe_list(screen, extracted)[:max_triggers]:
                if len(screens) >= page_budget or time.monotonic() > deadline:
                    break
                if full and action == "click":
                    ident = (trig.kind, re.sub(r"\d+", "#", (trig.label or "").casefold()), trig.locator.value)
                    if ident in tried_triggers:
                        stats["site_wide_skipped"] += 1
                        continue  # the same control on another page (header, chat, shared filters)
                    tried_triggers.add(ident)
                state_id = f"S{len(screens) + 1:02d}"
                what = {"click": f"'{trig.label}'", "select": f"'{value}' in '{trig.label}'",
                        "press": f"{value} on '{trig.label}'", "fill": f"{value!r} in '{trig.label}'"}[action]
                report(f"Trying {what} on {screen.path} ({len(screens) + 1}/{max_screens})")
                try:
                    fresh()
                    page.goto("about:blank")  # force a fresh document, even for hash routes
                    load(screen.url)
                    before, volatile = stable_texts() if full else ([], set())
                    writes_before = len(blocked_writes)
                    loc = locators.resolve(page, trig.locator)
                    if action == "click":
                        loc.click(timeout=3000)
                    elif action == "select":
                        loc.select_option(label=value, timeout=3000)
                    elif action == "press":
                        loc.press(value, timeout=3000)
                    else:
                        loc.fill(value, timeout=3000)
                        loc.blur(timeout=3000)
                    if full:
                        stats["probes"] += 1
                        page.wait_for_timeout(150)
                        wait_network_quiet(quiet_ms=400, max_ms=6000)
                        settle_dom(quiet_ms=400, max_ms=4000)
                        if len(blocked_writes) > writes_before:
                            # It tried to change server state: not an in-page effect. Generated cases treat it
                            # as a write (approved write mode only), never as a passing UI check.
                            trig.writes = True
                            stats["write_probes"] += 1
                            continue
                    else:
                        page.wait_for_timeout(400)
                    after = normalize_url(page.url)
                    if screen_key(after) != screen_key(screen.url):  # client-side or real navigation
                        if same_origin(after, origin) and action == "click":
                            trigger_targets[trig.id] = screen_key(after)
                            enqueue(after, depth + 1)
                        continue
                    state = _extract(page, state_id, modal_only=True, max_elements=max_elements, full=full)
                    fp = state.fingerprint(screen_key(screen.url).split("#")[0])
                    appeared, disappeared, changes, after_texts, order = [], [], {}, [], []
                    if full:
                        after_texts, volatile_after = stable_texts()
                        noise = volatile | volatile_after
                        appeared, disappeared = text_diff(before, after_texts, noise)
                        changes = value_changes(extracted, state, trig)
                        order = order_change(before, after_texts, noise) if not (appeared or disappeared) else []
                        fp = hashlib.sha1("|".join([fp, *appeared, *disappeared, *sorted(changes.values()),
                                                    *(x for pair in order for x in pair),
                                                    action, value or ""]).encode()).hexdigest()[:16]
                        before_ids = {(e.kind, e.label) for e in screen.elements}
                        revealed = [e for e in state.elements if (e.kind, e.label) not in before_ids]
                        for e in revealed:  # links that only a menu shows (e.g. a categories dropdown) are pages too
                            if e.kind == "link" and e.href and same_origin(e.href, origin):
                                if may_visit_link(e.label, e.href):
                                    enqueue(e.href, depth + 1)
                                else:
                                    stats["unsafe_links_skipped"] += 1
                        if not (appeared or disappeared or changes or revealed or order):
                            stats["probes_without_effect"] += 1
                            continue
                    if fp == screen.fingerprint or fp in fingerprints or not state.elements:
                        continue  # nothing new (or a state we already have)
                    shot = out_dir / f"{state_id}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    screens.append(Screen(
                        id=state_id, url=screen.url, path=screen.path, title=page.title(),
                        status_code=screen.status_code, headings=state.headings or screen.headings,
                        elements=state.elements, screenshot=shot.name, aria_snapshot=snapshot(state.modal),
                        kind="state", parent_id=screen.id, entry=[trig.id], trigger_label=trig.label,
                        fingerprint=fp, trigger_action=action, trigger_value=value,
                        texts=after_texts[:800], appeared=appeared, disappeared=disappeared, value_changes=changes,
                        order=order,
                    ))
                    fingerprints[fp] = state_id
                    if action == "click":
                        trig.target_screen_id = state_id
                    if full and action == "click" and appeared and len(screens) < page_budget:
                        second_click(screen, trig, loc, state_id, appeared, writes_before)
                except PlaywrightError as exc:
                    log.info("Trigger %s failed: %s", trig.id, str(exc).splitlines()[0][:120])

        def second_click(screen: Screen, trig: Element, loc, state_id: str, appeared: list[str],
                         writes_before: int) -> None:
            """Collapse / expand: click the same control again. Text the first click showed and the second
            click removed is recorded as an observed state, so 'clicking twice hides it again' is testable."""
            try:
                loc.click(timeout=3000)
                page.wait_for_timeout(150)
                wait_network_quiet(quiet_ms=400, max_ms=6000)
                settle_dom(quiet_ms=400, max_ms=4000)
                if len(blocked_writes) > writes_before or screen_key(normalize_url(page.url)) != screen_key(screen.url):
                    return
                gone = [t for t in appeared if page.get_by_text(t, exact=False).count() == 0]
                if not gone:
                    return
                tid = f"S{len(screens) + 1:02d}"
                again = _extract(page, tid, modal_only=True, max_elements=max_elements, full=full)
                if not again.elements:
                    return
                shot = out_dir / f"{tid}.png"
                page.screenshot(path=str(shot), full_page=True)
                fp = hashlib.sha1(f"{state_id}|again|{'|'.join(gone)}".encode()).hexdigest()[:16]
                screens.append(Screen(
                    id=tid, url=screen.url, path=screen.path, title=page.title(), status_code=screen.status_code,
                    headings=again.headings or screen.headings, elements=again.elements, screenshot=shot.name,
                    kind="state", parent_id=state_id, entry=[trig.id], trigger_label=trig.label, fingerprint=fp,
                    trigger_action="click", disappeared=gone[:MAX_EFFECT_TEXTS],
                ))
                fingerprints[fp] = tid
                stats["toggles"] = stats.get("toggles", 0) + 1
            except PlaywrightError as exc:
                log.info("Second click on %s failed: %s", trig.id, str(exc).splitlines()[0][:120])

        def text_diff(before: list[str], after: list[str], noise: set[str]) -> tuple[list[str], list[str]]:
            """Text that a check can rely on: shown after and not before (and the reverse), not a fragment of
            other text (Playwright text matching is substring-based), not changing on its own, and verified
            in the live page: appeared text is visible, disappeared text is not in the DOM at all."""
            blob_before = "\n".join(before).casefold()
            blob_after = "\n".join(after).casefold()
            before_set, after_set = set(before), set(after)
            appeared, disappeared = [], []
            for t in after:
                low = t.casefold()
                if t in before_set or t in noise or low in blob_before or _VOLATILE_TEXT.search(t):
                    continue
                if blob_after.count(low) != 1 or not re.search(r"[A-Za-z0-9]", t):
                    continue
                try:
                    if page.get_by_text(t, exact=False).first.is_visible():
                        appeared.append(t)
                except PlaywrightError:
                    pass
                if len(appeared) >= MAX_EFFECT_TEXTS:
                    break
            for t in before:
                low = t.casefold()
                if t in after_set or t in noise or low in blob_after or _VOLATILE_TEXT.search(t):
                    continue
                if not re.search(r"[A-Za-z]", t):
                    continue
                try:
                    if page.get_by_text(t, exact=False).count() == 0:
                        disappeared.append(t)
                except PlaywrightError:
                    pass
                if len(disappeared) >= MAX_EFFECT_TEXTS:
                    break
            return appeared, disappeared

        # Approved write mode keeps room for the states that only appear after an approved write (e.g. a cart
        # with items); otherwise static pages use up the budget and those states are never tested.
        page_budget = max(1, max_screens - (MAX_SETUP_ACTIONS if write_scope else 0))
        # Full coverage keeps part of the budget for control probes so pages cannot crowd them out, and
        # probes run only once every reachable page is queued or explored (pages first).
        page_cap = page_budget - (int(page_budget * FULL_LIMITS["state_share"]) if full else 0)
        try:
            while (queue or deferred or probe_queue) and len(screens) < page_budget:
                if time.monotonic() > deadline:
                    warn.append(f"Exploration time budget ({time_budget_s}s) reached; {len(queue)} URLs and "
                                f"{len(probe_queue)} pages' controls not visited.")
                    break
                if probe_queue and (not queue or len(screens) >= page_cap):
                    probe_screen, probe_extracted, probe_depth = probe_queue.popleft()
                    run_probes(probe_screen, probe_extracted, probe_depth)
                    continue
                if not queue and not deferred:
                    break
                url, depth, via = queue.popleft() if queue else deferred.popleft()
                screen_id = f"S{len(screens) + 1:02d}"
                report(f"Exploring {url} ({len(screens) + 1}/{max_screens})")
                screen = Screen(id=screen_id, url=url, path=_route_path(url), via=via)
                extracted = None
                try:
                    fresh()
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
                        extracted = _extract(page, screen_id, max_elements=max_elements, full=full)
                        canonical = extracted.canonical if extracted.canonical and same_origin(extracted.canonical, origin) else None
                        if canonical and not via:
                            ckey = screen_key(canonical)
                            target = next((x for x in screens if x.id == key_to_screen.get(ckey)), None)
                            # An alias differs only in its query (tracking/sort parameters) or has the same
                            # content. A different path with different content is a single-page app whose
                            # <link rel=canonical> still names the previous route: not an alias.
                            plausible = target is not None and (
                                urlsplit(canonical).path == urlsplit(final).path
                                or target.fingerprint == extracted.fingerprint(final_key.split("#")[0]))
                            if ckey != final_key and ckey in key_to_screen and plausible:  # alias of a page we have
                                key_to_screen[screen_key(url)] = key_to_screen[ckey]
                                stats["canonical_merged"] += 1
                                continue
                            if urlsplit(canonical).path == urlsplit(final).path:  # a stale SPA canonical names another route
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
                            group = len(template_links.get(parent, ()))
                            limit = MAX_PER_TEMPLATE if not full else (
                                group if group <= FULL_LIMITS["small_template_group"] else FULL_LIMITS["per_large_template"])
                            if templates[screen.template] >= max(1, limit):
                                stats["template_skipped"] += 1
                                continue  # another instance of a template we already cover
                            templates[screen.template] += 1
                        screen.aria_snapshot = snapshot(False)
                        if full:
                            screen.texts = visible_texts()[:800]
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

                if screen.error or depth >= max_depth:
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
                if full:
                    probe_queue.append((screen, extracted, depth))
                else:
                    run_probes(screen, extracted, depth)
        finally:
            context.close()

        if write_scope and not challenged and len(screens) < max_screens:
            _discover_write_states(browser, screens, origin, write_scope, out_dir, key_to_screen, fingerprints,
                                   storage_state, max_screens, deadline, nav_timeout_ms, report, warn, load, snapshot,
                                   context_options)
        if write_mode == "test_env" and not challenged:
            from . import lifecycle  # create -> edit -> delete with AutoTest's own records only

            found = lifecycle.discover(browser, screens, origin, context_options=context_options or DEFAULT_CONTEXT,
                                       storage_state=storage_state, load=load, report=report, warn=warn,
                                       deadline=deadline + 120, telemetry=TELEMETRY_PATTERN)
            report(f"Test environment: {found} add/edit/delete flow(s) observed")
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
