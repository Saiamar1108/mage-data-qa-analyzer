"""M25: test-environment mode - other ways of adding a record, and the record's own details page.

Fixture: the demo Projects form has optional Description and Contact e-mail fields, an optional Status dropdown
(Active, Paused, Archived) and a Billable checkbox; the list shows description, status and "Billable", and each
name links to the project's page. With DEMO_BROKEN_PROJECT_STATUS=1 the server ignores the chosen status.
"""

import copy
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app import codegen, executor, explorer, lifecycle
from app.models import Element, LocatorSpec, ReviewStatus, Screen, TestCaseDraft, TestStep
from app.steps import accept_drafts, validate_case

BACKEND = Path(__file__).resolve().parent.parent
SEEDS = {"1": "Website redesign", "2": "Mobile app"}


def _state(origin):
    return json.loads(urllib.request.urlopen(origin + "/admin/state.json").read())


# ---- units ------------------------------------------------------------------------------
def _el(id_, kind="input", label="", input_type="text", **kw):
    return Element(id=id_, kind=kind, label=label, input_type=input_type, form_action="/add", form_method="post",
                   locator=LocatorSpec(strategy="css", value=f"#{id_}"), **kw)


def test_variants_cover_optional_fields_each_option_and_each_checkbox_state():
    els = [_el("E1", label="Name", required=True), _el("E2", label="Website"), _el("E3", kind="textarea", label="Notes"),
           _el("E4", kind="select", label="Region", input_type=None, required=True, options=["EU", "US", "APAC"]),
           _el("E5", kind="select", label="Status", input_type=None, options=["A", "B", "C", "D", "E", "F"]),
           _el("E6", kind="checkbox", label="Billable", input_type="checkbox"),
           _el("E7", label="Secret token", sensitive=True)]
    screen = Screen(id="S1", url="http://x.test/a", path="/a", elements=els)
    cand = {"action": "/add", "fills": [{"element_id": "E1", "value": "{name}"}, {"element_id": "E4", "value": "EU"}]}
    variants = lifecycle._create_variants(cand, screen)
    optional = variants[0]
    assert optional["kind"] == "optional"
    assert optional["overrides"] == {"E2": "https://example.test", "E3": "Created by AutoTest"}  # no secrets
    options = [(v["field_id"], v["overrides"][v["field_id"]]) for v in variants if v["kind"] == "option"]
    assert ("E4", "EU") not in options and ("E4", "US") in options  # a required dropdown's first option is the create
    assert len([o for o in options if o[0] == "E5"]) == 4 or len(variants) == lifecycle.MAX_CREATIONS
    assert len(variants) <= lifecycle.MAX_CREATIONS
    assert [v["id"] for v in variants] == [f"c{i}" for i in range(1, len(variants) + 1)]


def test_only_contrasting_text_a_random_name_cannot_contain_is_checked():
    assert not lifecycle._usable_token("-") and not lifecycle._usable_token("ab12")
    assert not lifecycle._usable_token("autotest-0a1b2c3d") and lifecycle._usable_token("No")
    on = {"_name": "autotest-0a1b2c3d", "_row_text": "autotest-0a1b2c3d\t\tActive\tBillable\tEdit Delete"}
    off = {"_name": "autotest-9f8e7d6c", "_row_text": "autotest-9f8e7d6c\t\tActive\t-\tEdit Delete"}
    lifecycle._contrast(on, off, "row")
    lifecycle._contrast(off, on, "row")
    assert on["row_shows"] == ["Billable"] and on["row_hides"] == []  # "-" is in every name: never a check
    assert off["row_shows"] == [] and off["row_hides"] == ["Billable"]


# ---- end to end -----------------------------------------------------------------------------
def _start(env=None):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, str(BACKEND / "demo_server.py"), str(port)],
                            env={**os.environ, **(env or {})}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, f"http://127.0.0.1:{port}"


@pytest.fixture(scope="module")
def explored(tmp_path_factory):
    proc, origin = _start()
    try:
        warn = []
        screens = explorer.explore(origin + "/admin/projects.html", origin, tmp_path_factory.mktemp("m25") / "s",
                                   max_screens=3, warnings=warn, write_mode="test_env", interact=False)
        yield origin, screens, warn
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def broken_status():
    proc, origin = _start({"DEMO_BROKEN_PROJECT_STATUS": "1"})
    yield origin
    proc.terminate()
    proc.wait(timeout=5)


def _screen(screens):
    return next(s for s in screens if s.lifecycle)


def _new_cases(screens):
    drafts = [d for d in lifecycle.cases(screens)
              if any((s.value or "").startswith("create:") or s.value == "details" for s in d[1].steps)]
    cases, rejected = accept_drafts(drafts, screens)
    assert not rejected, rejected
    for c in cases:
        c.status = ReviewStatus.APPROVED
    return cases


