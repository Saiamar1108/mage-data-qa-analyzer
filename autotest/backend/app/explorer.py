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
import os
import re
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from . import approute, browserstate, dates, locators, masking, samples, tlspin
from .egress import EgressProxy, summarize_blocked
from .models import Element, Screen
from .safety import (
    BOT_CHALLENGE_JS, in_write_scope, is_bot_challenge, is_telemetry_url, may_visit_link, redact,
    SAFE_METHODS, TELEMETRY_PATTERN, request_decision, same_origin, write_route_handler,
)

# Split out of this module; re-exported here so `from app.explorer import ...` keeps working.
from .extraction import (  # noqa: F401
    _VOLATILE_TEXT, MAX_ELEMENTS_PER_SCREEN, _extract, _Extracted, _is_trigger, invalid_sample, order_change,
    value_changes,
)
from .steps import evidence_text
from .pagewait import (  # noqa: F401
    _LOADING_GONE_JS, _SETTLE_JS, _TEXTS_JS, NetTracker, wait_quiet, wait_quiet_many,
)
from .sitemap import (  # noqa: F401
    GLOBAL_NAV_SHARE, MAX_FILTER_OPTIONS, MAX_FILTER_SELECTS, _filter_targets, _mark_global_nav, _route_path,
    _search_term, _template_parent, normalize_url, screen_key,
)

log = logging.getLogger(__name__)

MAX_DEPTH = 3
MAX_TRIGGERS_PER_PAGE = 10
MAX_PER_TEMPLATE = 1  # pages sharing a structural template (e.g. product pages) explored per template
MAX_SETUP_ACTIONS = 2  # approved writes performed during exploration (write mode only)
NO_RESULTS_TERM = "zzqx-no-match-4821"
DEFAULT_TIME_BUDGET_S = 240
MAX_RELOGINS = 3  # sign-ins again per exploration when the session expires
# Full coverage: actions from a page to the deepest state whose newly shown controls are tried in turn
# (menu -> submenu -> item; wizard step 1 -> Next -> step 2 -> Next -> step 3).
MAX_CHAIN = max(1, min(8, int(os.environ.get("AUTOTEST_MAX_CHAIN", "3") or 3)))
# "full" coverage: explore every page first, then probe every safe control (buttons, checkboxes, options,
# slider keys, field input) and record what visibly changed. Standard runs keep the limits above.
FULL_LIMITS = {"max_elements": 400, "max_triggers": 60, "max_depth": 5, "small_template_group": 6,
               "per_large_template": 2, "max_select_options": 8, "filter_selects": 6, "filter_options": 6,
               "state_share": 0.5}
MAX_EFFECT_TEXTS = 5
_KEYS = ("End", "Home")
SPECIAL_CHARS = "!@#$%^&*"
# Same defaults as the generated test suite (config.Settings.context_options overrides both together).
DEFAULT_CONTEXT = {"viewport": {"width": 1280, "height": 800}, "locale": "en-US", "timezone_id": "UTC",
                   "reduced_motion": "reduce"}


