"""Deterministic Playwright (pytest) code generation from validated structured steps.

The AI never writes code. Every literal is emitted with repr(), and the produced test module is
checked with an AST allowlist before it can be executed.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from urllib.parse import urlsplit

from . import locators
from . import lifecycle, masking, samples, writeguard
from .models import Screen, TestCase
from .safety import BOT_CHALLENGE_JS, BOT_CHALLENGE_TEXT, HARD_BLOCKED_PATH, TELEMETRY_PATTERN
from .steps import index_elements, validate_case

HELPERS = '''"""Runtime helpers and safety guard for generated tests (do not edit)."""
import os
import re
import time

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

BASE_ORIGIN = {origin!r}
PAYMENT_HOSTS = re.compile(r"(?i)(^|\\.)(stripe\\.com|paypal\\.com|braintreegateway\\.com|adyen\\.com|"
                           r"checkout\\.com|razorpay\\.com|squareup\\.com|klarna\\.com|authorize\\.net)$")
HARD_BLOCKED_PATH = re.compile({hard_blocked!r})
TELEMETRY = re.compile({telemetry!r})
BOT_CHALLENGE_TEXT = re.compile({bot_text!r})
BOT_CHALLENGE_JS = {bot_js!r}


def blocked(kind, message):
    """Stop the test as BLOCKED: a safety control or the site prevented verification."""
    pytest.skip(f"AUTOTEST_BLOCKED[{{kind}}]: {{message}}")


def check_bot_challenge(page):
    try:
        found = page.evaluate(BOT_CHALLENGE_JS)
    except PlaywrightError:
        return
    if found and (found.get("selector") or BOT_CHALLENGE_TEXT.search(found.get("text") or "")):
        blocked("bot_challenge", "The site showed a bot-protection challenge; AutoTest never bypasses it.")


LOADING_GONE_JS = """() => {{
  const shown = e => {{ const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0
                       && getComputedStyle(e).visibility !== 'hidden'; }};
  if ([...document.querySelectorAll(
        '[aria-busy=true], [class*=skeleton], [class*=shimmer], [class*=placeholder], [class*=spinner], [class*=loading]')]
      .some(shown)) return false;
  // an overlay that only says "Loading..." and has no class to recognise it by
  const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {{
    const t = (n.nodeValue || '').trim();
    if (t.length < 20 && /^(loading|please wait)[.…]*$/i.test(t) && n.parentElement && shown(n.parentElement)
        && (!n.parentElement.checkVisibility || n.parentElement.checkVisibility({{opacityProperty: true, visibilityProperty: true}})))
      return false;
  }}
  return true;
}}"""


# First-party writes the safety guard refused during this test (filled by conftest). Such a test ends BLOCKED
# whatever it asserts, so it stops at the next settle instead of waiting out its remaining timeouts.
WRITES_BLOCKED = []
STOP_ON_BLOCKED_WRITE = {{"on": True}}  # off after the first stop and during clean-up, which must always finish


def stop_if_write_blocked():
    if WRITES_BLOCKED and STOP_ON_BLOCKED_WRITE["on"]:
        STOP_ON_BLOCKED_WRITE["on"] = False
        blocked("write_blocked", "Not verified: the page tried a server write that the safety guard blocked "
                f"({{WRITES_BLOCKED[0]}}); the test stopped there.")


def settle(page):
    stop_if_write_blocked()
    try:
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_load_state("networkidle", timeout=3000)
    except PlaywrightError:
        pass
    try:  # data still loading (skeleton placeholders, spinners): wait for it, as exploration did
        page.wait_for_function(LOADING_GONE_JS, timeout=8000, polling=200)
    except PlaywrightError:
        pass
    check_bot_challenge(page)
    stop_if_write_blocked()


def choose(page, field, label):
    """Choose an option to reach a state, as exploring did. Some apps load a record's details a second time
    after the page looks ready and put the field back (Mage's user panel did): chosen again, up to 3 times."""
    for _ in range(3):
        field.select_option(label=label)
        settle(page)
        page.wait_for_timeout(800)
        if field.evaluate("e => e.selectedOptions.length ? e.selectedOptions[0].text.trim() : ''") == label.strip():
            return
    raise AssertionError(f"The page did not keep {{label!r}} chosen")


LOGIN_PATH = os.environ.get("AUTOTEST_LOGIN_PATH") or None


def check_signed_in(page, path):
    """Opening a page that is not the login page but landing on it means the saved session has expired: the
    test cannot verify anything there, so it is blocked (and retried after AutoTest signs in again)."""
    if not LOGIN_PATH or path.split("?")[0].split("#")[0] == LOGIN_PATH:
        return
    from urllib.parse import urlsplit
    if (urlsplit(page.url).path or "/") == LOGIN_PATH:
        blocked("session_expired", f"Signed out: {{path}} redirected to the login page; the saved session expired.")


APP_ENTRY = os.environ.get("AUTOTEST_APP_ENTRY") or None  # server only serves the app's entry page


def open_in_app(page, path):
    """Open the app's entry page, then let the app's own router show `path` (as the Back button does). The server
    of this app redirects direct loads of inner pages; exploring found this and opened pages the same way."""
    from urllib.parse import urlsplit
    response = page.goto(BASE_ORIGIN + APP_ENTRY, wait_until="domcontentloaded")
    for state in ("load", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout=10000)
        except Exception:
            pass
    want = path.split("?")[0].split("#")[0].rstrip("/")
    if (urlsplit(page.url).path or "/").rstrip("/") != want:
        content = "() => document.body ? document.body.innerText + '|' + document.body.children.length : ''"
        before = page.evaluate(content)
        page.evaluate("p => {{ history.pushState(null, '', p); "
                      "dispatchEvent(new PopStateEvent('popstate', {{state: null}})); }}", path)
        try:  # the app's router loads the page's code first: wait for it to re-render
            page.wait_for_function(f"before => ({{content}})() !== before", arg=before, timeout=10000, polling=200)
        except Exception:
            pass
        try:  # the first change is often a loading state: wait until the page stops changing for a second
            page.wait_for_function(
                "([read, quiet]) => {{ const now = (new Function('return ' + read))()(), t = performance.now();"
                " if (window.__autotestLast !== now) {{ window.__autotestLast = now; window.__autotestSince = t; }}"
                " return t - window.__autotestSince >= quiet; }}", arg=[content, 1000], timeout=10000, polling=200)
        except Exception:
            pass
        for state in ("load", "networkidle"):
            try:
                page.wait_for_load_state(state, timeout=10000)
            except Exception:
                pass
    return response


def goto(page, path):
    if APP_ENTRY and path.split("?")[0].split("#")[0].rstrip("/") != APP_ENTRY.rstrip("/"):
        response = open_in_app(page, path)
    else:
        response = page.goto(BASE_ORIGIN + path, wait_until="domcontentloaded")
    check_bot_challenge(page)
    check_signed_in(page, path)
    if response is not None:
        assert response.status < 400, f"{{path}} returned HTTP {{response.status}}"
    settle(page)


def rx(pattern):
    return re.compile(pattern)


TYPED_SECRET = {{"value": False}}  # a Playwright trace records typed values: such a test keeps no trace
SECRET_VALUES = []  # values this test typed with secret(): masked in its screenshot, page HTML and log


def sample_file(name):
    """One of AutoTest's own harmless sample files, written next to this suite (never user data)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples", name)
    if not os.path.isfile(path):
        raise AssertionError(f"Sample file {{name}} is missing from the suite")
    return path


def secret(name):
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"Credential {{name}} not provided (set it as an environment variable)")
    TYPED_SECRET["value"] = True
    SECRET_VALUES.append(value)
    return value


def read_text(locator):
    try:
        return locator.first.inner_text(timeout=3000).strip()
    except PlaywrightError:
        return ""


def _first_number(text):
    m = re.search(r"\\d+", text or "")
    return int(m.group()) if m else None


def expect_number(locator, start_text, change):
    """First number in the element's text equals the start value + change ('+1'), or a literal ('=0')."""
    start = _first_number(start_text)
    assert start is not None, f"No number in {{start_text!r}} at the start of the case"
    expected = int(change[1:]) if change.startswith("=") else start + int(change)
    expect(locator.first).to_have_text(re.compile(r"^\\D*" + str(expected) + r"(\\D|$)"))


def expect_changed(locator, start_text):
    expect(locator.first).not_to_have_text(start_text)


# The page's own validation marks a field invalid: the standard aria-invalid, or the classes form libraries set
# (Angular ng-invalid once the field was changed). Used when the browser cannot judge, e.g. a pattern attribute
# that is not a valid regular expression in current browsers is ignored by them.
PAGE_INVALID_JS = ("el => el.getAttribute('aria-invalid') === 'true' || "
                   "(el.classList.contains('ng-invalid') && el.classList.contains('ng-dirty'))")


def expect_validity(locator, valid, entered=None):
    """valid=False passes when the field does not accept the value as entered: the browser flags it invalid,
    the page's own validation marks it invalid, or the page corrected it (a quantity of 0 clamped to 1)."""
    actual = locator.evaluate("el => el.checkValidity()")
    message = locator.evaluate("el => el.validationMessage")
    if not valid and actual and entered is not None:
        now = locator.input_value()
        if now == entered and locator.evaluate(PAGE_INVALID_JS):
            return  # rejected by the application's validation, not the browser's
        assert now != entered, (f"Expected {{entered!r}} to be rejected; the field accepted it "
                                "(browser says valid, the page does not mark it invalid, and the value was kept)")
        return
    state = "valid" if valid else "invalid"
    assert actual is valid, f"Expected field to be {{state}}; browser says: {{message or 'valid'}}"


def expect_field_value(locator, value, timeout_s=5.0):
    """Waits like Playwright's own checks: apps often fill a field only after the server answers."""
    deadline = time.monotonic() + timeout_s
    while True:
        actual = locator.evaluate(
            "el => el.tagName === 'SELECT' ? (el.selectedOptions[0] ? el.selectedOptions[0].text.trim() : '') "
            ": el.value")
        if actual == value or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert actual == value, f"Expected value {{value!r}}, found {{actual!r}}"


def expect_path(page, path):
    """'*' in the path is one segment holding a database id (it changes when the site's data is reseeded)."""
    path = path.split("?")[0]
    pattern = re.escape(BASE_ORIGIN + path).replace(re.escape("*"), "[^/?#]+")
    expect(page).to_have_url(re.compile("^" + pattern + r"([?#].*)?$"))


def expect_text(page, text):
    """Some element showing the text is visible (a hidden copy, e.g. in a closed menu, does not count
    against it, and does not count for it either)."""
    expect(page.get_by_text(text, exact=False).filter(visible=True).first).to_be_visible()


def expect_order(page, first, second, timeout_s=5.0):
    """Both texts are visible and `first` comes before `second` in the page (e.g. after sorting)."""
    a = page.get_by_text(first, exact=False).filter(visible=True).first
    b = page.get_by_text(second, exact=False).filter(visible=True).first
    expect(a).to_be_visible()
    expect(b).to_be_visible()
    deadline = time.monotonic() + timeout_s
    while True:  # re-sorting can finish after the items are visible
        relation = a.evaluate("(el, other) => el.compareDocumentPosition(other)", b.element_handle())
        if relation & 4:  # Node.DOCUMENT_POSITION_FOLLOWING: `second` comes after `first`
            return
        assert time.monotonic() < deadline, f"Expected {{first!r}} to be shown before {{second!r}}; it is after it"
        page.wait_for_timeout(200)


def expect_no_text(page, text):
    """The text is not shown anywhere on the page (e.g. an item a filter should exclude)."""
    expect(page.get_by_text(text, exact=False)).to_have_count(0)


def expect_accessible_name(locator):
    """The element exposes a non-empty accessible name (label, aria-label or equivalent)."""
    expect(locator.first).to_have_accessible_name(re.compile(r"\\S"))
'''

CONFTEST = '''"""Browser fixtures: isolated context, safety route guard, logs and screenshots (do not edit).

Reliability rules:
* every test gets a fresh browser context (no shared cookies or storage);
* a per-test time limit stops a hung test (it fails as a timeout) instead of using up the suite's limit;
* if the browser crashed, disconnected or a test timed out, the next test gets a newly launched browser;
* each finished test is appended to results-attempt-N.jsonl, so results survive a suite timeout;
* failures keep a screenshot, the page HTML, the browser log and a Playwright trace;
* secrets never reach the evidence: screenshots paint over password and other sensitive fields and any typed
  secret value, the saved HTML and log have them replaced, and a test that typed a secret keeps no trace.
"""
import fnmatch
import json
import os
import signal
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

import autotest_masking as masking
from autotest_helpers import (BASE_ORIGIN, HARD_BLOCKED_PATH, PAYMENT_HOSTS, SECRET_VALUES, STOP_ON_BLOCKED_WRITE,
                              TELEMETRY, TYPED_SECRET, WRITES_BLOCKED)
from autotest_lifecycle import CLEANUP, DIALOG, LEDGER, NO_WRITES
from autotest_writeguard import OWN_MARK, SAFE_METHODS
from autotest_writeguard import decide as own_data_decide

ARTIFACTS = Path(os.environ.get("AUTOTEST_ARTIFACTS", "artifacts"))
WRITE_SCOPE = json.loads(os.environ.get("AUTOTEST_WRITE_SCOPE", "[]"))  # approved same-origin path patterns
# "test_env": create anything on this site; change or delete only records this test created (autotest_writeguard)
WRITE_MODE = os.environ.get("AUTOTEST_WRITE_MODE", "")
ACTION_TIMEOUT_MS = int(os.environ.get("AUTOTEST_ACTION_TIMEOUT_MS", "5000"))
NAV_TIMEOUT_MS = int(os.environ.get("AUTOTEST_NAV_TIMEOUT_MS", "15000"))
TRACE = os.environ.get("AUTOTEST_TRACE", "failure")  # failure | always | off
HEADLESS = os.environ.get("AUTOTEST_HEADED") != "1"
TEST_TIMEOUT_S = int(os.environ.get("AUTOTEST_TEST_TIMEOUT_S", "90"))
RESULTS = Path(os.environ.get("AUTOTEST_RESULTS_FILE", "results.jsonl"))
PROXY = os.environ.get("AUTOTEST_PROXY")  # AutoTest's egress guard; absent when the suite is run on its own
# A listed server whose genuine certificate carries another name: accept that one certificate key only
CERT_PIN = os.environ.get("AUTOTEST_CERT_PIN")
_w, _, _h = os.environ.get("AUTOTEST_VIEWPORT", "1280x800").partition("x")
CONTEXT_OPTIONS = {
    "viewport": {"width": int(_w), "height": int(_h)},
    "locale": os.environ.get("AUTOTEST_LOCALE", "en-US"),
    "timezone_id": os.environ.get("AUTOTEST_TIMEZONE", "UTC"),
    "reduced_motion": "reduce",  # fewer animation-timing flakes
}
MAX_DOM_BYTES = 2_000_000


def _origin(url):
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _in_scope(url):
    path = urlsplit(url).path or "/"
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.rstrip("*").rstrip("/") or "/")
               for p in WRITE_SCOPE)


