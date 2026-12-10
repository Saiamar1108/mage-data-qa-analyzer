"""Stage 3 regression tests: no false positives, blocked outcomes, intent de-duplication, log
classification, discovery de-duplication and the TC-026 search failure."""

import json
import os
import socket
import subprocess
import sys
import time

import pytest

from app import logclass
from app.codegen import build_suite
from app.executor import execute
from app.explorer import explore
from app.generator import generate
from app.models import Element, LocatorSpec, Screen, TestCase, TestCaseDraft, TestStep
from app.safety import (
    UnsafeTargetError, in_write_scope, is_bot_challenge, is_state_changing_url, may_visit_link, redact,
    request_decision, validate_target, validate_write_scope,
)
from app.steps import accept_drafts, validate_case
from tests.conftest import BACKEND, _free_port


# ---- fixtures ---------------------------------------------------------------------------
def _el(sid, n, kind, label, **kw):
    return Element(id=f"{sid}-E{n:02d}", kind=kind, label=label,
                   locator=LocatorSpec(strategy="role", role=kind if kind in ("link", "button") else None, value=label)
                   if kind in ("link", "button") else LocatorSpec(strategy="label", value=label), **kw)


def _shop():
    """S01 home (search + counter), S02 product (add), S03 login target, S04 search results via the form."""
    counter = lambda sid: _el(sid, 1, "link", "Cart (0)", href="http://h/cart", global_nav=True)  # noqa: E731
    login = lambda sid: _el(sid, 2, "link", "Log In", href="http://h/login", target_screen_id="S03", global_nav=True)  # noqa: E731
    home = Screen(id="S01", url="http://h/", path="/", headings=["Welcome"], elements=[
        counter("S01"), login("S01"),
        _el("S01", 3, "input", "Search", input_type="text", form_action="http://h/search", form_method="get"),
        _el("S01", 4, "button", "Go", form_action="http://h/search", form_method="get"),
        _el("S01", 5, "link", "First Post", href="http://h/blogs/first"),
    ])
    for e in home.elements[:2]:
        e.locator.name_pattern = r"^Cart \(\d+\)$" if "Cart" in e.label else None
    product = Screen(id="S02", url="http://h/p/1", path="/p/1", headings=["Grey jacket"], elements=[
        counter("S02"), login("S02"),
        _el("S02", 3, "button", "Add to Cart", writes=True, form_action="http://h/cart/add", form_method="post"),
        _el("S02", 4, "button", "Sold Out", disabled=True, form_action="http://h/cart/add", form_method="post"),
        _el("S02", 5, "link", "Cart", href="http://h/cart"),
    ])
    product.elements[0].locator.name_pattern = r"^Cart \(\d+\)$"
    login_s = Screen(id="S03", url="http://h/login", path="/login", headings=["Customer Login"], elements=[
        counter("S03"), login("S03")])
    results = Screen(id="S04", url="http://h/search?q=jacket", path="/search?q=jacket", headings=["Search Results"],
                     via={"form_action": "/search", "field": "q", "value": "jacket", "kind": "results",
                          "from_screen": "S01"},
                     elements=[_el("S04", 1, "link", "Grey jacket", href="http://h/p/1", target_screen_id="S02")])
    return [home, product, login_s, results]


def _draft(*steps, category="functional", title="Fixture case under test"):
    return TestCaseDraft(title=title, category=category, steps=list(steps),
                         expected_result="The checked element shows the 'fixture' state.")


G = lambda sid: TestStep(action="goto", screen_id=sid)  # noqa: E731


# ---- false-positive prevention (validator) -----------------------------------------------
def test_click_without_any_check_is_rejected():
    issues = validate_case(_draft(G("S02"), TestStep(action="click", element_id="S02-E05")), _shop())
    assert any("never checks its outcome" in i for i in issues)


