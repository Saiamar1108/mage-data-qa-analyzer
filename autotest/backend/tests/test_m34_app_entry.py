"""Apps whose server serves only the entry page.

The Mage Data app answers ``/mage/`` but redirects every inner path to an HTTP login address that fails. AutoTest
used to give up ("No screens could be explored"). Now it opens the entry page and lets the app's own router show
the page, reports the server behaviour as a finding, and the generated tests open pages the same way. A site whose
redirects are real keeps direct loads.
"""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading

import pytest

from app import approute, codegen, executor
from app.explorer import explore
from app.generator import generate
from app.safety import validate_target

SPA = b"""<!doctype html><html><head><title>Console</title></head><body>
<nav><a href="/app/users" data-r>Users</a> <a href="/app/licenses" data-r>Licenses</a></nav><main id=m></main>
<script>
const views = {
  '/app/': '<h1>Home</h1><p>Welcome to the console.</p>',
  '/app/users': '<h1>Users</h1><table><tr><th>Name</th></tr><tr><td>Ada</td></tr></table>',
  '/app/licenses': '<h1>Licenses</h1><p>2 active licenses</p><label for=f>Filter</label><input id=f>' +
                   '<button onclick="this.nextSibling.textContent=\\'Details shown\\'">Show details</button><span></span>',
};
function show() {
  if (location.pathname === '/app/private') { history.replaceState(null, '', '/app/login'); }  // signed out
  if (location.pathname === '/app/login') { document.getElementById('m').innerHTML = '<h1>Sign in</h1>'; return; }
  document.getElementById('m').innerHTML = views[location.pathname] || '<h1>Not found</h1>';
}
document.addEventListener('click', e => {
  const a = e.target.closest('a[data-r]'); if (!a) return;
  e.preventDefault(); history.pushState(null, '', a.getAttribute('href')); show();
});
addEventListener('popstate', show); show();
</script></body></html>"""


DIRECT: list[str] = []  # inner paths requested directly from the server