READ_POSTS = {p.strip() for p in os.environ.get("AUTOTEST_READ_POSTS", "").split(",") if p.strip()}


def decide(method, url, resource_type, body=None):
    """Mirror of app.safety.request_decision (the generated suite is self-contained)."""
    path = urlsplit(url).path or "/"
    if method.upper() == "POST" and _origin(url) == BASE_ORIGIN and path in READ_POSTS \
            and not HARD_BLOCKED_PATH.search(path):
        return None  # a POST the operator listed as a read (AUTOTEST_READ_POSTS)
    if WRITE_MODE == "test_env":
        return own_data_decide(method, url, resource_type, body, BASE_ORIGIN, LEDGER, TELEMETRY)
    host = urlsplit(url).hostname or ""
    same = _origin(url) == BASE_ORIGIN
    if PAYMENT_HOSTS.search(host):
        return "payment provider"
    if resource_type == "document" and not same:
        return "off-site navigation"
    write = method.upper() not in ("GET", "HEAD", "OPTIONS", "QUERY")
    if same and HARD_BLOCKED_PATH.search(urlsplit(url).path or "/") and (resource_type == "document" or write):
        return "destructive-action protection (checkout/payment/delete/logout path)"
    if write:
        if same and _in_scope(url):
            return None
        return f"{method.upper()} request outside the approved write scope" if WRITE_SCOPE else \\
            f"{method.upper()} request (read-only mode)"
    return None