def test_tautological_checks_after_a_click_are_rejected():
    """Run 6 regression: Gemini proposed 'click Next tip, expect Next tip visible' and 'submit the form,
    expect the page heading' - both pass even when the click does nothing."""
    screens = _shop()
    screens[0].elements.append(_el("S01", 6, "button", "Next tip"))
    same_control = _draft(G("S01"), TestStep(action="click", element_id="S01-E06"),
                          TestStep(action="expect_visible", element_id="S01-E06"))
    assert any("would also pass if the click did nothing" in i for i in validate_case(same_control, screens))
    old_heading = _draft(G("S01"), TestStep(action="click", element_id="S01-E06"),
                         TestStep(action="expect_text", value="Welcome"))
    assert any("would also pass if the click did nothing" in i for i in validate_case(old_heading, screens))
    # A check of something the click should change is evidence and stays accepted.
    navigates = _draft(G("S01"), TestStep(action="click", element_id="S01-E02"),
                       TestStep(action="expect_url", screen_id="S03"), category="navigation")
    assert validate_case(navigates, screens) == []
    # The link itself says 'Grey jacket': finding that text again passes even if the click did nothing (run 36
    # audit). The address of the page reached is what shows the click worked; the heading then adds content.
    link_text = _draft(G("S04"), TestStep(action="click", element_id="S04-E01"),
                       TestStep(action="expect_text", value="Grey jacket"), category="navigation")
    assert any("did nothing" in i for i in validate_case(link_text, screens))
    new_page = _draft(G("S04"), TestStep(action="click", element_id="S04-E01"),
                      TestStep(action="expect_url", screen_id="S02"),
                      TestStep(action="expect_text", value="Grey jacket"), category="navigation")
    assert not any("did nothing" in i for i in validate_case(new_page, screens))


def test_non_numeric_text_in_number_fields_is_rejected():
    """Run 8 regression: Gemini's 'Invalid quantity input type' typed 'abc' into input[type=number]; Playwright
    refuses, so the case failed with an error that looked like an application defect."""
    screens = _shop()
    screens[1].elements.append(_el("S02", 6, "input", "Quantity", input_type="number", min_value="1"))
    letters = _draft(G("S02"), TestStep(action="fill", element_id="S02-E06", value="abc"),
                     TestStep(action="expect_invalid", element_id="S02-E06"), category="invalid_input")
    assert any("number field" in i for i in validate_case(letters, screens))
    for ok in ("0", "-1", "2.5"):
        case = _draft(G("S02"), TestStep(action="fill", element_id="S02-E06", value=ok),
                      TestStep(action="expect_value", element_id="S02-E06", value=ok))
        assert not any("number field" in i for i in validate_case(case, screens))
    assert logclass.failure_kind("Locator.fill: Error: Cannot type text into input[type=number]") == "test_design"
    # Out-of-range numbers are invalid only when a min/max was actually observed (no invented rules).
    below_min = _draft(G("S02"), TestStep(action="fill", element_id="S02-E06", value="0"),
                       TestStep(action="expect_invalid", element_id="S02-E06"), category="boundary")
    assert validate_case(below_min, screens) == []
    screens[1].elements[-1].min_value = None
    assert any("no discovered constraint" in i for i in validate_case(below_min, screens))


def test_sauce_demo_run12_generation_regressions():
    """Run 12 (live sauce-demo) produced: 'Sign In increases My Cart by 1' (a login submit treated as an add to
    cart), 'type an email, expect that email' cases titled as a login/reset, and "'Forgot your password?' shows
    Wish list" (a marker that was already on the page)."""
    from app.heuristics import cases_for_screen
    screens = _shop()
    login = screens[2]
    login.elements += [
        _el("S03", 3, "input", "Email", input_type="email", form_action="http://h/account/login", form_method="post"),
        _el("S03", 4, "button", "Sign In", writes=True, form_action="http://h/account/login", form_method="post"),
        _el("S03", 5, "link", "Wish list", href="http://h/pages/wish"),
    ]
    titles = [c.title for c in cases_for_screen(login, "S01", screens)]
    assert not any("increases" in t for t in titles), titles
    assert any("increases" in c.title for c in cases_for_screen(screens[1], "S01", screens))  # real Add to Cart

    echo = _draft(G("S03"), TestStep(action="fill", element_id="S03-E03", value="user@example.com"),
                  TestStep(action="expect_value", element_id="S03-E03", value="user@example.com"))
    assert any("reads back the text it typed" in i for i in validate_case(echo, screens))

    state = Screen(id="S05", url="http://h/login", path="/login", kind="state", parent_id="S03",
                   trigger_label="Forgot your password?", entry=["S03-E05"], elements=[
                       _el("S05", 1, "link", "Wish list", href="http://h/pages/wish"),
                       _el("S05", 2, "input", "Recovery email", input_type="email")])
    shows = [c for c in cases_for_screen(state, "S01", [*screens, state]) if "shows" in c.title]
    assert shows and shows[0].steps[-1].element_id == "S05-E02", [c.title for c in shows]


