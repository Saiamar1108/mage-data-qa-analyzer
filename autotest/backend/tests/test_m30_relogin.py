"""Phase 8f: when the session expires during a run, AutoTest signs in again with the saved credential (it types the
username and password on the login page and checks it worked) and carries on, while exploring and while the
generated tests run. Without a credential, or when signing in fails, pages are reported and tests blocked:
never explored signed out as if nothing happened, never passed."""
from __future__ import annotations

import http.server
import secrets
import socket
import socketserver
import threading
from urllib.parse import parse_qs

import pytest

from app import codegen, executor
from app.credentials import sign_in
from app.explorer import explore
from app.generator import generate
from app.safety import validate_target

USER, PASSWORD = "qa-user", "s3cret-Pass!"
PAGES = {f"/p{i}": f"Report {i}" for i in range(1, 7)}
LOGIN = (b"<html><body><h1>Sign in</h1><form method=post action=/login>"
         b"<label>Username <input name=u></label><label>Password <input type=password name=p></label>"
         b"<button type=submit>Sign in</button></form></body></html>")


class Site:
    """Each session token is good for `views` protected page views, then the site sends the browser to /login."""

    def __init__(self, views: int):
        self.views, self.tokens, self.sign_ins = views, {}, 0
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _cookie(self):
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == "sid":
                        return v
                return None

            def _html(self, body: bytes, status=200, headers=()):
                self.send_response(status)
                self.send_header("Content-Type", "text/html")
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/login":
                    return self._html(LOGIN)
                if path != "/" and path not in PAGES:
                    return self._html(b"no", 404)
                token = self._cookie()
                if site.tokens.get(token, 0) <= 0:
                    return self._html(b"", 302, [("Location", "/login")])
                site.tokens[token] -= 1
                if path == "/":
                    links = "".join(f'<li><a href="{p}">{t}</a></li>' for p, t in PAGES.items())
                    return self._html(f"<html><body><h1>Home</h1><ul>{links}</ul></body></html>".encode())
                return self._html(f"<html><body><h1>{PAGES[path]}</h1><a href='/'>Home</a></body></html>".encode())

            def do_POST(self):
                form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
                if form.get("u") == [USER] and form.get("p") == [PASSWORD]:
                    token = secrets.token_hex(8)
                    site.tokens[token] = site.views
                    site.sign_ins += 1
                    return self._html(b"", 303, [("Location", "/"), ("Set-Cookie", f"sid={token}; Path=/")])
                return self._html(LOGIN.replace(b"<form", b"<p role=alert>Wrong username or password</p><form"))

            def log_message(self, *a):
                pass

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.target = validate_target(f"http://127.0.0.1:{port}/", authorized=False)
        self.login_url = self.target.origin + "/login"

    def sign_in(self, password: str = PASSWORD) -> dict:
        return sign_in(self.login_url, self.target.origin, USER, password)


@pytest.fixture()
def site():
    s = Site(views=3)
    yield s
    s.server.shutdown()


def test_exploring_signs_in_again_when_the_session_expires(site, tmp_path):
    warnings: list[str] = []
    gaps: dict = {}
    screens = explore(site.target.url, site.target.origin, tmp_path, max_screens=10, interact=False,
                      storage_state=site.sign_in(), login_url=site.login_url, warnings=warnings, gaps=gaps,
                      relogin=site.sign_in)
    explored = {s.path for s in screens}
    assert set(PAGES) <= explored and "/login" not in explored
    assert site.sign_ins >= 3  # the first sign-in, then again each time 3 page views were used up
    assert any("signed in again with the saved credential, checked it worked" in w for w in warnings)
    assert gaps["login_redirects"]["total"] == 0


def test_when_signing_in_again_fails_the_pages_are_reported_not_explored(site, tmp_path):
    warnings: list[str] = []
    gaps: dict = {}
    calls = []

    def bad_relogin():
        calls.append(1)
        try:
            return site.sign_in(password="wrong")
        except Exception:  # noqa: BLE001 - CredentialError: still on the login page
            return None

    screens = explore(site.target.url, site.target.origin, tmp_path, max_screens=10, interact=False,
                      storage_state=site.sign_in(), login_url=site.login_url, warnings=warnings, gaps=gaps,
                      relogin=bad_relogin)
    assert calls  # it tried
    assert any("signing in again with the saved credential failed" in w for w in warnings)
    assert gaps["login_redirects"]["total"] >= 1
    assert len({s.path for s in screens} & set(PAGES)) < len(PAGES)  # some pages could not be explored