class _Browser:
    """One Chromium per test session, relaunched when it crashed, disconnected or a test timed out."""

    def __init__(self, pw):
        self.pw, self.browser, self.suspect, self.launches = pw, None, False, 0

    def get(self):
        if self.browser is not None and (self.suspect or not self.browser.is_connected()):
            try:
                self.browser.close()
            except Exception:
                pass
            self.browser = None
        if self.browser is None:
            self.browser = self.pw.chromium.launch(
                headless=HEADLESS, **({"proxy": {"server": PROXY}} if PROXY else {}),
                args=[f"--ignore-certificate-errors-spki-list={CERT_PIN}"] if CERT_PIN else [])
            self.launches += 1
            self.suspect = False
        return self.browser


@pytest.fixture(scope="session")
def browsers():
    with sync_playwright() as pw:
        holder = _Browser(pw)
        env = {"browser": "chromium", "version": holder.get().version, "headless": HEADLESS, **CONTEXT_OPTIONS,
               "action_timeout_ms": ACTION_TIMEOUT_MS, "navigation_timeout_ms": NAV_TIMEOUT_MS,
               "test_timeout_s": TEST_TIMEOUT_S, "egress_guard": bool(PROXY)}
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        env_file = ARTIFACTS / os.environ.get("AUTOTEST_ENV_FILE", "environment.json")  # one per parallel worker
        env_file.write_text(json.dumps(env))
        yield holder
        env_file.write_text(json.dumps({**env, "browser_launches": holder.launches}))
        if holder.browser is not None:
            try:
                holder.browser.close()
            except Exception:
                pass


