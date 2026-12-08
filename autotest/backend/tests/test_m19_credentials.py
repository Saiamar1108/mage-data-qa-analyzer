"""Saved credentials (encrypted, secret values never returned) and automatic sign-in with them."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.credentials import CredentialError, CredentialStore, sign_in
from app.sessions import SessionError, SessionManager, SessionVault

USER, PASSWORD = "staff.member", "s3cret-Pass!"
EMAIL = "staff@example.test"

_FORM = """<!doctype html><html><head><title>Sign in</title></head><body><main><h1>Sign in</h1>
<form id="f"><label for="u">Username</label><input id="u" name="u" autocomplete="username">
<label for="p">Password</label><input id="p" name="p" type="password">
<label><input type="checkbox" name="remember"> Remember me</label>
<button type="submit">Sign in</button></form><p id="msg" role="alert"></p>
<form action="/search"><input name="q" placeholder="Search"></form>
<script>
document.getElementById("f").addEventListener("submit", e => {
  e.preventDefault();
  if (e.target.u.value === %(user)r && e.target.p.value === %(pw)r) {
    localStorage.setItem("staff_session", "ok"); location.href = "/home.html";
  } else { document.getElementById("msg").textContent = "Invalid username or password."; }
});
</script></main></body></html>"""

_TWO_STEP = """<!doctype html><html><body><main>
<form id="a"><label for="e">Email</label><input id="e" type="email"><button>Next</button></form>
<form id="b" hidden><label for="p">Password</label><input id="p" type="password"><button>Sign in</button></form>
<script>
let who = "";
document.getElementById("a").addEventListener("submit", e => { e.preventDefault(); who = document.getElementById("e").value;
  e.target.hidden = true; document.getElementById("b").hidden = false; });
document.getElementById("b").addEventListener("submit", e => { e.preventDefault();
  if (who === %(user)r && document.getElementById("p").value === %(pw)r) { localStorage.setItem("staff_session", "ok");
    location.href = "/home.html"; } });
