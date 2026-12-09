"""M21: test-environment write mode - create, edit and delete AutoTest's own records, nothing else.

The fixture is the demo server's /admin/projects.html: two seeded projects stand for existing company data,
"Run nightly cleanup" stands for a job that changes data in bulk. /admin/state.json shows what the server holds.
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from app import codegen, executor, explorer, lifecycle, writeguard
from app.models import ReviewStatus, TestCaseDraft, TestStep
from app.steps import accept_drafts, validate_case

BACKEND = Path(__file__).resolve().parent.parent
O = "http://site.test"
SEEDS = {"1": "Website redesign", "2": "Mobile app"}


def decide(method, path, body=None, ledger=None, resource_type="fetch"):
    return writeguard.decide(method, O + path, resource_type, body, O, ledger or writeguard.Ledger())


# ---- the request guard -------------------------------------------------------------------
def test_creating_a_record_is_allowed():
    assert decide("POST", "/admin/projects", "name=autotest-0a1b2c3d&description=x") is None
    assert decide("POST", "/api/projects", json.dumps({"name": "autotest-0a1b2c3d"})) is None
    assert decide("POST", "/projects/7/tasks", "title=autotest-0a1b2c3d") is None  # 7 is a parent, not changed


@pytest.mark.parametrize("method,path,body", [
    ("DELETE", "/api/projects/1", None),
    ("POST", "/admin/projects/1/delete", ""),
    ("POST", "/admin/projects/1/update", "name=autotest-0a1b2c3d"),  # typing the marker into existing data
    ("PUT", "/api/projects/1", json.dumps({"name": "x"})),
    ("PATCH", "/api/projects", json.dumps({"id": 1, "name": "x"})),
    ("POST", "/admin/projects/1", "_method=DELETE"),
    ("POST", "/graphql", json.dumps({"query": "mutation { deleteUser(id: 5) { ok } }"})),
    ("POST", "/api/users/remove", json.dumps({"ids": [3, 4]})),
])
def test_changing_or_deleting_existing_data_is_blocked(method, path, body):
    reason = decide(method, path, body)
    assert reason and ("did not create" in reason or "cannot identify" in reason)


def test_a_change_without_a_record_id_is_blocked_not_guessed():
    assert "cannot identify" in decide("POST", "/api/items/delete", "")
    assert "cannot identify" in decide("PUT", "/projects/7/tasks", "title=x")


def test_records_autotest_created_can_be_changed_and_deleted():
    ledger = writeguard.Ledger()
    ledger.harvest(["/admin/projects/7/edit", "/admin/projects/7/delete", "7"])
    assert decide("POST", "/admin/projects/7/update", "name=autotest-edited-0a1b2c3d", ledger) is None
    assert decide("POST", "/admin/projects/7/delete", "", ledger) is None
    assert decide("POST", "/admin/projects/1/delete", "", ledger)  # the seeded project stays protected
    assert decide("DELETE", "/items/autotest-0a1b2c3d", None) is None  # the URL names the record by its marker


def test_ids_are_scoped_to_their_collection():
    ledger = writeguard.Ledger()
    ledger.harvest(["/admin/projects/7/delete"])
    assert "did not create" in decide("DELETE", "/admin/users/7", None, ledger)


def test_ids_returned_for_autotest_creates_are_owned():
    ledger = writeguard.Ledger()
    ledger.learn_response(O + "/api/projects", None, json.dumps({"data": {"id": 41, "name": "autotest-0a1b2c3d"}}))
    assert decide("DELETE", "/api/projects/41", None, ledger) is None
    assert decide("PATCH", "/api/projects", json.dumps({"id": 41, "name": "y"}), ledger) is None
    assert decide("DELETE", "/api/projects/40", None, ledger)
    ledger.learn_response(O + "/admin/projects", "/admin/projects/9", None)  # redirect after create
    assert decide("POST", "/admin/projects/9/delete", "", ledger) is None


@pytest.mark.parametrize("method,path", [
    ("POST", "/admin/jobs/nightly/run"), ("POST", "/api/masking/jobs/3/start"), ("POST", "/api/db/restore"),
    ("POST", "/api/import"),
])
def test_jobs_and_bulk_actions_are_never_started(method, path):
    assert "job" in decide(method, path, "")


def test_payment_checkout_logout_and_other_sites_stay_blocked():
    assert "checkout" in decide("POST", "/checkout", "")
    assert "logout" in decide("GET", "/logout", None, resource_type="document")
    assert "account" in decide("POST", "/account/delete", "")
    assert decide("POST", "https://api.stripe.com/v1/charges", "")
    assert "payment" in writeguard.decide("POST", "https://api.stripe.com/v1/charges", "fetch", "", O,
                                          writeguard.Ledger())
    assert "another site" in writeguard.decide("POST", "https://other.example/api", "fetch", "", O, writeguard.Ledger())


def test_delete_links_are_not_opened_but_edit_pages_are():
    assert "did not create" in decide("GET", "/admin/projects/1/delete", None, resource_type="document")
    assert decide("GET", "/admin/projects/1/edit", None, resource_type="document") is None


def test_only_marker_names_count_as_own_rows():
    with pytest.raises(ValueError):
        lifecycle.own_row(None, "Website redesign", "button", "Delete")
    with pytest.raises(ValueError):
        lifecycle.own_row(None, "autotest-0a1b2c3d and more", "button", "Delete")


# ---- end to end on the demo server ----------------------------------------------------------
def _state(base):
    return json.loads(urllib.request.urlopen(base + "/admin/state.json").read())


def _origin(demo_url):
    return demo_url.rsplit("/", 1)[0]


@pytest.fixture(scope="module")
def explored(demo_url, tmp_path_factory):
    origin = _origin(demo_url)
    warn = []
    screens = explorer.explore(origin + "/admin/projects.html", origin, tmp_path_factory.mktemp("m21") / "screens",
                               max_screens=3, warnings=warn, write_mode="test_env", interact=False)
    return origin, screens, warn


def test_exploration_observes_the_lifecycle_and_leaves_existing_data(explored):
    origin, screens, warn = explored
    rec = next(s.lifecycle for s in screens if s.lifecycle)
    assert rec["created"] and rec["edit"]["name"] == "Edit" and rec["delete"]["name"] == "Delete"
    assert rec["delete"]["native_dialog"] and not rec["left_behind"] and not rec["blocked"]
    state = _state(origin)
    assert state["projects"] == SEEDS  # created, renamed and deleted its own record; the seeds untouched
    assert state["jobs_run"] == 0


def _core(drafts):
    """The create/edit/delete cases (invalid saves: test_m24; create variants and details pages: test_m25)."""
    return [d for d in drafts if all(s.value in (None, "create", "edit", "delete") for s in d[1].steps)]


def test_cases_come_only_from_observed_stages(explored):
    _origin_, screens, _ = explored
    cases, rejected = accept_drafts(_core(lifecycle.cases(screens)), screens)
    assert not rejected and len(cases) == 2
    assert all(c.requires_writes and c.verification_level == "outcome" for c in cases)
    sid = cases[0].screen_id
    go = TestStep(action="goto", screen_id=sid)
    stage = lambda v: TestStep(action="lifecycle", screen_id=sid, value=v)  # noqa: E731
    bad = [
        [go, stage("create")],  # never deletes what it creates
        [go, stage("create"), stage("edit")],
        [go, stage("delete")],
        [go, stage("create"), TestStep(action="reload"), stage("delete")],
    ]
    for steps in bad:
        draft = TestCaseDraft(title="Tampered lifecycle case", category="functional", steps=steps,
                              expected_result="Something is shown on the page.")
        assert validate_case(draft, screens), steps
    other = next(s for s in screens if not s.lifecycle)
    draft = TestCaseDraft(title="Lifecycle on a page without one", category="functional",
                          steps=[TestStep(action="goto", screen_id=other.id),
                                 TestStep(action="lifecycle", screen_id=other.id, value="create"),
                                 TestStep(action="lifecycle", screen_id=other.id, value="delete")],
                          expected_result="Something is shown on the page.")
    assert validate_case(draft, screens)


def _approved(screens):
    cases, _ = accept_drafts(_core(lifecycle.cases(screens)), screens)
    for c in cases:
        c.status = ReviewStatus.APPROVED
    return cases


def test_generated_lifecycle_tests_pass_and_clean_up(explored, tmp_path):
    origin, screens, _ = explored
    cases = _approved(screens)
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    results, output = executor.execute(suite, cases, timeout_s=180, write_mode="test_env", origin=origin,
                                       max_retries=0)
    assert [r.outcome for r in results] == ["passed", "passed"], output[-3000:]
    assert _state(origin)["projects"] == SEEDS and _state(origin)["jobs_run"] == 0


def test_lifecycle_cases_are_not_run_outside_test_environment_mode(explored, tmp_path):
    origin, screens, _ = explored
    cases = _approved(screens)
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    for scope in ([], ["/admin/*"]):
        results, _ = executor.execute(suite, cases, timeout_s=60, write_scope=scope, origin=origin, max_retries=0)
        assert all(r.outcome == "blocked" and "test-environment mode" in r.message for r in results)
    assert _state(origin)["projects"] == SEEDS


@pytest.fixture()
def broken_server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, str(BACKEND / "demo_server.py"), str(port)],
                            env={**os.environ, "DEMO_BROKEN_PROJECT_UPDATE": "1"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(timeout=5)


def test_a_failing_lifecycle_test_still_removes_its_record(explored, broken_server, tmp_path):
    """Renaming is broken on this server: the edit case fails, and its finally block deletes the record."""
    _o, screens, _ = explored
    cases = [c for c in _approved(screens) if any(s.value == "edit" for s in c.steps)]
    suite = codegen.build_suite(cases, screens, broken_server, tmp_path / "suite")
    results, output = executor.execute(suite, cases, timeout_s=120, write_mode="test_env", origin=broken_server,
                                       max_retries=0)
    assert results[0].outcome == "failed", output[-3000:]
    assert "Cleanup removed the test record(s) autotest-" in results[0].message
    assert _state(broken_server)["projects"] == SEEDS


def test_the_guard_stops_a_delete_of_existing_data_in_the_browser(demo_url):
    """Even if something clicked Delete on a seeded project, the request is aborted and the record stays."""
    origin = _origin(demo_url)
    ledger, blocked, dialog = writeguard.Ledger(), [], {"accept": True, "seen": False}
    route, learn, on_dialog = lifecycle._handlers(origin, ledger, blocked, dialog, None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        context.route("**/*", route)
        page = context.new_page()
        page.on("dialog", on_dialog)
        page.goto(origin + "/admin/projects.html")
        page.locator("tr", has_text="Website redesign").get_by_role("button", name="Delete").click()
        page.wait_for_timeout(500)
        page.goto(origin + "/admin/projects.html")  # the aborted submit left an error page
        page.get_by_role("button", name="Run nightly cleanup").click()
        page.wait_for_timeout(500)
        browser.close()
    assert any("did not create (record 1)" in b for b in blocked), blocked
    assert any("job" in b for b in blocked), blocked
    state = _state(origin)
    assert state["projects"] == SEEDS and state["jobs_run"] == 0


# ---- API -----------------------------------------------------------------------------------
def test_api_requires_the_test_environment_confirmation(api):
    client, _main = api
    body = {"url": "http://127.0.0.1:9/index.html", "write_mode": "test_env"}
    r = client.post("/api/runs", json=body)
    assert r.status_code == 400 and "test environment" in r.json()["error"]["message"]
    r = client.post("/api/runs", json={**body, "write_mode": "scope"})
    assert r.status_code == 400 and "path pattern" in r.json()["error"]["message"]