def test_add_to_cart_needs_a_state_check_not_visibility():
    screens = _shop()
    old_style = _draft(G("S02"), TestStep(action="click", element_id="S02-E03"),
                       TestStep(action="expect_visible", element_id="S02-E01"))  # run 5's TC-065 pattern
    assert any("never verified" in i for i in validate_case(old_style, screens))
    verified = _draft(G("S02"), TestStep(action="click", element_id="S02-E03"),
                      TestStep(action="expect_number", element_id="S02-E01", value="+1"))
    assert validate_case(verified, screens) == []


def test_count_rules():
    screens = _shop()
    assert validate_case(_draft(G("S01"), TestStep(action="expect_number", element_id="S01-E01", value="=0")), screens) == []
    assert validate_case(_draft(G("S01"), TestStep(action="expect_number", element_id="S01-E01", value="=3")), screens)
    no_action = _draft(G("S01"), TestStep(action="expect_number", element_id="S01-E01", value="+1"))
    assert any("needs an action" in i for i in validate_case(no_action, screens))


def test_disabled_controls_are_checked_not_clicked():
    screens = _shop()
    assert any("observed disabled" in i for i in validate_case(
        _draft(G("S02"), TestStep(action="click", element_id="S02-E04"),
               TestStep(action="expect_number", element_id="S02-E01", value="+1")), screens))
    assert validate_case(_draft(G("S02"), TestStep(action="expect_disabled", element_id="S02-E04")), screens) == []
    assert validate_case(_draft(G("S02"), TestStep(action="expect_disabled", element_id="S02-E03")), screens)


def test_tc026_search_then_assert_on_the_page_it_left_is_rejected():
    """Run 5 TC-026: typed 'First Post' into the header search, submitted, then expected the blog page's
    'First Post' link. The submit leaves the page; that query's results page was never observed."""
    screens = _shop()
    tc026 = _draft(G("S01"), TestStep(action="fill", element_id="S01-E03", value="First Post"),
                   TestStep(action="click", element_id="S01-E04"),
                   TestStep(action="expect_visible", element_id="S01-E05"))
    assert any("never observed" in i for i in validate_case(tc026, screens))
    grounded = _draft(G("S01"), TestStep(action="fill", element_id="S01-E03", value="jacket"),
                      TestStep(action="click", element_id="S01-E04"), TestStep(action="expect_url", screen_id="S04"),
                      TestStep(action="expect_visible", element_id="S04-E01"))
    assert validate_case(grounded, screens) == []


def test_global_navigation_is_deduplicated_by_intent():
    screens = _shop()
    nav = lambda sid: _draft(G(sid), TestStep(action="click", element_id=f"{sid}-E02"),  # noqa: E731
                             TestStep(action="expect_url", screen_id="S03"), category="navigation",
                             title=f"Log In from {sid}")
    dups: list[dict] = []
    cases, rejected = accept_drafts([("S01", nav("S01"), "gemini"), ("S02", nav("S02"), "gemini")], screens,
                                    duplicates=dups)
    assert len(cases) == 1 and dups[0]["duplicate_of"] == "TC-001" and "same actions" in dups[0]["reason"]
    # different input -> different intent -> kept
    a = _draft(G("S01"), TestStep(action="fill", element_id="S01-E03", value="jacket"),
               TestStep(action="click", element_id="S01-E04"), TestStep(action="expect_url", screen_id="S04"), title="a")
    b = _draft(G("S01"), TestStep(action="fill", element_id="S01-E03", value="zzz"),
               TestStep(action="click", element_id="S01-E04"), TestStep(action="expect_number", element_id="S01-E01",
                                                                       value="=0"), title="b")
    cases, rejected = accept_drafts([("S01", a, "heuristic"), ("S01", b, "heuristic")], screens)
    assert len(cases) + len(rejected) == 2