def test_variants_and_the_details_page_are_observed_on_own_records_only(explored):
    origin, screens, warn = explored
    screen = _screen(screens)
    rec = screen.lifecycle
    assert rec["details"] == {"role": "link", "name": "{name}"}
    label = {e.id: e.label for e in screen.elements}
    by = {(c["kind"], c["overrides"].get(c.get("field_id"), "")): c for c in rec["creations"]}
    assert all(c["outcome"] == "listed" for c in rec["creations"])
    optional = by[("optional", "")]
    assert sorted(label[k] for k in optional["overrides"]) == ["Contact e-mail", "Description"]
    assert optional["row_shows"] == ["Created by AutoTest"]  # the list shows the description, not the e-mail
    assert "{name}@example.test" in optional["details_shows"]  # the page shows both
    assert by[("option", "Paused")]["row_shows"] == ["Paused"] and by[("option", "Archived")]["row_shows"]
    on, off = by[("checkbox", "check")], by[("checkbox", "uncheck")]
    assert on["row_shows"] == ["Billable"] and off["row_hides"] == ["Billable"]
    assert on["details_shows"] == ["Yes"] and off["details_shows"] == ["No"]
    assert not any("could not delete" in w or "did not list" in w for w in warn)
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}


def test_each_variant_with_an_observed_check_becomes_a_case(explored):
    _o, screens, _w = explored
    cases = _new_cases(screens)
    rec = _screen(screens).lifecycle
    assert len(cases) == len(lifecycle.creations(rec)) + 1  # + the details page case
    assert all(c.requires_writes and c.verification_level == "outcome" for c in cases)
    details = next(c for c in cases if "page, opened from its row" in c.title)
    assert [s.value for s in details.steps[1:]] == ["create", "edit", "details", "delete"]
    paused = next(c for c in cases if "Status 'Paused'" in c.title)
    assert "its row shows 'Paused'" in paused.expected_result and "its page shows 'Paused'" in paused.expected_result


def test_tampered_variant_cases_are_refused(explored):
    _o, screens, _w = explored
    screen = _screen(screens)
    go = TestStep(action="goto", screen_id=screen.id)
    stage = lambda v: TestStep(action="lifecycle", screen_id=screen.id, value=v)  # noqa: E731
    for steps in ([go, stage("create:c99"), stage("delete")],  # never observed
                  [go, stage("create:c1")],  # never deletes its record
                  [go, stage("create:c1"), stage("edit"), stage("delete")],  # renaming a variant was not observed
                  [go, stage("create"), stage("details"), stage("edit"), stage("delete")],
                  [go, stage("details"), stage("delete")]):
        draft = TestCaseDraft(title="Tampered create variant", category="positive", steps=steps,
                              expected_result="Something is shown on the page.")
        assert validate_case(draft, screens), steps
    # a variant whose row and page showed nothing to check would only repeat the create case
    bare = copy.deepcopy(screens)
    for c in _screen(bare).lifecycle["creations"]:
        c.update(row_shows=[], row_hides=[], details_shows=[], details_hides=[])
    assert not lifecycle.creations(_screen(bare).lifecycle)
    draft = TestCaseDraft(title="Variant without checks", category="positive",
                          steps=[go, stage("create:c2"), stage("delete")], expected_result="A record is added.")
    assert validate_case(draft, bare)
    no_details = copy.deepcopy(screens)
    _screen(no_details).lifecycle["details"] = None
    draft = TestCaseDraft(title="Details never observed", category="navigation",
                          steps=[go, stage("create"), stage("details"), stage("delete")],
                          expected_result="The page shows the name.")
    assert validate_case(draft, no_details)


def test_generated_variant_tests_pass_and_clean_up(explored, tmp_path):
    origin, screens, _w = explored
    cases = _new_cases(screens)
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    source = (suite / "test_generated.py").read_text()
    assert "expect_in_row(page, record[\"current\"], 'button', 'Delete', 'Paused')" in source
    assert ".uncheck()" in source and "expect_not_in_row(" in source
    results, output = executor.execute(suite, cases, timeout_s=300, write_mode="test_env", origin=origin,
                                       max_retries=0)
    assert [r.outcome for r in results] == ["passed"] * len(cases), output[-3000:]
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}


def test_a_status_the_server_ignores_fails_the_option_cases_and_leaves_nothing(explored, broken_status, tmp_path):
    """Regression: on a server that stores every project as Active, only the Active and unrelated cases pass."""
    _o, screens, _w = explored
    cases = [c for c in _new_cases(screens) if "Status '" in c.title]
    suite = codegen.build_suite(cases, screens, broken_status, tmp_path / "suite")
    results, output = executor.execute(suite, cases, timeout_s=200, write_mode="test_env", origin=broken_status,
                                       max_retries=0)
    outcome = {c.title.split("Status ")[1]: r.outcome for c, r in zip(cases, results)}
    assert outcome == {"'Active'": "passed", "'Paused'": "failed", "'Archived'": "failed"}, output[-3000:]
    assert not any("Left behind" in r.message for r in results)
    assert _state(broken_status) == {"projects": SEEDS, "jobs_run": 0}