def _suite(site, tmp_path):
    fresh = Site(views=100)  # explore on a site that does not expire, then run the tests against `site`
    try:
        screens = explore(fresh.target.url, fresh.target.origin, tmp_path / "x", max_screens=10, interact=False,
                          storage_state=fresh.sign_in(), login_url=fresh.login_url)
    finally:
        fresh.server.shutdown()
    screens, cases, _w = generate(screens, None, lambda m: None)
    cases = [c for c in cases if not c.requires_writes and c.automation != "manual" and c.screen_id != "S01"]
    assert len(cases) >= 6
    suite = codegen.build_suite(cases, screens, site.target.origin, tmp_path / "suite")
    return suite, cases


def _state_file(tmp_path, state) -> str:
    import json
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state))
    return str(path)


def test_tests_that_find_the_session_expired_are_re_run_after_signing_in_again(site, tmp_path):
    suite, cases = _suite(site, tmp_path)
    state_path = _state_file(tmp_path, site.sign_in())
    renewed = []

    def refresh() -> bool:
        import json
        from pathlib import Path
        Path(state_path).write_text(json.dumps(site.sign_in()))
        renewed.append(1)
        return True

    site.views = 2  # each new session is good for two page views: several tests will be sent to /login
    results, output = executor.execute(suite, cases, timeout_s=300, max_retries=0, origin=site.target.origin,
                                       extra_env={"AUTOTEST_STORAGE_STATE": state_path, "AUTOTEST_LOGIN_PATH": "/login"},
                                       refresh_session=refresh, workers=1)
    outcomes = {r.test_case_id: r.outcome for r in results}
    assert renewed, output
    assert "signing in again with the saved credential worked" in output
    # every test either passed after a fresh sign-in, or is still blocked as signed out: none failed, none passed
    # while on the login page
    assert set(outcomes.values()) <= {"passed", "blocked"}
    assert sum(o == "passed" for o in outcomes.values()) > len(cases) // 2
    for r in results:
        if r.outcome == "blocked":
            assert "session expired" in r.message.lower() or "signed out" in r.message.lower()


def test_without_a_credential_expired_tests_are_blocked_never_passed(site, tmp_path):
    suite, cases = _suite(site, tmp_path)
    state_path = _state_file(tmp_path, site.sign_in())
    site.tokens = {k: 1 for k in site.tokens}  # one page view left
    results, _ = executor.execute(suite, cases, timeout_s=300, max_retries=0, origin=site.target.origin,
                                  extra_env={"AUTOTEST_STORAGE_STATE": state_path, "AUTOTEST_LOGIN_PATH": "/login"})
    outcomes = [r.outcome for r in results]
    assert outcomes.count("passed") <= 1
    assert outcomes.count("blocked") >= len(cases) - 1 and "failed" not in outcomes
    assert all("Signed out" in r.message for r in results if r.outcome == "blocked")


def test_the_password_never_reaches_the_output_or_messages(site, tmp_path):
    suite, cases = _suite(site, tmp_path)
    state_path = _state_file(tmp_path, site.sign_in())
    results, output = executor.execute(suite, cases[:2], timeout_s=120, max_retries=0, origin=site.target.origin,
                                       extra_env={"AUTOTEST_STORAGE_STATE": state_path,
                                                  "AUTOTEST_LOGIN_PATH": "/login"},
                                       refresh_session=lambda: bool(site.sign_in()))
    assert PASSWORD not in output and all(PASSWORD not in (r.message or "") for r in results)


def test_pipeline_signs_in_again_only_with_a_saved_credential(tmp_path):
    import json

    from app.pipeline import Pipeline
    from app.sessions import SessionError

    class Vault:
        def load(self, _sid):
            return {"cookies": [{"name": "sid", "value": "new"}], "origins": []}

    class Sessions:
        vault = Vault()

        def __init__(self, meta, ok=True):
            self.meta, self.ok, self.calls = meta, ok, 0

        def get(self, _sid):
            return self.meta

        def refresh(self, _sid):
            self.calls += 1
            if not self.ok:
                raise SessionError("Automatic sign-in failed: wrong password")
            return True

    p = Pipeline.__new__(Pipeline)
    p.sessions = Sessions({"credential_id": None})
    assert p._relogin("s1", print) is None  # manual login: only the person can sign in again

    p.sessions = Sessions({"credential_id": "c1"})
    messages: list[str] = []
    assert p._relogin("s1", messages.append)() == Vault().load("s1")
    assert messages == ["Signed in again with the saved credential"]

    state_file = tmp_path / "state.json"
    state_file.write_text("{}")
    assert p._refresh_file("s1", state_file)() is True
    assert json.loads(state_file.read_text())["cookies"][0]["value"] == "new"

    p.sessions = Sessions({"credential_id": "c1"}, ok=False)
    assert p._refresh_file("s1", state_file)() is False
