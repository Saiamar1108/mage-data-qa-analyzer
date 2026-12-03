import json
import os
import stat
import time

import pytest
from playwright.sync_api import sync_playwright

from app.codegen import build_suite
from app.executor import execute
from app.explorer import explore, screen_key
from app.models import TestCase, TestStep
from app.safety import redact, validate_target
from app.sessions import SessionError, SessionManager, SessionVault


def _origin(demo_url):
    return validate_target(demo_url, authorized=False).origin


def scripted_login(origin):
    """Stands in for the human: performs the demo login + OTP and returns the storage state."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        page.goto(origin + "/login.html")
        page.fill("#username", "demo")
        page.fill("#password", "demo123")
        page.get_by_role("button", name="Sign in", exact=True).click()
        page.fill("#otp", "246810")
        page.get_by_role("button", name="Verify").click()
        page.wait_for_url("**/members.html")
        state = context.storage_state()
        browser.close()
        return state


@pytest.fixture(scope="module")
def demo_state(demo_url):
    return scripted_login(_origin(demo_url))


@pytest.fixture(scope="module")
def auth_screens(demo_url, demo_state, tmp_path_factory):
    origin = _origin(demo_url)
    warnings: list[str] = []
    screens = explore(origin + "/index.html", origin, tmp_path_factory.mktemp("auth"), max_screens=30,
                      storage_state=demo_state, login_url=origin + "/login.html", warnings=warnings)
    return screens, warnings


# ---- sessions & secrets ----------------------------------------------------------------
def test_vault_encrypts_with_private_permissions(tmp_path, demo_state, monkeypatch):
    monkeypatch.delenv("AUTOTEST_SESSION_KEY", raising=False)
    vault = SessionVault(tmp_path / "sessions")
    vault.save("abc123", demo_state)
    blob = (tmp_path / "sessions" / "abc123.enc").read_bytes()
    token = demo_state["origins"][0]["localStorage"][0]["value"]
    assert token.encode() not in blob and b"demo_session" not in blob
    assert stat.S_IMODE(os.stat(tmp_path / "sessions" / "abc123.enc").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "sessions" / ".key").st_mode) == 0o600
    assert vault.load("abc123") == demo_state
    with vault.temp_file("abc123", tmp_path / "tmp") as f:
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600 and json.loads(f.read_text()) == demo_state
    assert not f.exists()
    with pytest.raises(SessionError):
        vault.load("../../etc")


def test_redact_removes_values_and_tokens():
    snap = '- textbox "Display name": Demo User\n- heading "Hi" [level=1]\n- text: token=abcdef123456'
    out = redact(snap + " Authorization: Bearer abcdefghijklmnop.qrstuv eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl")
    assert "Demo User" not in out and "abcdef123456" not in out and "eyJ" not in out and "Bearer abc" not in out
    assert '- textbox "Display name"' in out and 'heading "Hi"' in out


def test_manual_login_lifecycle_headless(tmp_path, demo_url):
    manager = SessionManager(tmp_path / "db.sqlite3", SessionVault(tmp_path / "s"), headless=True)
    meta = manager.start("Demo", _origin(demo_url) + "/login.html", authorized=False)
    for _ in range(100):
        if manager.get(meta["id"])["status"] == "waiting_for_user":
            break
        time.sleep(0.1)
    manager.finish(meta["id"])
    for _ in range(100):
        if manager.get(meta["id"])["status"] == "saved":
            break
        time.sleep(0.1)
    saved = manager.get(meta["id"])
    assert saved["status"] == "saved" and saved["origin"] == _origin(demo_url)
    assert "cookies" not in saved and "origins" not in json.dumps(saved)
    assert manager.usable(meta["id"], _origin(demo_url))
    with pytest.raises(SessionError):
        manager.usable(meta["id"], "http://other.test")
    manager.delete(meta["id"])
    assert manager.get(meta["id"]) is None


def test_other_processes_do_not_cancel_live_logins(tmp_path):
    vault = SessionVault(tmp_path / "s")
    a = SessionManager(tmp_path / "db.sqlite3", vault, headless=True)
    with a._conn() as db:
        db.execute("INSERT INTO auth_sessions (id, name, origin, login_url, status, created_at)"
                   " VALUES ('live1', 'x', 'http://h', 'http://h/login', 'waiting_for_user', 'now')")
    SessionManager(tmp_path / "db.sqlite3", vault)  # e.g. a benchmark or CLI process
    assert a.get("live1")["status"] == "waiting_for_user"
    assert a.recover_interrupted() == 1 and a.get("live1")["status"] == "cancelled"


# ---- discovery ---------------------------------------------------------------------------
def test_hash_routes_are_screens_and_pagination_collapses():
    assert screen_key("http://h/app.html#/reports/2") == screen_key("http://h/app.html#/reports/3")
    assert screen_key("http://h/app.html#/reports") != screen_key("http://h/app.html")
    assert screen_key("http://h/page.html#section") == screen_key("http://h/page.html")


def test_authenticated_discovery_finds_states_safely(auth_screens):
    screens, warnings = auth_screens
    by_label = {s.trigger_label: s for s in screens if s.kind == "state"}
    assert {"Billing", "Notifications", "View membership card", "Order actions", "Size guide"} <= set(by_label)
    assert "Overview" not in by_label  # already-visible tab: no new state
    assert "Next tip" not in by_label  # text-only change: no new state
    card = by_label["View membership card"]
    assert [e.label for e in card.elements] == ["Card nickname", "Close"]  # modal elements only
    parent = next(s for s in screens if s.id == card.parent_id)
    trigger = next(e for e in parent.elements if e.id == card.entry[0])
    assert trigger.target_screen_id == card.id

    menu = by_label["Order actions"]
    assert any(e.label == "Cancel order" and e.destructive for e in menu.elements)
    assert not any(s.trigger_label in ("Sign out", "Cancel order", "Delete account", "Pay now") for s in screens)

    paths = [s.path for s in screens if s.kind == "page"]
    assert "/members.html" in paths and "/members/orders.html" in paths
    assert "/app.html#/reports" in paths and "/app.html#/help" in paths
    assert sum(p.startswith("/app.html#/reports") for p in paths) <= 2  # pagination does not loop
    assert len({s.fingerprint for s in screens if s.fingerprint}) == len([s for s in screens if s.fingerprint])
    assert not any("redirected to the login page" in w for w in warnings)


def test_missing_session_is_reported(demo_url, tmp_path):
    origin = _origin(demo_url)
    warnings: list[str] = []
    screens = explore(origin + "/index.html", origin, tmp_path, max_screens=25,
                      login_url=origin + "/login.html", warnings=warnings, interact=False)
    assert any("/members.html redirected to the login page" in w for w in warnings)
    assert "/members.html" not in [s.path for s in screens]


def test_state_screen_test_runs_with_session(auth_screens, demo_url, demo_state, tmp_path):
    screens, _ = auth_screens
    billing = next(s for s in screens if s.trigger_label == "Billing")
    email = next(e for e in billing.elements if e.label == "Invoice email")
    case = TestCase(id="TC-001", screen_id=billing.id, title="Invoice email rejects malformed address",
                    category="negative", priority="P", expected_result="invalid",
                    steps=[TestStep(action="goto", screen_id=billing.id),
                           TestStep(action="fill", element_id=email.id, value="nope"),
                           TestStep(action="expect_invalid", element_id=email.id)])
    suite = build_suite([case], screens, _origin(demo_url), tmp_path / "tests")
    vault = SessionVault(tmp_path / "s")
    vault.save("sess1", demo_state)
    with vault.temp_file("sess1", tmp_path / "tmp") as state_file:
        results, out = execute(suite, [case], extra_env={"AUTOTEST_STORAGE_STATE": str(state_file)})
    assert results[0].outcome == "passed", out[-2000:]
    # without the session the guarded page redirects to login and the test fails
    results, _ = execute(suite, [case])
    assert results[0].outcome == "failed"