</script></main></body></html>"""


@pytest.fixture(scope="module")
def site():
    pages = {"/login.html": _FORM % {"user": USER, "pw": PASSWORD},
             "/two-step.html": _TWO_STEP % {"user": EMAIL, "pw": PASSWORD},
             "/home.html": "<!doctype html><html><body><main><h1>Welcome</h1></main></body></html>"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/sso.html":  # hands the login to another origin, like a single sign-on provider
                port = self.server.server_address[1]
                body = f'<script>location.href="http://localhost:{port}/login.html"</script>'
            elif path in pages:
                body = pages[path]
            else:
                self.send_error(404)
                return
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOTEST_SESSION_KEY", raising=False)
    vault = SessionVault(tmp_path / "sessions")
    return CredentialStore(tmp_path / "db.sqlite3", vault), vault, tmp_path


def _login(store, site, password=PASSWORD, url="/login.html"):
    return store.create("Mage admin", "Login", [{"name": "Username", "value": USER},
                                               {"name": "Password", "value": password}], login_url=site + url)


def _has_session(state) -> bool:
    return any(item["name"] == "staff_session" for o in state["origins"] for item in o["localStorage"])


# ---- storage -------------------------------------------------------------------------------
def test_values_are_encrypted_and_secret_values_never_returned(store, site):
    creds, _, tmp = store
    meta = _login(creds, site)
    blobs = b"".join(p.read_bytes() for p in (tmp / "sessions").glob("cred-*.enc"))
    assert blobs and PASSWORD.encode() not in blobs and USER.encode() not in blobs
    assert PASSWORD.encode() not in (tmp / "db.sqlite3").read_bytes()
    shown = json.dumps(creds.list())
    assert PASSWORD not in shown and USER in shown  # the username is shown, the password never
    assert [f["secret"] for f in meta["fields"]] == [False, True]


def test_any_connection_with_any_fields_and_sensitive_names_are_always_secret(store):
    creds, _, _ = store
    meta = creds.create("Reporting warehouse", "Database",
                        [{"name": "Host", "value": "db.staging.local"}, {"name": "Port", "value": "5432"},
                         {"name": "API key", "value": "k-123456", "secret": False},  # forced secret anyway
                         {"name": "Client secret", "value": "zzz-999"}])
    assert {f["name"]: f["secret"] for f in meta["fields"]} == {"Host": False, "Port": False, "API key": True,
                                                                 "Client secret": True}
    assert "k-123456" not in json.dumps(meta) and "zzz-999" not in json.dumps(meta)
    assert creds.values(meta["id"])["API key"] == "k-123456"  # the backend can still use it


def test_update_keeps_secrets_that_are_not_retyped(store, site):
    creds, _, _ = store
    meta = _login(creds, site)
    creds.update(meta["id"], [{"name": "Username", "value": "someone.else"}, {"name": "Password", "value": None}])
    assert creds.values(meta["id"]) == {"Username": "someone.else", "Password": PASSWORD}


@pytest.mark.parametrize("fields,message", [
    ([{"name": "Username", "value": "x"}], "secret field for the password"),
    ([{"name": "1bad", "value": "x"}], "must start with a letter"),
    ([{"name": "Password", "value": "a"}, {"name": "password", "value": "b"}], "appears twice"),
])
def test_bad_credentials_are_refused(store, site, fields, message):
    creds, _, _ = store
    with pytest.raises(CredentialError, match=message):
        creds.create("x", "Login", fields, login_url=site + "/login.html")


def test_names_are_unique(store, site):
    creds, _, _ = store
    _login(creds, site)
    with pytest.raises(CredentialError, match="already exists"):
        _login(creds, site)


# ---- signing in ----------------------------------------------------------------------------
def test_signs_in_with_the_saved_login(store, site):
    creds, _, _ = store
    state = creds.sign_in(_login(creds, site)["id"])
    assert _has_session(state)
    assert creds.get(creds.list()[0]["id"])["last_used_at"]


def test_two_step_login_username_first(site):
    started = time.monotonic()
    assert _has_session(sign_in(site + "/two-step.html", site, EMAIL, PASSWORD))
    assert time.monotonic() - started < 10


def test_wrong_password_fails_with_the_page_message_and_no_values(site):
    with pytest.raises(CredentialError) as err:
        sign_in(site + "/login.html", site, USER, "wrong-Password-1", timeout_s=4)
    assert "Still on the login page" in str(err.value) and "Invalid username or password" in str(err.value)
    assert "wrong-Password-1" not in str(err.value) and USER not in str(err.value)


def test_stops_at_one_time_codes(demo_url):
    origin = demo_url.rsplit("/", 1)[0]
    with pytest.raises(CredentialError, match="one-time code"):
        sign_in(origin + "/login.html", origin, "demo", "demo123", timeout_s=5)


def test_never_types_on_another_origin(site):
    """A login page that hands over to another host (single sign-on) gets nothing typed into it."""
    with pytest.raises(CredentialError, match="single sign-on"):
        sign_in(site + "/sso.html", site, USER, PASSWORD, timeout_s=4)


# ---- sessions built from a credential --------------------------------------------------------
def _wait(manager, session_id, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        meta = manager.get(session_id)
        if meta["status"] not in ("starting", "waiting_for_user"):
            return meta
        time.sleep(0.2)
    raise AssertionError("sign-in did not finish")


def test_session_from_credential_is_signed_in_again_before_each_run(store, site):
    creds, vault, tmp = store
    manager = SessionManager(tmp / "db.sqlite3", vault, credentials=creds)
    cred = _login(creds, site)
    meta = _wait(manager, manager.start_auto(cred["id"])["id"])
    assert meta["status"] == "saved" and meta["credential_id"] == cred["id"]
    assert _has_session(vault.load(meta["id"]))
    first = meta["saved_at"]
    time.sleep(1.1)
    assert manager.refresh(meta["id"]) is True and manager.get(meta["id"])["saved_at"] > first
    # a password that stopped working stops the run with the reason, instead of exploring signed out
    creds.update(cred["id"], [{"name": "Username", "value": USER}, {"name": "Password", "value": "changed-123"}])
    import app.credentials as c
    old, c.SIGN_IN_TIMEOUT_S = c.SIGN_IN_TIMEOUT_S, 4
    try:
        with pytest.raises(SessionError, match="Automatic sign-in failed"):
            manager.refresh(meta["id"])
    finally:
        c.SIGN_IN_TIMEOUT_S = old
    creds.delete(cred["id"])
    assert manager.refresh(meta["id"]) is False  # deleted credential: the saved cookies are used as they are


def test_failed_automatic_sign_in_is_shown_not_saved(store, site):
    creds, vault, tmp = store
    manager = SessionManager(tmp / "db.sqlite3", vault, credentials=creds)
    cred = creds.create("SSO", "Login", [{"name": "Username", "value": USER}, {"name": "Password", "value": PASSWORD}],
                        login_url=site + "/sso.html")
    meta = _wait(manager, manager.start_auto(cred["id"])["id"])
    assert meta["status"] == "failed" and "single sign-on" in meta["error"] and PASSWORD not in meta["error"]


# ---- API -----------------------------------------------------------------------------------
def test_api_never_returns_or_audits_secret_values(api, site):
    client, main = api
    headers = {"Origin": "http://localhost:5173"}
    r = client.post("/api/credentials", headers=headers, json={
        "name": "Mage admin", "purpose": "Login", "login_url": site + "/login.html",
        "fields": [{"name": "Username", "value": USER}, {"name": "Password", "value": PASSWORD, "secret": True}]})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert PASSWORD not in r.text and PASSWORD not in client.get("/api/credentials").text
    r = client.put(f"/api/credentials/{cid}", headers=headers,
                   json={"fields": [{"name": "Username", "value": USER}, {"name": "Password"}]})
    assert r.status_code == 200 and main.credentials.values(cid)["Password"] == PASSWORD
    r = client.post(f"/api/credentials/{cid}/sign-in", headers=headers)
    assert r.status_code == 201
    meta = _wait(main.sessions, r.json()["id"])
    assert meta["status"] == "saved", meta
    assert any(s["id"] == meta["id"] for s in client.get("/api/sessions").json())
    audit = json.dumps(main.audit.list())
    assert "credential_create" in audit and PASSWORD not in audit and USER not in audit
    assert client.post("/api/credentials", headers={"Origin": "https://evil.example"},
                       json={"name": "x", "fields": [{"name": "Password", "value": "x"}]}).status_code == 403
    assert client.delete(f"/api/credentials/{cid}", headers=headers).status_code == 200
    assert client.get("/api/credentials").json() == []