def _on_own_thread(fn: Callable[[], Any]) -> Any:
    """Run `fn` on a thread of its own and wait for it: Playwright's sync API cannot start a second browser on a
    thread that is already driving one. An exception counts as no result."""
    import threading

    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - reported as a failed sign-in, never with its values
            log.info("Signing in again failed: %s", type(exc).__name__)

    t = threading.Thread(target=run, daemon=True, name="autotest-relogin")
    t.start()
    t.join(180)
    return box.get("value")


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
    probe_workers: int | None = None,
    gaps: dict[str, Any] | None = None,
    api_log: Any = None,
    relogin: Callable[[], dict[str, Any] | None] | None = None,
) -> list[Screen]:
    """`gaps`, when given, is filled with what exploring did not reach (see `_coverage_gaps`), so a run can say
    which pages and controls have no tests instead of staying silent about its limits. `api_log` (an
    `infra.ApiLog`) records the API requests the application makes while it is explored. `relogin`, when the
    session has a saved credential, signs in again and returns the new storage state (None if that failed): a
    page that redirects to the login page is then retried once with the fresh session."""
    out_dir.mkdir(parents=True, exist_ok=True)
    full = coverage == "full"
    # full coverage: control probes loaded and observed side by side, each in its own browser context
    workers = max(1, min(8, probe_workers or int(os.getenv("AUTOTEST_EXPLORE_WORKERS", "0") or 0)
                         or min(4, os.cpu_count() or 1)))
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
    relogged: set[str] = set()  # pages retried after signing in again (a second redirect is not an expiry)
    relogins = 0
    stop_reason: str | None = None  # time_limit | bot_challenge (screen_limit is worked out at the end)
    missed: dict[str, Any] = {"unsafe_links": {}, "template_skipped": {}, "login_redirects": [], "off_origin": [],
                              "depth_limited": {}, "element_capped": [], "trigger_capped": [], "unprobed": {},
                              "failed_probes": {}, "sampled": [],
                              "no_locator": [], "foreign_frames": {}, "no_sample": {}, "deeper_states": {}}
    probe_queue: deque[tuple[Screen, _Extracted, int]] = deque()  # full coverage: pages first, probes after
    pending_probes: deque[tuple] = deque()  # probes of a page taken from probe_queue and not tried yet
    tried_triggers: set[tuple] = set()  # site-wide controls (chat, menus, filters) are probed once
    template_links: dict[str, set[str]] = {}  # template parent -> distinct URLs seen in links
    blocked_writes: list[str] = []  # writes the read-only guard aborted (a probe that tries one is a write)
    sample_dir = samples.write_all(out_dir / "samples") if full and interact else out_dir  # upload probes
    drag_targets: dict[str, Element] = {}  # element id -> element, for drag probes
    depth_of: dict[str, int] = {}  # state id -> link depth of its page
    next_fills: dict[str, dict[str, str]] = {}  # "Next" button id -> field id -> value filled before clicking it
    fields: dict[str, Element] = {}  # field id -> field, for those fills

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
        browser = pw.chromium.launch(headless=True, proxy=egress.playwright_proxy(), args=tlspin.launch_args(origin))
        read_only = write_route_handler(origin, [])  # exploration itself is always read-only
        net = NetTracker(kinds=("fetch", "xhr"))  # API requests not finished yet (full coverage waits for them)

        def guard(route) -> None:
            req = route.request
            if req.method.upper() not in SAFE_METHODS and not is_telemetry_url(req.url) \
                    and request_decision(req.method, req.url, req.resource_type, origin, []):
                blocked_writes.append(f"{req.method} {urlsplit(req.url).path}")
            read_only(route)

        def new_page():
            ctx = browser.new_context(**(context_options or DEFAULT_CONTEXT), storage_state=storage_state)
            browserstate.apply(ctx, storage_state)
            ctx.route("**/*", guard)
            ctx.on("page", lambda p: p.close() if len(ctx.pages) > 1 else None)  # no popups
            net.attach(ctx)
            if api_log is not None:
                api_log.attach(ctx)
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
            net.reset()
            context, page = new_page()

        def load(url: str, pg=None):
            pg = pg or page
            response = approute.goto(pg, url)  # in-app routing when the server only serves the app's entry page
            if full:  # live feeds keep the network busy: wait for API answers, then for the content to settle
                try:
                    pg.wait_for_load_state("load", timeout=10000)  # scripts ran: the app has started its requests
                except PlaywrightError:
                    pass
                if pg is page:
                    net.last = time.monotonic()  # quiet is measured from now, not from an earlier page
                # API answers (bounded: polling feeds never go quiet) and the content they render, at once
                wait_quiet(pg, net if pg is page else None, net_ms=600, dom_ms=500, net_max_ms=10000, dom_max_ms=8000)
                waited = time.monotonic()
                try:  # skeleton placeholders / spinners still shown: the data is not on the page yet
                    pg.wait_for_function(_LOADING_GONE_JS, timeout=6000, polling=200)
                except PlaywrightError:
                    pass
                if time.monotonic() - waited > 0.25:  # it had to wait for them: let the data finish rendering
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

        def wait_loaded(pg=None) -> None:
            """An action that reloads data ("Loading..." over the page): wait for the result before reading it, or
            values the reload fills in later look like effects of whatever is tried next."""
            pg = pg or page
            waited = time.monotonic()
            try:
                pg.wait_for_function(_LOADING_GONE_JS, timeout=6000, polling=200)
            except PlaywrightError:
                pass
            if time.monotonic() - waited > 0.25:
                settle_dom(pg, quiet_ms=500, max_ms=8000)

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

        def probe_list(screen: Screen, extracted: _Extracted) -> list[tuple[Element, str, str | None]]:
            out: list[tuple[Element, str, str | None]] = []
            dragged: set[int | None] = set()
            only = getattr(extracted, "only", None)  # a state: only what it newly shows is tried again
            for el in screen.elements:
                if only is not None and el.id not in only:
                    continue
                raw = extracted.raw[el.id]
                trigger = _is_trigger(el, raw)
                if trigger:
                    out.append((el, "click", None))
                # A step of a multi-step form: fill it the way a user would, then press Next. Also for a Next that
                # submits a GET form (the result page is explored); one that posts is a write and never pressed.
                if full and el.kind == "button" and samples.NEXT_TEXT.search(el.label or "") \
                        and not (el.disabled or el.destructive or el.writes):
                    fills = step_fills(screen, el)
                    if fills:
                        next_fills[el.id] = fills
                        out.append((el, "fill_click", None))
                if trigger:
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
                elif el.kind == "file":  # an accepted sample, and a wrong type when the field limits types
                    good, wrong = samples.pick(el.accept)
                    if not good:
                        missed["no_sample"].setdefault(f"{screen.path} '{el.label}'", el.accept or "")
                    out += [(el, "upload", name) for name in (good, wrong) if name]
                elif el.kind == "draggable" and el.drag_group not in dragged:
                    # one drag per list: the first item onto the second; kept only if the order visibly changes
                    dragged.add(el.drag_group)
                    peer = next((e for e in screen.elements if e.kind == "draggable" and e.id != el.id
                                 and e.drag_group == el.drag_group and not e.disabled), None)
                    if peer:
                        drag_targets[peer.id] = peer
                        out.append((el, "drag", peer.id))
                elif el.kind in ("input", "textarea") and (el.input_type or "text") not in ("hidden",) \
                        and not el.readonly:  # a read-only field (e.g. a date picker's text box) takes no typing
                    out.append((el, "fill", ""))
                    good_date = dates.valid_sample(el)
                    if good_date:  # a date in the field's own format: does the (custom) picker take it?
                        out.append((el, "fill", good_date))
                    if not el.sensitive:
                        bad = invalid_sample(el)
                        if bad:
                            out.append((el, "fill", bad))
                        if (el.input_type or "text") in ("text", "search", "email", "tel", "url") \
                                or el.kind == "textarea":
                            out.append((el, "fill", SPECIAL_CHARS))  # QA practice: special characters alone
            return out

        def step_fills(screen: Screen, button: Element) -> dict[str, str]:
            """Harmless valid values for the visible fields of the button's own form (or, outside any form, of
            the fields outside forms): passwords, files and fields AutoTest cannot fill sensibly are left alone."""
            out: dict[str, str] = {}
            for f in screen.elements:
                if f.kind not in ("input", "textarea", "select", "checkbox") or f.form_action != button.form_action:
                    continue
                if (f.input_type or "text") in ("hidden", "submit", "button", "reset", "image"):
                    continue
                value = samples.field_value(f)
                if value is not None:
                    out[f.id] = value
                    fields[f.id] = f
            return out

        def fill_in(pg, f: Element, value: str) -> None:
            loc = locators.resolve(pg, f.locator)
            if f.kind == "select":
                loc.select_option(label=value, timeout=3000)
            elif f.kind == "checkbox":
                loc.check(timeout=3000)
            else:
                loc.fill(value, timeout=3000)
                loc.blur(timeout=3000)

        def describe_probe(trig: Element, action: str, value: str | None) -> str:
            return {"click": f"'{trig.label}'",
                    "fill_click": f"filling the form, then '{trig.label}'", "select": f"'{value}' in '{trig.label}'",
                    "press": f"{value} on '{trig.label}'", "fill": f"{value!r} in '{trig.label}'",
                    "upload": f"file {value} in '{trig.label}'",
                    "drag": f"dragging '{trig.label}' onto '{drag_targets[value].label if value in drag_targets else value}'"}[action]

        def act(pg, trig: Element, action: str, value: str | None):
            loc = locators.resolve(pg, trig.locator)
            if action == "click":
                loc.click(timeout=3000)
            elif action == "select":
                loc.select_option(label=value, timeout=3000)
            elif action == "press":
                loc.press(value, timeout=3000)
            elif action == "drag":  # a reorder the server saves is a write: the guard aborts it like any other
                loc.drag_to(locators.resolve(pg, drag_targets[value].locator), timeout=3000)
            elif action == "upload":  # selecting a file is client-side; an upload request is caught by the guard
                loc.set_input_files(str(sample_dir / value), timeout=3000)
            elif action == "fill_click":  # a request the step sends is caught by the guard like any other write
                for fid, v in next_fills[trig.id].items():
                    fill_in(pg, fields[fid], v)
                loc.click(timeout=3000)
            else:
                loc.fill(value, timeout=3000)
                loc.blur(timeout=3000)
            return loc

        def capped_probes(screen: Screen, extracted: _Extracted) -> list[tuple[Element, str, str | None]]:
            todo = probe_list(screen, extracted)
            if len(todo) > max_triggers:
                missed["trigger_capped"].append({"path": screen.path, "controls": len(todo), "tried": max_triggers})
            return todo[:max_triggers]

        def run_probes(screen: Screen, extracted: _Extracted, depth: int) -> None:
            """Standard coverage: menus, tabs and other triggers, one after another on the same page."""
            todo = capped_probes(screen, extracted)
            for i, (trig, action, value) in enumerate(todo):
                if len(screens) >= page_budget or time.monotonic() > deadline:
                    missed["unprobed"][screen.path] = missed["unprobed"].get(screen.path, 0) + len(todo) - i
                    break
                state_id = f"S{len(screens) + 1:02d}"
                report(f"Trying {describe_probe(trig, action, value)} on {screen.path} ({len(screens) + 1}/{max_screens})")
                try:
                    page.goto("about:blank")  # force a fresh document, even for hash routes
                    load(screen.url)
                    act(page, trig, action, value)
                    page.wait_for_timeout(400)
                    wait_loaded(page)
                    after = normalize_url(page.url)
                    if screen_key(after) != screen_key(screen.url):  # client-side or real navigation
                        if same_origin(after, origin) and action == "click":
                            trigger_targets[trig.id] = screen_key(after)
                            enqueue(after, depth + 1)
                        continue
                    state = _extract(page, state_id, modal_only=True, max_elements=max_elements, full=full)
                    fp = state.fingerprint(screen_key(screen.url).split("#")[0])
                    if fp == screen.fingerprint or fp in fingerprints or not state.elements:
                        continue  # nothing new (or a state we already have)
                    shot = out_dir / f"{state_id}.png"
                    masking.screenshot(page, shot, full_page=True)
                    screens.append(Screen(
                        id=state_id, url=screen.url, path=screen.path, title=page.title(),
                        status_code=screen.status_code, headings=state.headings or screen.headings,
                        elements=state.elements, screenshot=shot.name, aria_snapshot=snapshot(state.modal),
                        kind="state", parent_id=screen.id, entry=[trig.id], trigger_label=trig.label,
                        fingerprint=fp, trigger_action=action, trigger_value=value,
                    ))
                    fingerprints[fp] = state_id
                    if action == "click":
                        trig.target_screen_id = state_id
                except PlaywrightError as exc:
                    log.info("Trigger %s failed: %s", trig.id, str(exc).splitlines()[0][:120])
                    probe_failed(screen, trig, exc)

        def probe_failed(screen: Screen, trig: Element, exc) -> None:
            """A control whose try could not run (page did not load, click timed out...): it was not tested, and
            the report says so instead of dropping it."""
            gap = missed["failed_probes"].setdefault(screen.path, {"path": screen.path, "controls": set(),
                                                                   "reason": str(exc).splitlines()[0][:140]})
            gap["controls"].add(trig.label or trig.id)

        def open_probe_page() -> dict:
            """A browser context of its own for one probe (same session), with its own record of the API requests
            in flight and of the writes the read-only guard refused, so side-by-side probes never mix them up."""
            slot: dict = {"blocked": [], "net": NetTracker(kinds=("fetch", "xhr"))}

            def guard_one(route) -> None:
                req = route.request
                if req.method.upper() not in SAFE_METHODS and not is_telemetry_url(req.url) \
                        and request_decision(req.method, req.url, req.resource_type, origin, []):
                    slot["blocked"].append(f"{req.method} {urlsplit(req.url).path}")
                    blocked_writes.append(f"{req.method} {urlsplit(req.url).path}")
                read_only(route)

            ctx = browser.new_context(**(context_options or DEFAULT_CONTEXT), storage_state=storage_state)
            browserstate.apply(ctx, storage_state)
            slot["ctx"] = ctx
            ctx.route("**/*", guard_one)
            ctx.on("page", lambda p: p.close() if len(ctx.pages) > 1 else None)  # no popups
            slot["net"].attach(ctx)
            if api_log is not None:
                api_log.attach(ctx)
            pg = ctx.new_page()
            pg.on("dialog", lambda d: d.dismiss())  # confirm()/alert(): always cancel
            pg.set_default_timeout(nav_timeout_ms)
            slot["pg"] = pg
            return slot

        def next_probe_batch() -> list[tuple]:
            """Up to `workers` probes, in the order a one-at-a-time run would try them. A control seen on another
            page already (header, chat, shared filters) is skipped, as before."""
            batch: list[tuple] = []
            while len(batch) < workers:
                if not pending_probes:
                    if not probe_queue:
                        break
                    p_screen, p_extracted, p_depth = probe_queue.popleft()
                    pending_probes.extend((p_screen, p_extracted, p_depth, *t)
                                          for t in capped_probes(p_screen, p_extracted))
                    continue
                task = pending_probes.popleft()
                trig, action = task[3], task[4]
                if action == "click":
                    ident = (trig.kind, re.sub(r"\d+", "#", (trig.label or "").casefold()), trig.locator.value)
                    if ident in tried_triggers:
                        stats["site_wide_skipped"] += 1
                        continue
                    tried_triggers.add(ident)
                batch.append(task)
            return batch

        def sample_texts(slots: list[dict], first: str, second: str, volatile: str) -> None:
            """Visible text of every page twice, at least 0.6 s apart (one shared pause): fragments that changed
            in between (clocks, live feeds) are volatile and never used as expectations."""
            for sl in slots:
                sl[first] = visible_texts(sl["pg"])
            if slots:
                slots[0]["pg"].wait_for_timeout(600)
            for sl in slots:
                sl[second] = visible_texts(sl["pg"])
                sl[volatile] = set(sl[first]) ^ set(sl[second])

        def run_probe_batch(batch: list[tuple]) -> None:
            """Full coverage: each probe in a fresh context of its own, several side by side. Loading, settling,
            the 0.6 s text samples and the wait after the action overlap; every page still meets every wait on
            its own. Results are then taken in the batch's order, exactly as one probe after another would be:
            state ids, duplicate checks, the screen budget and newly revealed links are decided there."""
            slots: list[dict] = []
            try:
                for task in batch:
                    screen, _ex, _d, trig, action, value = task
                    report(f"Trying {describe_probe(trig, action, value)} on {screen.path} "
                           f"({len(screens) + 1}/{max_screens})")
                    slot = {"task": task, "error": None}
                    slots.append(slot)
                    try:
                        slot.update(open_probe_page())
                        approute.goto(slot["pg"], screen.url)
                    except PlaywrightError as exc:
                        slot["error"] = exc
                live = [sl for sl in slots if not sl["error"]]
                for sl in live:  # scripts ran: the app has started its requests
                    try:
                        sl["pg"].wait_for_load_state("load", timeout=10000)
                    except PlaywrightError:
                        pass
                    sl["net"].last = time.monotonic()  # quiet is measured from now
                wait_quiet_many([(sl["pg"], sl["net"]) for sl in live], net_ms=600, dom_ms=500,
                                net_max_ms=10000, dom_max_ms=8000)
                for sl in live:  # skeleton placeholders / spinners still shown: the data is not on the page yet
                    waited = time.monotonic()
                    try:
                        sl["pg"].wait_for_function(_LOADING_GONE_JS, timeout=6000, polling=200)
                    except PlaywrightError:
                        pass
                    if time.monotonic() - waited > 0.25:
                        settle_dom(sl["pg"], quiet_ms=500, max_ms=8000)
                for sl in live:  # a state: repeat the actions that showed it, and check it is showing
                    if sl["task"][0].kind == "state":
                        problem = replay(sl["pg"], sl["net"], sl["task"][0])
                        if problem:
                            sl["error"] = problem
                live = [sl for sl in live if not sl["error"]]
                sample_texts(live, "_b1", "before", "volatile")
                for sl in live:
                    _screen, _ex, _d, trig, action, value = sl["task"]
                    sl["writes_before"] = len(sl["blocked"])
                    try:
                        sl["loc"] = act(sl["pg"], trig, action, value)
                    except PlaywrightError as exc:
                        sl["error"] = exc
                acted = [sl for sl in live if not sl["error"]]
                stats["probes"] += len(acted)
                if acted:
                    acted[0]["pg"].wait_for_timeout(150)
                    wait_quiet_many([(sl["pg"], sl["net"]) for sl in acted], net_ms=400, dom_ms=400,
                                    net_max_ms=6000, dom_max_ms=4000)
                    for sl in acted:
                        wait_loaded(sl["pg"])
                stay = []
                for sl in acted:
                    screen = sl["task"][0]
                    if len(sl["blocked"]) > sl["writes_before"]:
                        sl["wrote"] = True
                        continue
                    try:
                        sl["after_url"] = normalize_url(sl["pg"].url)
                    except PlaywrightError as exc:
                        sl["error"] = exc
                        continue
                    if screen_key(sl["after_url"]) == screen_key(screen.url):
                        stay.append(sl)
                sample_texts(stay, "_a1", "after_texts", "volatile_after")
                for sl in slots:
                    if len(screens) >= page_budget:
                        break
                    merge_probe(sl)
            finally:
                for sl in slots:
                    try:
                        if sl.get("ctx"):
                            sl["ctx"].close()
                    except PlaywrightError:
                        pass

        def chain(state: Screen) -> list[Screen]:
            """The states from the page to `state`, outermost first."""
            by_id = {s.id: s for s in screens}
            out: list[Screen] = []
            s: Screen | None = state
            while s is not None and s.kind == "state":
                out.append(s)
                s = by_id.get(s.parent_id or "")
            return out[::-1]

        def replay(pg, net: NetTracker, state: Screen) -> str | None:
            """Repeat, on a freshly loaded page, the actions that led to `state`. None when every action worked and
            the page shows what it showed then; otherwise why not (its controls are then not tried)."""
            by_id = {s.id: s for s in screens}
            try:
                for st in chain(state):
                    parent = by_id[st.parent_id]
                    trig = next((e for e in parent.elements if e.id == st.entry[0]), None)
                    if trig is None:
                        return "the control that opened it is gone"
                    for fid, v in st.fills.items():
                        fill_in(pg, fields[fid], v)
                    act(pg, trig, st.trigger_action, st.trigger_value)
                    pg.wait_for_timeout(150)
                    wait_quiet(pg, net, net_ms=400, dom_ms=400, net_max_ms=6000, dom_max_ms=4000)
                    wait_loaded(pg)
                    if screen_key(normalize_url(pg.url)) != screen_key(state.url):
                        return "repeating the steps left the page"
                    if st.appeared and not pg.get_by_text(st.appeared[0], exact=False).first.is_visible():
                        return f"'{st.appeared[0]}' did not show again"
            except PlaywrightError as exc:
                return str(exc).splitlines()[0][:120]
            return None

        def queue_deeper(st: Screen, state: _Extracted, revealed: list[Element], action: str) -> None:
            """Full coverage: try the controls this state newly shows (a submenu, the next step of a form)."""
            if not full or not st.appeared:
                return  # without text that appeared, repeating the steps cannot be checked
            only = {e.id for e in revealed if e.kind != "link"}
            if action == "fill_click":  # the next step's own "Next" usually has the same name as this one's
                only |= {e.id for e in st.elements if e.kind == "button" and samples.NEXT_TEXT.search(e.label or "")}
            if not only:
                return
            if len(chain(st)) >= MAX_CHAIN:
                missed["deeper_states"][st.id] = {"path": st.path, "after": st.trigger_label, "controls": len(only),
                                                  "reason": f"more than {MAX_CHAIN} actions from the page"}
                return
            state.only = only
            probe_queue.append((st, state, depth_of.get(st.id, 0)))

        def merge_probe(sl: dict) -> None:
            screen, extracted, depth, trig, action, value = sl["task"]
            if sl["error"] and screen.kind == "state" and isinstance(sl["error"], str):
                gap = missed["deeper_states"].setdefault(screen.id, {
                    "path": screen.path, "after": screen.trigger_label, "controls": 0,
                    "reason": f"could not repeat the steps to it: {sl['error']}"})
                gap["controls"] += 1
                return
            if sl["error"]:
                log.info("Trigger %s failed: %s", trig.id, str(sl["error"]).splitlines()[0][:120])
                probe_failed(screen, trig, sl["error"])
                return
            if sl.get("wrote"):
                # It tried to change server state: not an in-page effect. Generated cases treat it as a write
                # (approved write mode only), never as a passing UI check.
                trig.writes = True
                stats["write_probes"] += 1
                return
            after = sl["after_url"]
            if screen_key(after) != screen_key(screen.url):  # client-side or real navigation
                if same_origin(after, origin) and action == "click":
                    trigger_targets[trig.id] = screen_key(after)
                    enqueue(after, depth + 1)
                return
            pg = sl["pg"]
            state_id = f"S{len(screens) + 1:02d}"
            try:
                state = _extract(pg, state_id, modal_only=True, max_elements=max_elements, full=full)
                fp = state.fingerprint(screen_key(screen.url).split("#")[0])
                before, after_texts = sl["before"], sl["after_texts"]
                noise = sl["volatile"] | sl["volatile_after"]
                appeared, disappeared = text_diff(before, after_texts, noise, pg)
                changes = value_changes(extracted, state, trig)
                order = order_change(before, after_texts, noise) if not (appeared or disappeared) else []
                filled = next_fills.get(trig.id, {}) if action == "fill_click" else {}
                fp = hashlib.sha1("|".join([fp, *appeared, *disappeared, *sorted(changes.values()),
                                            *(x for pair in order for x in pair),
                                            action, value or "", *(f"{k}={v}" for k, v in sorted(filled.items()))
                                            ]).encode()).hexdigest()[:16]
                before_ids = {(e.kind, e.label) for e in screen.elements}
                revealed = [e for e in state.elements if (e.kind, e.label) not in before_ids]
                for e in revealed:  # links that only a menu shows (e.g. a categories dropdown) are pages too
                    if e.kind == "link" and e.href and same_origin(e.href, origin):
                        if may_visit_link(e.label, e.href):
                            enqueue(e.href, depth + 1)
                        else:
                            stats["unsafe_links_skipped"] += 1
                            missed["unsafe_links"].setdefault(_route_path(e.href), e.label)
                if not (appeared or disappeared or changes or revealed or order):
                    stats["probes_without_effect"] += 1
                    return
                if fp == screen.fingerprint or fp in fingerprints or not state.elements:
                    return  # nothing new (or a state we already have)
                shot = out_dir / f"{state_id}.png"
                masking.screenshot(pg, shot, full_page=True)
                screens.append(Screen(
                    id=state_id, url=screen.url, path=screen.path, title=pg.title(),
                    status_code=screen.status_code, headings=state.headings or screen.headings,
                    elements=state.elements, screenshot=shot.name, aria_snapshot=snapshot(state.modal, pg),
                    kind="state", parent_id=screen.id, entry=[trig.id], trigger_label=trig.label,
                    fingerprint=fp, trigger_action="click" if action == "fill_click" else action,
                    trigger_value=value, fills=dict(filled),
                    texts=after_texts[:800], appeared=appeared, disappeared=disappeared, value_changes=changes,
                    order=order,
                ))
                fingerprints[fp] = state_id
                depth_of[state_id] = depth
                queue_deeper(screens[-1], state, revealed, action)
                if action == "click":
                    trig.target_screen_id = state_id
                if action == "click" and appeared and len(screens) < page_budget:
                    second_click(screen, trig, sl["loc"], state_id, appeared,
                                 lambda: len(sl["blocked"]) > sl["writes_before"], pg, sl["net"])
            except PlaywrightError as exc:
                log.info("Trigger %s failed: %s", trig.id, str(exc).splitlines()[0][:120])
                probe_failed(screen, trig, exc)

        def second_click(screen: Screen, trig: Element, loc, state_id: str, appeared: list[str],
                         wrote: Callable[[], bool], page, net: NetTracker) -> None:
            """Collapse / expand: click the same control again. Text the first click showed and the second
            click removed is recorded as an observed state, so 'clicking twice hides it again' is testable."""
            try:
                loc.click(timeout=3000)
                page.wait_for_timeout(150)
                wait_quiet(page, net, net_ms=400, dom_ms=400, net_max_ms=6000, dom_max_ms=4000)
                if wrote() or screen_key(normalize_url(page.url)) != screen_key(screen.url):
                    return
                gone = [t for t in appeared if page.get_by_text(t, exact=False).count() == 0]
                if not gone:
                    return
                tid = f"S{len(screens) + 1:02d}"
                again = _extract(page, tid, modal_only=True, max_elements=max_elements, full=full)
                if not again.elements:
                    return
                shot = out_dir / f"{tid}.png"
                masking.screenshot(page, shot, full_page=True)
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

        def text_diff(before: list[str], after: list[str], noise: set[str], page) -> tuple[list[str], list[str]]:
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
                if blob_after.count(low) != 1 or not re.search(r"[A-Za-z0-9]", t) or not evidence_text(t):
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
            while (queue or deferred or probe_queue or pending_probes) and len(screens) < page_budget:
                if time.monotonic() > deadline:
                    warn.append(f"Exploration time budget ({time_budget_s}s) reached; {len(queue)} URLs and "
                                f"{len(probe_queue)} pages' controls (and {len(pending_probes)} controls of a page "
                                "being probed) not visited.")
                    stop_reason = "time_limit"
                    break
                if (probe_queue or pending_probes) and (not queue or len(screens) >= page_cap):
                    batch = next_probe_batch()
                    if batch:
                        run_probe_batch(batch)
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
                        stop_reason = "bot_challenge"
                        warn.append(f"{_route_path(url)} showed a bot-protection challenge (CAPTCHA / 'verify you are "
                                    "human'). Exploration stopped; AutoTest never bypasses these. Ask the site owner "
                                    "to allowlist the test runner or use a staging environment.")
                        break
                    final = normalize_url(page.url)
                    if not same_origin(final, origin):
                        log.info("Skipping %s: redirected off-origin", url)
                        missed["off_origin"].append(_route_path(url))
                        continue
                    final_key = screen_key(final)
                    if login_key and final_key == login_key and screen_key(url) != login_key:
                        if relogin and screen_key(url) not in relogged and relogins < MAX_RELOGINS:
                            relogged.add(screen_key(url))
                            relogins += 1
                            report(f"Session expired at {_route_path(url)}: signing in again with the saved credential")
                            renewed = _on_own_thread(relogin)  # signing in drives a browser of its own
                            if renewed:
                                storage_state = renewed  # every new context (pages and probes) uses it from now on
                                try:
                                    context.close()
                                except PlaywrightError:
                                    pass
                                net.reset()
                                context, page = new_page()
                                queue.appendleft((url, depth, via))
                                warn.append(f"The session expired at {_route_path(url)}; AutoTest signed in again "
                                            "with the saved credential, checked it worked, and continued.")
                                continue
                            warn.append(f"The session expired at {_route_path(url)} and signing in again with the "
                                        "saved credential failed; the rest was explored with the expired session.")
                        missed["login_redirects"].append(_route_path(url))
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
                        screen.unlocated = extracted.unlocated
                        if extracted.capped:
                            missed["element_capped"].append({"path": screen.path, "limit": max_elements})
                        for host in extracted.foreign_frames:
                            missed["foreign_frames"].setdefault(host, screen.path)
                        if extracted.sampled:
                            missed["sampled"].append({"path": screen.path, "controls": len(extracted.sampled),
                                                      "examples": extracted.sampled[:5]})
                        if extracted.no_locator:
                            missed["no_locator"].append({"path": screen.path, "controls": len(extracted.no_locator),
                                                         "examples": extracted.no_locator[:5]})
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
                                missed["template_skipped"].setdefault(parent, []).append(_route_path(final))
                                continue  # another instance of a template we already cover
                            templates[screen.template] += 1
                        screen.aria_snapshot = snapshot(False)
                        if full:
                            screen.texts = visible_texts()[:800]
                    shot = out_dir / f"{screen_id}.png"
                    masking.screenshot(page, shot, full_page=True)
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

                if not screen.error and depth >= max_depth:  # links one level too deep: noted, not followed
                    for el in screen.elements:
                        if el.kind == "link" and el.href and same_origin(el.href, origin) \
                                and may_visit_link(el.label, el.href):
                            missed["depth_limited"].setdefault(screen_key(el.href), _route_path(el.href))
                if screen.error or depth >= max_depth:
                    continue
                for el in screen.elements:
                    if el.kind == "link" and el.href and same_origin(el.href, origin):
                        if may_visit_link(el.label, el.href):
                            enqueue(el.href, depth + 1)
                        else:
                            stats["unsafe_links_skipped"] += 1
                            missed["unsafe_links"].setdefault(_route_path(el.href), el.label)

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
                                       deadline=deadline + 120, telemetry=TELEMETRY_PATTERN,
                                       validation_deadline=deadline + 300)
            report(f"Test environment: {found} add/edit/delete flow(s) observed")
            from . import panelflow  # single-page apps: list + details panel with Create / Save / Delete <thing>

            panels = panelflow.discover(browser, screens, origin,
                                        context_options=context_options or DEFAULT_CONTEXT,
                                        storage_state=storage_state, load=load, report=report, warn=warn,
                                        deadline=deadline + 420, telemetry=TELEMETRY_PATTERN)
            report(f"Test environment: {panels} create panel(s) tried")
        browser.close()

    if not stop_reason and (queue or probe_queue or pending_probes) and len(screens) >= page_budget:
        stop_reason = "screen_limit"
        warn.append(f"Screen limit ({max_screens}) reached; {len(queue)} URL(s) and "
                    f"{len(probe_queue)} page(s) of controls were not explored and have no tests. "
                    "Raise the screen limit or add seed paths to cover them.")
    if gaps is not None:
        for p_screen, p_extracted, _d in probe_queue:  # pages whose controls were never tried
            n = min(len(probe_list(p_screen, p_extracted)), max_triggers)
            if n:
                missed["unprobed"][p_screen.path] = missed["unprobed"].get(p_screen.path, 0) + n
        for task in pending_probes:
            missed["unprobed"][task[0].path] = missed["unprobed"].get(task[0].path, 0) + 1
        gaps.update(_coverage_gaps(stop_reason, queue, deferred, missed, queued_keys,
                                   max_screens=max_screens, max_depth=max_depth, time_budget_s=time_budget_s))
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