def test_requires_writes_is_recorded():
    screens = _shop()
    cases, _ = accept_drafts([("S02", _draft(G("S02"), TestStep(action="click", element_id="S02-E03"),
                                            TestStep(action="expect_number", element_id="S02-E01", value="+1")),
                               "heuristic")], screens)
    assert cases[0].requires_writes


# ---- safety ------------------------------------------------------------------------------
def test_redaction_keeps_url_paths_but_masks_tokens():
    """Run 5 logs showed 'POST https://sauce-demo.myshopify.com/.[REDACTED]': paths were masked."""
    url = "POST https://sauce-demo.myshopify.com/.well-known/shopify/monorail/unstable/produce_batch"
    assert redact(url) == url
    assert "[REDACTED]" in redact("token abcDEF0123456789abcdefghijklmnopqrstuvwxyz0123")
    assert "[REDACTED]" in redact("Authorization: Bearer abcdef0123456789xyz")


def test_write_scope_rules():
    assert validate_write_scope(["/cart/*"]) == ["/cart/*"]
    for bad in ["/*", "/checkout/*", "/checkouts/*", "/account/delete", "cart"]:
        with pytest.raises(UnsafeTargetError):
            validate_write_scope([bad])
    assert in_write_scope("https://x/cart/add.js", "https://x", ["/cart/*"])
    assert in_write_scope("https://x/cart", "https://x", ["/cart/*"])
    assert not in_write_scope("https://y/cart/add", "https://x", ["/cart/*"])
    assert not in_write_scope("https://x/account/login", "https://x", ["/cart/*"])


def test_request_decisions():
    o = "https://x"
    assert request_decision("POST", "https://x/cart/add.js", "fetch", o, []) == "POST request (read-only mode)"
    assert request_decision("POST", "https://x/cart/add.js", "fetch", o, ["/cart/*"]) is None
    assert "outside" in request_decision("POST", "https://x/account/login", "document", o, ["/cart/*"])
    assert "destructive" in request_decision("GET", "https://x/checkouts/abc", "document", o, ["/cart/*"])
    assert request_decision("GET", "https://pay.stripe.com/x", "script", o, ["/cart/*"]) == "payment provider"
    assert request_decision("GET", "https://x/cart", "document", o, []) is None


def test_state_changing_links_are_never_visited():
    assert is_state_changing_url("https://x/cart/change?line=1&quantity=0")
    assert is_state_changing_url("https://x/logout.html") and is_state_changing_url("https://x/a?logout=1")
    assert not is_state_changing_url("https://x/products/add-on-socks")
    assert may_visit_link("Check Out", "https://x/cart")  # the label is destructive, the GET is not
    assert not may_visit_link("Log out", "https://x/session")
    assert not may_visit_link("x", "https://x/cart/change?line=1&quantity=0")


def test_bot_challenge_detection():
    assert is_bot_challenge({"selector": False, "text": "Your connection needs to be verified before you can proceed"})
    assert is_bot_challenge({"selector": True, "text": ""})
    assert not is_bot_challenge({"selector": False, "text": "Welcome to our shop"})


