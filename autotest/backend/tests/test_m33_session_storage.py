"""Login sessions keep the tab's session storage too.

Some single-page apps keep part of their sign-in in sessionStorage (the Mage Data app's login guard checks
``sessionStorage.roles``). Playwright's saved state has no session storage, so such an app looked signed out in
every new page. AutoTest now saves it with the login and restores it in every page it opens: exploring and the
generated tests stay signed in. Without it, the same app sends every page to the login page.
"""
from __future__ import annotations

import pytest

from app import browserstate, codegen, executor
from app.credentials import sign_in
from app.explorer import explore
from app.generator import generate
from app.safety import validate_target
from tests.test_m28_controls import _serve

LOGIN = b"""<!doctype html><html><head><title>Sign in</title></head><body><h1>Sign in</h1>
<form id=f><label for=u>Username</label><input id=u required>
<label for=p>Password</label><input id=p type=password required>
<button type=submit>Login</button></form><p id=err role=alert></p>
<script>
document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  if (document.getElementById('u').value === 'tester' && document.getElementById('p').value === 'pw-for-tests-only') {
    sessionStorage.setItem('roles', '["Administrator"]');
    location.href = '/app.html';
  } else { document.getElementById('err').textContent = 'Wrong username or password'; }
});
</script></body></html>"""

APP = b"""<!doctype html><html><head><title>Console</title>
<script>if (!sessionStorage.getItem('roles')) location.replace('/login.html');</script></head><body>
<h1>Admin console</h1><p>Signed in as an administrator.</p>
<button onclick="document.getElementById('o').textContent='Audit log opened'">Open audit log</button><p id=o></p>
</body></html>"""


@pytest.fixture(scope="module")
def site():
    server, port = _serve({"/login.html": LOGIN, "/app.html": APP})
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


@pytest.fixture(scope="module")
def state(site):
    return sign_in(f"{site}/login.html", site, "tester", "pw-for-tests-only")


def test_sign_in_saves_the_tabs_session_storage(site, state):
    assert state[browserstate.KEY] == {site: {"roles": '["Administrator"]'}}
    assert browserstate.summary(state) == 1


def test_exploring_stays_signed_in_only_with_session_storage(site, state, tmp_path):
    target = validate_target(f"{site}/app.html", authorized=False)
    with_it = explore(target.url, target.origin, tmp_path / "a", max_screens=3, storage_state=state)
    assert with_it[0].title == "Console" and with_it[0].path == "/app.html"
    without = {k: v for k, v in state.items() if k != browserstate.KEY}
    signed_out = explore(target.url, target.origin, tmp_path / "b", max_screens=3, storage_state=without)
    assert all(s.title != "Console" for s in signed_out)  # the app sent it to the login page


def test_generated_tests_stay_signed_in(site, state, tmp_path):
    import json

    target = validate_target(f"{site}/app.html", authorized=False)
    screens = explore(target.url, target.origin, tmp_path / "s", max_screens=3, storage_state=state)
    screens, cases, _w = generate(screens, None, lambda m: None)
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    assert picked
    suite = codegen.build_suite(picked, screens, target.origin, tmp_path / "suite")
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(state))
    results, _ = executor.execute(suite, picked, timeout_s=300, write_mode="read_only", origin=target.origin,
                                  extra_env={"AUTOTEST_STORAGE_STATE": str(state_file)})
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad


def test_restore_keeps_values_the_app_changed():
    script = browserstate.restore_script({browserstate.KEY: {"http://a": {"roles": "x"}}})
    assert "sessionStorage.getItem(k) === null" in script  # only missing keys are put back
    assert browserstate.restore_script({}) is None


SLOW_LOGIN = b"""<!doctype html><html><head><title>Sign in</title>
<script async src="/slow-app.js"></script></head><body><div id=root>Loading...</div></body></html>"""
SLOW_APP = b"""document.getElementById('root').innerHTML = '<form id=f><input id=u placeholder=Username>' +
  '<input id=p type=password placeholder=Password><button>Login</button></form>';
document.getElementById('f').addEventListener('submit', e => { e.preventDefault();
  sessionStorage.setItem('roles', 'x'); location.href = '/app.html'; });"""


def _slow_site(delay_s: float):
    import http.server
    import socket
    import socketserver
    import threading
    import time as _time

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow-app.js":
                _time.sleep(delay_s)  # a big bundle over a slow connection
                body, kind = SLOW_APP, "text/javascript"
            else:
                body, kind = (SLOW_LOGIN if self.path == "/login.html" else APP), "text/html"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{port}"


def test_a_slow_login_page_is_waited_for_and_reported_as_slow():
    """The form appears only after a slow script: AutoTest waits for it within the sign-in time limit, and when it
    never arrives says the page was still loading, not that the login URL is wrong."""
    from app.credentials import CredentialError

    server, site = _slow_site(8)
    try:
        state = sign_in(f"{site}/login.html", site, "tester", "pw-for-tests-only", timeout_s=20)
        assert state[browserstate.KEY][site]["roles"] == "x"
        with pytest.raises(CredentialError) as err:
            sign_in(f"{site}/login.html", site, "tester", "pw-for-tests-only", timeout_s=1)
        assert "still loading" in str(err.value) or "did not finish loading" in str(err.value)
        assert "Check the login URL" not in str(err.value)
    finally:
        server.shutdown()