def _serve(broken_login: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path.startswith("/app/") and path != "/app/":
                DIRECT.append(path)
            if path in ("/app/", "/app"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(SPA)
            elif path.startswith("/app/"):  # inner paths are not served: off to a login that fails
                self.send_response(302)
                self.send_header("Location", broken_login)
                self.end_headers()
            elif path == "/old":  # a real redirect on an ordinary site
                self.send_response(301)
                self.send_header("Location", "/new")
                self.end_headers()
            else:
                body = b"<html><head><title>New</title></head><body><h1>New page</h1></body></html>"
                self.send_response(200 if path == "/new" else 404)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


@pytest.fixture(scope="module")
def site():
    with socket.socket() as sock:  # nothing listens here: the redirect target fails, as Mage's does
        sock.bind(("127.0.0.1", 0))
        dead = sock.getsockname()[1]
    server, port = _serve(f"http://127.0.0.1:{dead}/app/login")
    origin = f"http://127.0.0.1:{port}"
    approute.forget(origin)
    yield origin
    approute.forget(origin)
    server.shutdown()


@pytest.fixture(scope="module")
def explored(site, tmp_path_factory):
    target = validate_target(f"{site}/app/users", authorized=False)
    screens = explore(target.url, target.origin, tmp_path_factory.mktemp("entry"), max_screens=6)
    return target, screens


def test_inner_pages_are_explored_through_the_entry_page(explored):
    _target, screens = explored
    paths = {s.path: s.title for s in screens}
    assert "/app/users" in paths and "/app/licenses" in paths
    users = next(s for s in screens if s.path == "/app/users")
    assert "Ada" in users.model_dump_json()


def test_the_server_behaviour_is_reported(explored):
    target, _ = explored
    found = approute.finding(target.origin)
    assert found["entry"] == "/app/" and found["example"] == "/app/users"
    assert found["redirected_to"].endswith("/app/login")


def test_generated_tests_open_pages_the_same_way(explored, tmp_path):
    target, screens = explored
    screens, cases, _w = generate(screens, None, lambda m: None)
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    assert picked
    suite = codegen.build_suite(picked, screens, target.origin, tmp_path / "suite")
    results, _ = executor.execute(suite, picked, timeout_s=300, write_mode="read_only", origin=target.origin,
                                  extra_env={"AUTOTEST_APP_ENTRY": approute.finding(target.origin)["entry"]})
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad
    without, _ = executor.execute(suite, picked, timeout_s=300, write_mode="read_only", origin=target.origin)
    assert any(r.outcome != "passed" for r in without)  # without it the server's redirect fails them


def test_real_redirects_keep_direct_loads(site, tmp_path):
    from playwright.sync_api import sync_playwright

    other = site.replace("127.0.0.1", "localhost")  # its own origin, so its own decision
    approute.forget(other)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        approute.goto(page, f"{other}/old")
        assert page.url.endswith("/new")
        b.close()
    assert approute.entry_for(other) is None and approute.finding(other) is None
    approute.forget(other)


READONLY = b"""<!doctype html><html><head><title>User</title></head><body><h1>User</h1><form>
<label for=u>Username</label><input id=u value="ADMIN" pattern="^[a-z]*$" readonly>
<label for=e>Email</label><input id=e pattern="^[a-z]+@[a-z]+[.][a-z]+$"></form></body></html>"""


def test_read_only_fields_get_no_typing_tests(tmp_path):
    """A username shown read-only for an existing user cannot be typed into: no test or probe may try."""
    from tests.test_m28_controls import _serve as serve_pages

    server, port = serve_pages({"/user.html": READONLY})
    try:
        target = validate_target(f"http://127.0.0.1:{port}/user.html", authorized=False)
        screens = explore(target.url, target.origin, tmp_path, max_screens=8, coverage="full", time_budget_s=120)
        fields = {e.label: e for e in screens[0].elements if e.kind == "input"}
        assert fields["Username"].readonly and not fields["Email"].readonly
        _s, cases, _w = generate(screens, None, lambda m: None)
        typed = {s.element_id for c in cases for s in c.steps if s.action == "fill"}
        assert fields["Username"].id not in typed and fields["Email"].id in typed
        assert not any(sc.trigger_label == "Username" for sc in screens[1:])
    finally:
        server.shutdown()


def test_a_signed_out_app_page_is_kept_not_loaded_directly(explored):
    """The app sends a page to its login screen (session expired): AutoTest keeps that screen, so the sign-out
    is seen and handled, instead of loading the address directly into the server's broken redirect."""
    from playwright.sync_api import sync_playwright

    target, _ = explored
    approute.remember(target.origin, "/app/")
    DIRECT.clear()
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        assert approute.goto(page, f"{target.origin}/app/private") is None
        assert page.url.endswith("/app/login") and "Sign in" in page.content()
        b.close()
    assert DIRECT == []


def test_a_control_whose_try_fails_is_reported_not_dropped(site, tmp_path, monkeypatch):
    """Every try of a control after the first page load fails (as when the server stopped answering): the
    controls are listed as not tested, with the reason, instead of disappearing from the report."""
    from playwright.sync_api import Error as PlaywrightError

    real, calls = approute.goto, {"n": 0}

    def flaky(page, url, **kw):
        calls["n"] += 1
        if calls["n"] > 1:
            raise PlaywrightError("Page.goto: Timeout 15000ms exceeded.")
        return real(page, url, **kw)

    monkeypatch.setattr(approute, "goto", flaky)
    target = validate_target(f"{site}/app/licenses", authorized=False)
    gaps: dict = {}
    explore(target.url, target.origin, tmp_path, max_screens=4, coverage="full", time_budget_s=60, gaps=gaps)
    failed = gaps["failed_probes"]
    assert failed["total"] >= 1
    item = failed["items"][0]
    assert item["path"] == "/app/licenses" and "Timeout" in item["reason"] and item["controls"] >= 1


def test_case_review_rejects_typing_into_read_only_fields_and_rereading_a_chosen_option():
    """Gemini proposed both on the Mage Users page: typing into the read-only username, and 'checking' a sort
    dropdown by finding the option it had just chosen. Neither proves anything; both are rejected."""
    from app.models import Element, LocatorSpec, Screen, TestCaseDraft, TestStep
    from app.steps import accept_drafts

    user = Element(id="S01-E01", kind="input", label="Username", readonly=True,
                   locator=LocatorSpec(strategy="placeholder", value="Username"))
    sort = Element(id="S01-E02", kind="select", label="Sort", options=["Choose", "Username ascending"],
                   locator=LocatorSpec(strategy="css", value="#sort"))
    screen = Screen(id="S01", url="http://x.test/users", path="/users", title="Users", headings=["Users"],
                    elements=[user, sort], texts=["Users", "Username ascending"])
    typed = TestCaseDraft(title="Username rejects spaces", category="invalid_input",
                          expected_result="The username field marks 'a b' invalid.", steps=[
        TestStep(action="goto", screen_id="S01"), TestStep(action="fill", element_id="S01-E01", value="a b"),
        TestStep(action="expect_invalid", element_id="S01-E01")])
    reread = TestCaseDraft(title="Sort users ascending", category="functional",
                           expected_result="Users are sorted by username.", steps=[
        TestStep(action="goto", screen_id="S01"), TestStep(action="select", element_id="S01-E02",
                                                           value="Username ascending"),
        TestStep(action="expect_text", value="Username ascending")])
    accepted, rejected = accept_drafts([("S01", typed, "gemini"), ("S01", reread, "gemini")], [screen])
    assert accepted == []
    joined = " ".join(rejected)
    assert "read-only" in joined and "just chose" in joined