def restore_session_storage(context, state_file):
    """The saved login's session storage (kept per browser tab, so not in Playwright's state), put back in every
    page before the application's scripts run; existing values are left alone."""
    try:
        saved = json.loads(Path(state_file).read_text()).get("autotest_session_storage") if state_file else None
    except (OSError, ValueError):
        saved = None
    if saved:
        context.add_init_script(
            "(saved => { try { const items = saved[location.origin]; if (!items) return;"
            " for (const [k, v] of Object.entries(items)) { if (sessionStorage.getItem(k) === null)"
            " sessionStorage.setItem(k, v); } } catch (e) {} })(" + json.dumps(saved) + ");")


@pytest.fixture()
def page(browsers, request):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    case_id = request.node.name.replace("test_", "").replace("_", "-")
    log = {"console": [], "page_errors": [], "blocked_requests": [], "failed_requests": [], "http_errors": [],
           "crashed": False, "started_at": time.time()}
    state = os.environ.get("AUTOTEST_STORAGE_STATE")  # saved login session (temp file, removed after run)
    browser = browsers.get()
    context = browser.new_context(**CONTEXT_OPTIONS,  # fresh context = isolated session
                                  storage_state=state if state and Path(state).exists() else None)
    restore_session_storage(context, state)

    def body_of(req):
        try:
            return req.post_data
        except Exception:  # binary body
            return None

    def guard(route):
        req = route.request
        if NO_WRITES["on"] and _origin(req.url) == BASE_ORIGIN and req.method.upper() not in SAFE_METHODS \\
                and not (req.method.upper() == "POST" and (urlsplit(req.url).path or "/") in READ_POSTS):
            NO_WRITES["attempted"].append(f"{req.method} {urlsplit(req.url).path or '/'}")
            return route.abort()  # a save that must be refused in the browser: nothing may reach the server
        reason = decide(req.method, req.url, req.resource_type, body_of(req))
        if reason is None:
            return route.continue_()
        same = _origin(req.url) == BASE_ORIGIN
        write = req.method.upper() not in SAFE_METHODS or reason.startswith("change to")
        app_write = same and write and not TELEMETRY.search(req.url) \
            and req.resource_type in ("document", "fetch", "xhr", "other")
        if app_write:
            WRITES_BLOCKED.append(f"{req.method} {urlsplit(req.url).path or '/'} ({reason})")
        log["blocked_requests"].append({
            "method": req.method, "url": req.url, "reason": reason, "resource_type": req.resource_type,
            "same_origin": same, "telemetry": bool(TELEMETRY.search(req.url)),
            # a first-party write the page tried to make: the test's outcome cannot be trusted
            "app_write": app_write,
        })
        return route.abort()

    def learn(response):
        """A create request carrying this test's marker: remember the ids the server returned for it."""
        req = response.request
        body = body_of(req)
        if WRITE_MODE == "test_env" and req.method.upper() == "GET" and _origin(req.url) == BASE_ORIGIN \\
                and "json" in (response.headers.get("content-type") or ""):
            try:
                LEDGER.learn_record(req.url, response.text())
            except Exception:
                pass
            return
        if WRITE_MODE != "test_env" or req.method.upper() in SAFE_METHODS or _origin(req.url) != BASE_ORIGIN \\
                or not body or not OWN_MARK.search(body):
            return
        text = None
        if "json" in (response.headers.get("content-type") or ""):
            try:
                text = response.text()
            except Exception:
                text = None
        LEDGER.learn_response(req.url, response.headers.get("location"), text)

    def on_dialog(dialog):
        accept, DIALOG["accept"] = DIALOG["accept"], False
        dialog.accept() if accept else dialog.dismiss()

    def crashed(_page):
        log["crashed"] = True
        log["page_errors"].append("AUTOTEST_BROWSER_CRASH: the page crashed")
        browsers.suspect = True

    context.route("**/*", guard)
    context.on("response", learn)
    TYPED_SECRET["value"] = False
    SECRET_VALUES.clear()
    LEDGER.clear()
    CLEANUP.clear()
    NO_WRITES["on"] = False
    NO_WRITES["attempted"].clear()
    WRITES_BLOCKED.clear()
    STOP_ON_BLOCKED_WRITE["on"] = True
    DIALOG["accept"] = False
    if TRACE != "off":
        context.tracing.start(screenshots=True, snapshots=True)
    pg = context.new_page()
    pg.set_default_timeout(ACTION_TIMEOUT_MS)
    pg.set_default_navigation_timeout(NAV_TIMEOUT_MS)
    pg.on("dialog", on_dialog)  # dismissed, except right after AutoTest clicked Delete in its own record's row
    pg.on("crash", crashed)
    pg.on("console", lambda m: log["console"].append(
        {"type": m.type, "text": m.text, "url": (m.location or {}).get("url", "")}))
    pg.on("pageerror", lambda e: log["page_errors"].append(str(e)))
    pg.on("requestfailed", lambda r: log["failed_requests"].append(
        {"method": r.method, "url": r.url, "error": r.failure or "", "resource_type": r.resource_type}))
    pg.on("response", lambda r: log["http_errors"].append(
        {"status": r.status, "url": r.url, "method": r.request.method, "resource_type": r.request.resource_type})
        if r.status >= 400 else None)
    yield pg
    report = getattr(request.node, "autotest_call_report", None)
    failed = report is None or report.failed
    if getattr(request.node, "autotest_timed_out", False) or not browser.is_connected():
        browsers.suspect = True  # the next test starts with a new browser
    try:
        if browser.is_connected() and not log["crashed"]:
            masking.screenshot(pg, ARTIFACTS / f"{case_id}.png", SECRET_VALUES, full_page=True, timeout=10000)
            if failed:  # the DOM at the moment of failure, for diagnosis (sensitive fields emptied)
                (ARTIFACTS / f"{case_id}.html").write_text(masking.masked_html(pg, SECRET_VALUES)[:MAX_DOM_BYTES])
    except Exception as exc:  # page may be closed or crashed
        log["page_errors"].append(f"screenshot failed: {exc}")
    try:
        log["url"] = pg.url
    except Exception:
        log["url"] = ""
    log["browser_connected"] = browser.is_connected()
    log["cleanup"] = list(CLEANUP)
    log["ended_at"] = time.time()
    (ARTIFACTS / f"{case_id}.json").write_text(masking.scrub(json.dumps(log, indent=2), SECRET_VALUES))
    try:
        if TRACE != "off" and browser.is_connected():
            keep = (failed or TRACE == "always") and not TYPED_SECRET["value"]
            context.tracing.stop(path=str(ARTIFACTS / f"{case_id}.zip") if keep else None)
    except Exception:
        pass
    try:
        context.close()
    except Exception:
        browsers.suspect = True