# ---- log classification ------------------------------------------------------------------
def test_log_classification_separates_harness_noise_from_defects():
    log = {
        "blocked_requests": [
            {"method": "POST", "url": "https://x/cart/add.js", "reason": "POST request (read-only mode)",
             "resource_type": "fetch", "same_origin": True, "telemetry": False, "app_write": True},
            {"method": "POST", "url": "https://x/.well-known/shopify/monorail/unstable/produce_batch",
             "reason": "POST request (read-only mode)", "resource_type": "fetch", "same_origin": True,
             "telemetry": True, "app_write": False}],
        "failed_requests": [
            {"method": "POST", "url": "https://x/cart/add.js", "error": "net::ERR_FAILED", "resource_type": "fetch"},
            {"method": "GET", "url": "https://analytics.example.net/p.gif", "error": "net::ERR_NAME_NOT_RESOLVED",
             "resource_type": "image"}],
        "console": [
            {"type": "error", "text": "Failed to load resource: net::ERR_FAILED", "url": "https://x/cart/add.js"},
            {"type": "error", "text": "TypeError: Failed to fetch", "url": "https://x/theme.js"},
            {"type": "error", "text": "Uncaught ReferenceError: foo is not defined", "url": "https://x/app.js"},
            {"type": "warning", "text": "[Deprecation] Something", "url": "https://x/app.js"}],
        "http_errors": [{"status": 404, "url": "https://x/missing", "method": "GET", "resource_type": "document"}],
        "page_errors": [],
    }
    events = logclass.classify(log, "https://x")
    summary = logclass.summary(events)
    assert summary["blocked"] == 3  # two aborted requests + the 'Failed to fetch' side effect
    assert summary["third_party"] == 1 and summary["browser"] == 1
    assert summary["application"] == 2  # the 404 + the ReferenceError
    assert not any("ERR_FAILED" in e["message"] and e["category"] != "blocked" for e in events)
    # Run 13 (sauce-demo): Chrome's FedCM notice in a fresh profile is a browser message, not a site defect.
    fedcm = logclass.classify({"console": [{"type": "error", "text": "Provider's accounts list is empty.",
                                            "url": "https://x/"}]}, "https://x")
    assert [e["category"] for e in fedcm] == ["browser"]
    assert logclass.app_writes_blocked(log) and logclass.failure_kind("AutoTest AUTOTEST_BLOCKED[bot_challenge]: x") == "bot_challenge"