GAP_LIST_LIMIT = 50  # paths listed per category; the totals are always exact


def _coverage_gaps(stop_reason, queue, deferred, missed, queued_keys, *,
                   max_screens: int, max_depth: int, time_budget_s: int) -> dict[str, Any]:
    """What exploring did not reach, by cause. Every entry here has no generated tests."""
    def capped(items: list) -> dict[str, Any]:
        return {"total": len(items), "items": items[:GAP_LIST_LIMIT]}

    unvisited = list(dict.fromkeys(_route_path(u) for u, _d, via in queue if not via))
    searches = [f"{_route_path(u)} ({via.get('kind')}: {via.get('value')!r})" for u, _d, via in queue if via]
    unprobed = missed["unprobed"]
    depth = [path for key, path in missed["depth_limited"].items() if key not in queued_keys]
    templates = [{"template": parent, "skipped": len(paths), "examples": paths[:3]}
                 for parent, paths in missed["template_skipped"].items()]
    return {
        "stopped_by": stop_reason,
        "limits": {"max_screens": max_screens, "max_depth": max_depth, "time_budget_s": time_budget_s},
        "unvisited_pages": capped(unvisited),
        "unvisited_searches": capped(searches),
        "unexplored_filters": capped([f"{_route_path(u)} ({via.get('field')}={via.get('value')})"
                                      for u, _d, via in deferred]),
        "unprobed_controls": capped([{"path": k, "controls": v} for k, v in unprobed.items()]),
        "failed_probes": capped([{"path": g["path"], "controls": len(g["controls"]),
                                  "examples": sorted(g["controls"])[:5], "reason": g["reason"]}
                                 for g in missed["failed_probes"].values()]),
        "too_deep": capped(depth),
        "trigger_capped": capped(missed["trigger_capped"]),
        "element_capped": capped(missed["element_capped"]),
        "no_locator": capped(missed["no_locator"]),
        "sampled": capped(missed["sampled"]),
        "foreign_frames": capped([{"host": h, "path": p} for h, p in missed["foreign_frames"].items()]),
        "no_sample": capped([{"field": f, "accept": a} for f, a in missed["no_sample"].items()]),
        "template_skipped": capped(templates),
        "unsafe_links": capped([{"path": k, "label": v} for k, v in missed["unsafe_links"].items()]),
        "login_redirects": capped(list(dict.fromkeys(missed["login_redirects"]))),
        "off_origin": capped(list(dict.fromkeys(missed["off_origin"]))),
        "deeper_states": capped(list(missed["deeper_states"].values())),
    }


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
        browserstate.apply(context, storage_state)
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
                masking.screenshot(page, shot, full_page=True)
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