class TestTimeout(Exception):
    pass


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Per-test time limit: a hung test fails as a timeout and the rest of the suite still runs."""
    def expired(signum, frame):
        item.autotest_timed_out = True
        raise TestTimeout(f"AUTOTEST_TEST_TIMEOUT: the test exceeded the per-test limit of {TEST_TIMEOUT_S}s "
                          "(timed out)")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(TEST_TIMEOUT_S)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item.autotest_call_report = report  # lets the page fixture keep traces only for failures
    # one line per finished phase that decides the outcome, written as soon as it is known
    if report.when == "call" or (report.when == "setup" and not report.passed):
        message = ""
        if report.failed or report.skipped:
            text = report.longreprtext or ""
            if report.skipped and isinstance(report.longrepr, tuple):
                text = str(report.longrepr[2])
            message = text
        with RESULTS.open("a") as f:
            f.write(json.dumps({"name": item.name, "when": report.when, "outcome": report.outcome,
                                "seconds": round(report.duration, 3),
                                "message": masking.scrub(message, SECRET_VALUES)[-4000:],
                                "at": time.time()}) + "\\n")
'''

LIFECYCLE_HELPERS = '''"""Test-environment write mode: helpers for create -> edit -> delete tests (do not edit).

Only records named autotest-xxxxxxxx (created by the test itself) are ever edited or deleted. The request guard
(autotest_writeguard.decide) aborts any change to a record whose id is not in LEDGER.
"""
import os
import re

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from autotest_helpers import STOP_ON_BLOCKED_WRITE, goto, settle
from autotest_writeguard import (DATE_CELL_JS, DIALOG_SELECTOR, FIELD_WITH_VALUE_JS, NEXT_MONTH, OWN_MARK,
                                 ROW_TOKENS_JS, Ledger)

LEDGER = Ledger()  # records this test created (ids from its own rows and from the server's create responses)
DIALOG = {"accept": False}  # accept the next confirm() only right after AutoTest clicked Delete in its own row
CLEANUP = []  # what clean_up removed or could not remove, written to the test's log
NO_WRITES = {"on": False, "attempted": []}  # a save that must be refused in the browser: every write is aborted


def new_record():
    name = "autotest-" + os.urandom(4).hex()
    return {"name": name, "edited": name.replace("autotest-", "autotest-edited-", 1), "current": name,
            "created": False, "deleted": False}


def own_control(page, name, role, label, deleting=False):
    """The control `label` inside the row that shows `name`, which must be an AutoTest record."""
    assert OWN_MARK.fullmatch(name), f"{name!r} is not an AutoTest record; AutoTest never changes other data"
    control = page.get_by_role(role, name=label, exact=True)
    row = page.locator("*", has_text=name).filter(has=control).last
    expect(row).to_be_visible()
    target = row.get_by_role(role, name=label, exact=True)
    try:
        LEDGER.harvest(row.evaluate(ROW_TOKENS_JS, target.element_handle()))
    except PlaywrightError:
        pass
    DIALOG["accept"] = bool(deleting)
    return target


def own_row(page, name, role, label):
    """The row that shows `name` (an AutoTest record) and the control `label`."""
    assert OWN_MARK.fullmatch(name), f"{name!r} is not an AutoTest record; AutoTest never changes other data"
    control = page.get_by_role(role, name=label, exact=True)
    return page.locator("*", has_text=name).filter(has=control).last


def expect_in_row(page, name, role, label, text):
    expect(own_row(page, name, role, label)).to_contain_text(text)


def expect_not_in_row(page, name, role, label, text):
    expect(own_row(page, name, role, label)).not_to_contain_text(text)


def rename_record(page, old, new, save):
    found = page.evaluate(FIELD_WITH_VALUE_JS, old)
    assert found, f"No field holds {old!r} after opening the editor"
    field = page.locator("input, textarea").nth(found["index"])
    field.fill(new)
    field.locator("xpath=ancestor::form[1]").get_by_role("button", name=save, exact=True).click()


def confirm_in_dialog(page, label):
    page.locator(DIALOG_SELECTOR).last.get_by_role("button", name=label, exact=True).click()


def clean_up(page, record, list_path, role, label, confirm):
    """Delete this test's record if it still exists. Never raises: the test's own outcome stands."""
    STOP_ON_BLOCKED_WRITE["on"] = False  # a blocked write must not cut the clean-up short
    if not record.get("created") or record.get("deleted"):
        return
    for name in (record["edited"], record["name"]):
        for _ in range(3):  # an accepted duplicate leaves two records with the same name
            try:
                goto(page, list_path)
                before = page.get_by_text(name).count()
                if not before:
                    break
                own_control(page, name, role, label, deleting=True).click(timeout=5000)
                if confirm:
                    confirm_in_dialog(page, confirm)
                settle(page)
                goto(page, list_path)
                after = page.get_by_text(name).count()
                if after == 0 or after >= before:  # removed, or the delete did not take effect: do not retry
                    CLEANUP.append({"name": name, "removed": after == 0})
                    break
            except BaseException as exc:  # pytest.skip/fail and timeouts included
                if isinstance(exc, KeyboardInterrupt):
                    raise
                CLEANUP.append({"name": name, "removed": False,
                                "error": str(exc).splitlines()[0][:200] if str(exc) else ""})
                break
            finally:
                DIALOG["accept"] = False
        else:
            CLEANUP.append({"name": name, "removed": False})

# ---- single-page apps: a list, a "Create <thing>" button, a details panel with Save and "Delete <thing>" ----
CONFIRM = re.compile("^ *(yes|ok|delete|confirm|remove|proceed)", re.I)


def panel_record():
    tag = os.urandom(4).hex()
    return {"name": "autotestx" + tag, "edited": "autoteste" + tag, "current": "autotestx" + tag,
            "created": False, "deleted": False, "extra": []}


def pick_date(page, field, which):
    """Open the field's date picker and click today (start) or the last later day shown (end)."""
    field.click()
    page.wait_for_timeout(300)
    label = page.evaluate(DATE_CELL_JS, which)
    if not label and which == "end":
        nxt = page.get_by_role("button", name=re.compile(NEXT_MONTH))
        if nxt.count():
            nxt.first.click()
            page.wait_for_timeout(300)
            label = page.evaluate(DATE_CELL_JS, which)
    assert label, f"No day could be picked in the date picker ({which})"
    page.locator("[data-autotest-pick]").first.click()
    page.wait_for_timeout(200)
    value = field.input_value()
    assert value, "The date field stayed empty after picking a day"
    return value