# ---- end-to-end on DemoShop: blocked vs verified vs genuinely failing --------------------------
@pytest.fixture(scope="module")
def broken_demo_url():
    """DemoShop whose 'Add to cart' accepts the POST but stores nothing."""
    port = _free_port()
    proc = subprocess.Popen([sys.executable, str(BACKEND / "demo_server.py"), str(port)],
                            env={**os.environ, "DEMO_BROKEN_CART": "1"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/index.html"
    proc.terminate()
    proc.wait(timeout=5)


@pytest.fixture(scope="module")
def shop_run(demo_url, tmp_path_factory):
    target = validate_target(demo_url, authorized=False)
    out = tmp_path_factory.mktemp("shop")
    warnings: list[str] = []
    screens = explore(target.url, target.origin, out / "screens", max_screens=20, write_scope=["/cart/*"],
                      warnings=warnings)
    screens, cases, _ = generate(screens, designer=None)
    return target, out, screens, cases, warnings


def test_discovery_dedupes_and_finds_search_and_cart_state(shop_run):
    target, out, screens, cases, warnings = shop_run
    paths = [s.path for s in screens]
    assert "/products.html?featured=1" not in paths  # alias merged by <link rel=canonical>
    assert any("canonical" in w for w in warnings)
    assert {s.via["kind"] for s in screens if s.via} <= {"results", "no-results", "filter"}
    assert {"results", "no-results"} <= {s.via["kind"] for s in screens if s.via}
    # Run 11 regression: hidden fields of the search form (sauce-demo's type=product) are kept, not a crash.
    assert all("type=product" in s.url for s in screens if s.via and s.via["kind"] != "filter")
    cart_state = next(s for s in screens if s.setup)
    assert cart_state.path == "/cart.html" and any(e.label.startswith("Remove") for e in cart_state.elements)
    assert not any("/cart/remove" in p or "logout" in p for p in paths)
    assert any(e.disabled for s in screens for e in s.elements if e.label == "Sold out")


def test_write_states_get_screen_budget(demo_url, tmp_path):
    """Run 7 regression: with the default budget the static pages used every slot, so the cart-with-items state
    (and every quantity/remove case) silently disappeared in approved write mode."""
    target = validate_target(demo_url.replace("index.html", "products/1.html"), authorized=False)
    screens = explore(target.url, target.origin, tmp_path, max_screens=4, write_scope=["/cart/*"], interact=False)
    assert len(screens) <= 4
    assert any(s.setup and s.path == "/cart.html" for s in screens)


def _by_title(cases, results, text):
    by_id = {r.test_case_id: r for r in results}
    return next(by_id[c.id] for c in cases if text in c.title)


def test_read_only_mode_reports_writes_as_blocked(shop_run):
    target, out, screens, cases, _ = shop_run
    chosen = [c for c in cases if "increases 'Cart' by 1" in c.title] + [c for c in cases if "screen opens" in c.title][:2]
    suite = build_suite(chosen, screens, target.origin, out / "ro")
    results, _ = execute(suite, chosen, timeout_s=200, write_scope=[], origin=target.origin)
    add = _by_title(chosen, results, "increases 'Cart' by 1")
    assert add.outcome == "blocked" and "write mode" in add.message
    assert sum(r.outcome == "passed" for r in results) == 2  # read-only cases still run and pass


def test_runtime_guard_marks_unexpected_writes_blocked(shop_run):
    """Even if a case is not flagged as writing, a first-party write blocked during it makes it 'blocked'."""
    target, out, screens, cases, _ = shop_run
    add = next(c for c in cases if "increases 'Cart' by 1" in c.title)
    sneaky = add.model_copy(update={"requires_writes": False})
    suite = build_suite([sneaky], screens, target.origin, out / "sneaky")
    results, _ = execute(suite, [sneaky], timeout_s=120, write_scope=[], origin=target.origin)
    assert results[0].outcome == "blocked" and "safety guard blocked" in results[0].message


def test_approved_mode_verifies_cart_state(shop_run):
    target, out, screens, cases, _ = shop_run
    chosen = [c for c in cases if c.functionality == "Cart" and c.requires_writes]
    assert len(chosen) >= 6
    suite = build_suite(chosen, screens, target.origin, out / "rw")
    results, output = execute(suite, chosen, timeout_s=300, write_scope=["/cart/*"], origin=target.origin)
    assert all(r.outcome == "passed" for r in results), output[-3000:]


def test_broken_cart_fails_instead_of_passing(shop_run, broken_demo_url):
    """The regression that matters most: a cart that silently drops items must FAIL, not pass."""
    target, out, screens, cases, _ = shop_run
    add = next(c for c in cases if "increases 'Cart' by 1" in c.title)
    broken = validate_target(broken_demo_url, authorized=False)
    suite = build_suite([add], screens, broken.origin, out / "broken")
    results, _ = execute(suite, [add], timeout_s=120, write_scope=["/cart/*"], origin=broken.origin, max_retries=0)
    assert results[0].outcome == "failed" and results[0].failure_kind == "assertion"


def test_script_index_traceability(shop_run):
    target, out, screens, cases, _ = shop_run
    suite = build_suite(cases[:3], screens, target.origin, out / "idx")
    index = json.loads((suite / "index.json").read_text())
    source = (suite / "test_generated.py").read_text().splitlines()
    for name, line in index.items():
        assert source[line - 1].startswith(f"def {name}(")


# ---- honest metrics -----------------------------------------------------------------------
def test_stability_needs_two_executions():
    """One execution is trivially 'consistent with itself': report unknown, never 100%."""
    from app import reporter
    from app.models import TestResult
    screen = Screen(id="S01", url="http://h/", path="/")
    case = TestCase(id="TC-001", screen_id="S01", title="t", category="positive", expected_result="x",
                    steps=[TestStep(action="goto", screen_id="S01")])
    first = reporter.summarize([screen], [case], [TestResult(test_case_id="TC-001", outcome="passed")])
    assert first["stability"]["executions"] == 1 and first["stability"]["consistent_pct"] is None
    second = reporter.summarize([screen], [case], [TestResult(test_case_id="TC-001", outcome="passed")],
                                history=first["execution_history"])
    assert second["stability"]["executions"] == 2 and second["stability"]["consistent_pct"] == 100.0