def type_in(field, value):
    \"\"\"Type, then leave the field: many apps take a typed value only when the field loses focus.\"\"\"
    field.fill(value)
    field.blur()


def panel_fill(page, spec, name):
    type_in(spec["name"], name)
    kept = []
    for locate, kind, value, roundtrip in spec["fields"]:
        field = locate
        if kind == "select":
            field.select_option(label=value)
        elif kind == "date":
            pick_date(page, field, value)
        else:
            type_in(field, value)
        if roundtrip:
            kept.append((field, field.input_value()))
    return kept


def panel_create(page, spec, rec, again=False):
    """Open the list, Create, fill every field (the name is this test's own), Save."""
    assert OWN_MARK.fullmatch(rec["name"])
    goto(page, spec["list"])
    spec["create"].click()
    settle(page)
    filled = panel_fill(page, spec, rec["name"])
    rec["created"] = True
    spec["save"].click()
    settle(page)
    return filled


def panel_select(page, spec, name):
    """Click the record `name` in the list; the panel must then show it. Some apps select their first record by
    themselves once the list has loaded, overriding an early click: tried again."""
    for _ in range(2):
        settle(page)
        page.get_by_text(name, exact=True).first.click()
        settle(page)
        if spec["name"].input_value() == name:
            page.wait_for_timeout(2000)  # its details may load a second time: an edit typed before is lost
            if spec["name"].input_value() == name:
                return
        page.wait_for_timeout(800)
    page.get_by_text(name, exact=True).first.click()
    settle(page)
    page.wait_for_timeout(2000)
    expect(spec["name"]).to_have_value(name)


def panel_rename(page, spec, rec, desc=None):
    goto(page, spec["list"])
    panel_select(page, spec, rec["name"])
    type_in(spec["name"], rec["edited"])
    if desc is not None:
        type_in(desc, "Edited by AutoTest")
    spec["save"].click()
    rec["current"] = rec["edited"]
    settle(page)


def panel_delete(page, spec, rec, name=None):
    """Delete this test's record (selected first, its own name in the panel); never any other."""
    name = name or rec["current"]
    assert OWN_MARK.fullmatch(name), f"{name!r} is not an AutoTest record; AutoTest never changes other data"
    goto(page, spec["list"])
    panel_select(page, spec, name)
    DIALOG["accept"] = True
    try:
        spec["delete"].click()
        page.wait_for_timeout(400)
        box = page.locator(DIALOG_SELECTOR)
        if box.count():
            button = box.last.get_by_role("button", name=CONFIRM)
            if button.count():
                button.first.click()
        settle(page)
    finally:
        DIALOG["accept"] = False
    rec["deleted"] = name == rec["current"]


def panel_clean_up(page, spec, rec):
    """Delete whatever this test created that is still listed. Never raises: the test's own outcome stands."""
    STOP_ON_BLOCKED_WRITE["on"] = False
    if not rec.get("created") or spec.get("delete") is None:
        return
    for name in dict.fromkeys((rec["edited"], rec["name"])):
        for _ in range(3):  # an accepted duplicate leaves two records with the same name
            try:
                goto(page, spec["list"])
                before = page.get_by_text(name, exact=True).count()
                if not before:
                    break
                panel_delete(page, spec, rec, name)
                goto(page, spec["list"])
                after = page.get_by_text(name, exact=True).count()
                if after == 0 or after >= before:
                    CLEANUP.append({"name": name, "removed": after == 0})
                    break
            except BaseException as exc:  # pytest.skip/fail and timeouts included
                if isinstance(exc, KeyboardInterrupt):
                    raise
                CLEANUP.append({"name": name, "removed": False,
                                "error": str(exc).splitlines()[0][:200] if str(exc) else ""})
                break


def panel_reject(page, spec, name_value, fill=True):
    """Save values the page must refuse, with every write aborted; the requests the page tried to send."""
    NO_WRITES["on"] = True
    NO_WRITES["attempted"].clear()
    try:
        goto(page, spec["list"])
        spec["create"].click()
        settle(page)
        NO_WRITES["attempted"].clear()
        if fill:
            panel_fill(page, spec, "autotestx00000000")
            type_in(spec["name"], name_value)
        spec["save"].click()
        settle(page)
        return list(NO_WRITES["attempted"])
    finally:
        NO_WRITES["on"] = False
'''

ALLOWED_IMPORTS = {"os", "re", "json", "fnmatch", "pathlib", "urllib.parse", "pytest", "playwright.sync_api",
                   "autotest_helpers", "autotest_writeguard", "autotest_lifecycle", "autotest_masking", "signal", "time"}
TEST_FILE_IMPORTS = {"playwright.sync_api", "autotest_helpers", "autotest_lifecycle"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "open", "__import__", "system", "popen", "remove", "rmtree",
                   "unlink", "run", "call", "Popen", "getattr", "setattr", "delattr", "globals", "locals"}


class ScriptValidationError(ValueError):
    pass


def func_name(case_id: str) -> str:
    return "test_" + case_id.replace("-", "_")


def _var(element_id: str) -> str:
    return "start_" + element_id.replace("-", "_")


def _open_screen(screen: Screen, screens_by_id, elements) -> list[str]:
    lines = []
    for setup in screen.setup:  # approved write that produced this state, e.g. add an item first
        source = screens_by_id[setup["screen_id"]]
        lines += [f"goto(page, {source.path!r})",
                  f"{locators.render(elements[setup['element_id']].locator)}.click()", "settle(page)"]
    via = _link_into(screen, screens_by_id, elements) if not screen.setup else None
    if screen.kind == "state" and screen.parent_id in screens_by_id and screen.entry:
        lines += _open_screen(screens_by_id[screen.parent_id], screens_by_id, elements)
    elif via:  # the URL holds a database id: reach the page the way a user does, through its link
        source, link = via
        lines += [f"goto(page, {source.path!r})", f"{locators.render(link.locator)}.click()", "settle(page)"]
    else:
        lines.append(f"goto(page, {screen.path!r})")
    for field_id, value in screen.fills.items():  # a step of a form filled before its "Next", as explored
        field = elements[field_id]
        floc = locators.render(field.locator)
        if field.kind == "select":
            lines.append(f"choose(page, {floc}, {value!r})")
        elif field.kind == "checkbox":
            lines.append(f"{floc}.check()")
        else:
            lines += [f"{floc}.fill({value!r})", f"{floc}.blur()"]
    for element_id in screen.entry:  # UI state: replay the action that produced it, exactly as explored
        loc = locators.render(elements[element_id].locator)
        action, value = screen.trigger_action, screen.trigger_value
        if action == "select":
            lines.append(f"choose(page, {loc}, {value!r})")
        elif action == "press":
            lines.append(f"{loc}.press({value!r})")
        elif action == "fill":
            lines += [f"{loc}.fill({value or ''!r})", f"{loc}.blur()"]
        elif action == "upload":
            lines.append(f"{loc}.set_input_files(sample_file({value!r}))")
        elif action == "drag":
            lines.append(f"{loc}.drag_to({locators.render(elements[value].locator)})")
        else:
            lines.append(f"{loc}.click()")
        lines.append("settle(page)" if action != "click" else "page.wait_for_timeout(300)")
    return lines


def _link_into(screen: Screen, screens_by_id, elements):
    """For a page whose URL embeds a database id: (page with an id-free URL, link element) that leads to it,
    so the test does not depend on an id that changes when the site's data is reseeded."""
    if screen.kind != "page" or locators.id_free_path(screen.path) == screen.path:
        return None
    for source in screens_by_id.values():
        if source.kind != "page" or source.id == screen.id or locators.id_free_path(source.path) != source.path:
            continue
        for el in source.elements:
            if el.kind == "link" and el.href and urlsplit(el.href).path == screen.path \
                    and el.locator.strategy == "role" and el.label:
                return source, el
    return None


def _step_code(step, screens_by_id, elements, entered: dict | None = None) -> list[str]:
    a = step.action
    if a == "goto":
        return _open_screen(screens_by_id[step.screen_id], screens_by_id, elements)
    if a == "reload":
        return ["page.reload(wait_until='domcontentloaded')", "settle(page)"]
    if a == "expect_url":
        return [f"expect_path(page, {locators.id_free_path(screens_by_id[step.screen_id].path)!r})"]
    if a == "expect_text":
        return [f"expect_text(page, {step.value!r})"]
    if a == "expect_order":
        return [f"expect_order(page, {step.value!r}, {step.other!r})"]
    if a == "expect_no_text":
        return [f"expect_no_text(page, {step.value!r})"]
    loc = locators.render(elements[step.element_id].locator)
    value = f"secret({step.secret_env!r})" if step.secret_env else repr(step.value or "")
    return {
        "click": [f"{loc}.click()", "settle(page)"],
        "fill": [f"{loc}.fill({value})"],
        "select": [f"{loc}.select_option(label={step.value!r})"],
        "check": [f"{loc}.check()"],
        "upload": [f"{loc}.set_input_files(sample_file({step.value!r}))", "settle(page)"],
        "drag": [f"{loc}.drag_to({locators.render(elements[step.other].locator) if step.other in elements else 'None'})",
                 "settle(page)"],
        "press": [f"{loc}.press({step.value!r})", "settle(page)"],
        "blur": [f"{loc}.blur()", "page.wait_for_timeout(300)"],
        "expect_visible": [f"expect({loc}).to_be_visible()"],
        "expect_hidden": [f"expect({loc}).to_be_hidden()"],
        "expect_enabled": [f"expect({loc}).to_be_enabled()"],
        "expect_disabled": [f"expect({loc}).to_be_disabled()"],
        "expect_value": [f"expect_field_value({loc}, {step.value!r})"],
        "expect_invalid": [f"expect_validity({loc}, False, {(entered or {}).get(step.element_id)!r})"],
        "expect_valid": [f"expect_validity({loc}, True)"],
        "expect_number": [f"expect_number({loc}, {_var(step.element_id)}, {step.value!r})"],
        "expect_changed": [f"expect_changed({loc}, {_var(step.element_id)})"],
        "expect_accessible_name": [f"expect_accessible_name({loc})"],
    }[a]


def render_tests(cases: list[TestCase], screens: list[Screen]) -> str:
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    lines = [
        '"""Generated by AutoTest from approved, validated test cases. Do not edit by hand."""',
        "from playwright.sync_api import expect",
        "",
        "from autotest_helpers import (choose, expect_accessible_name, expect_changed, expect_field_value, expect_number,",
        "                              expect_no_text, expect_order, expect_path, expect_text, expect_validity, goto, read_text, rx,",
        "                              sample_file, secret, settle)",
        "from autotest_lifecycle import (clean_up, confirm_in_dialog, expect_in_row, expect_not_in_row, new_record,",
        "                                own_control, panel_clean_up, panel_create, panel_delete, panel_record,",
        "                                panel_reject, panel_rename, panel_select, rename_record)",
        "",
    ]
    for case in cases:
        issues = validate_case(case, screens)
        if issues:
            raise ScriptValidationError(f"{case.id}: {issues[0]}")
        screen = screens_by_id[case.screen_id]
        doc = (f"{case.id} | {screen.id} {screen.name} | {case.functionality or '-'} | {case.category} | "
               f"priority={case.priority or '-'} | severity={case.severity or '-'} | "
               f"proves={case.verification_level or '-'}" +
               (" | requires test-environment mode" if any(s.action == "lifecycle" for s in case.steps) else
                " | requires approved writes" if case.requires_writes else "") +
               f"\n{case.title}\nExpected: {case.expected_result}" +
               "".join(f"\nVerifies: {v}" for v in case.verifies))
        lines += ["", "", f"def {func_name(case.id)}(page):", f"    {doc!r}"]
        if any(s.action == "lifecycle" for s in case.steps):
            lines += ["    " + code for code in lifecycle.render(case, screen, elements)]
            continue
        baseline = list(dict.fromkeys(s.element_id for s in case.steps
                                      if s.action in ("expect_number", "expect_changed")))
        entered: dict[str, str] = {}  # last value typed into each field, for "rejected" checks
        for n, step in enumerate(case.steps, 1):
            if step.action == "fill" and not step.secret_env:
                entered[step.element_id] = step.value or ""
            for code in _step_code(step, screens_by_id, elements, entered):
                lines.append(f"    {code}  # step {n}")
            if n == 1:  # values compared later are read once the case's first screen is open
                for element_id in baseline:
                    loc = locators.render(elements[element_id].locator)
                    lines.append(f"    {_var(element_id)} = read_text({loc})  # baseline")
    return "\n".join(lines) + "\n"


def script_index(source: str) -> dict[str, int]:
    """Test function name -> line number, for traceability in reports."""
    return {line.split("(")[0].removeprefix("def ").strip(): n
            for n, line in enumerate(source.splitlines(), 1) if line.startswith("def test_")}


def validate_script(source: str, filename: str = "<generated>") -> None:
    """AST allowlist: only expected imports, no dangerous builtins, only test_ functions."""
    try:
        tree = ast.parse(source, filename)
        compile(tree, filename, "exec")
    except SyntaxError as exc:
        raise ScriptValidationError(f"{filename}: syntax error at line {exc.lineno}: {exc.msg}") from exc
    allowed = TEST_FILE_IMPORTS if filename.startswith("test_") else ALLOWED_IMPORTS
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name not in allowed]
        elif isinstance(node, ast.ImportFrom):
            bad = [] if node.module in allowed else [node.module or "."]
        else:
            bad = []
        if bad:
            raise ScriptValidationError(f"{filename}: import of {bad} is not allowed")
        if isinstance(node, ast.Call) and filename.startswith("test_"):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name in FORBIDDEN_CALLS:
                raise ScriptValidationError(f"{filename}: call to '{name}' is not allowed (line {node.lineno})")
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Lambda)) and filename.startswith("test_"):
            raise ScriptValidationError(f"{filename}: unexpected construct {type(node).__name__}")
    if filename.startswith("test_"):
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("test_"):
                raise ScriptValidationError(f"{filename}: unexpected function {node.name}")
            if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef)):
                raise ScriptValidationError(f"{filename}: unexpected {type(node).__name__}")


def build_suite(cases: list[TestCase], screens: list[Screen], origin: str, out_dir: Path) -> Path:
    """Write a self-contained pytest suite for approved cases. Returns the suite directory."""
    manual = [c.id for c in cases if getattr(c, "automation", "automated") == "manual"]
    if manual:  # the pipeline leaves them out; a manual case must never become a script
        raise ScriptValidationError(f"Manual cases are never turned into scripts: {', '.join(manual)}")
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "autotest_helpers.py": HELPERS.format(origin=origin, hard_blocked=HARD_BLOCKED_PATH.pattern,
                                              telemetry=TELEMETRY_PATTERN.pattern, bot_text=BOT_CHALLENGE_TEXT.pattern,
                                              bot_js=BOT_CHALLENGE_JS),
        "conftest.py": CONFTEST,
        "autotest_writeguard.py": Path(writeguard.__file__).read_text(),
        "autotest_lifecycle.py": LIFECYCLE_HELPERS,
        "autotest_masking.py": Path(masking.__file__).read_text(),
        "test_generated.py": render_tests(cases, screens),
        "pytest.ini": "[pytest]\naddopts = -p no:cacheprovider\n",
    }
    samples.write_all(out_dir / "samples")  # AutoTest's own upload files (see app/samples.py)
    for name, source in files.items():
        if name.endswith(".py"):
            validate_script(source, name)
    for name, source in files.items():
        (out_dir / name).write_text(source)
    (out_dir / "index.json").write_text(json.dumps(script_index(files["test_generated.py"])))
    return out_dir
