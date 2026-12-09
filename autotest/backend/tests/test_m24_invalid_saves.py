"""M24: test-environment mode - invalid saves (duplicate name, too long, wrong format, special characters, empty).

Fixture: the demo server's /admin/projects.html validates on the server (duplicate names, a description over 500
characters, a contact e-mail that is not an address). With DEMO_LAX_VALIDATION=1 it accepts duplicate names, as a
buggy application would: that must become a manual "possible defect" case, never a pass.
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

from app import codegen, executor, explorer, lifecycle, manual
from app.codegen import ScriptValidationError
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


def test_variants_skip_what_the_browser_checks_and_never_blank_the_name():
    els = [_el("E1", label="Name", required=True, max_length=80), _el("E2", kind="textarea", label="Notes"),
           _el("E3", label="Website"), _el("E4", label="Owner e-mail", input_type="email"),
           _el("E5", label="Code", required=True, max_length=10)]
    screen = Screen(id="S1", url="http://x.test/a", path="/a", elements=els)
    variants = lifecycle._variants({"fills": [{"element_id": "E1", "value": "{name}"}], "action": "/add"}, screen)
    kinds = [(v["kind"], v["field_id"]) for v in variants]
    assert kinds[0] == ("duplicate", "E1")
    assert ("empty", "E1") not in kinds and ("special", "E1") not in kinds  # a record AutoTest could not find
    assert ("too_long", "E1") not in kinds and ("too_long", "E5") not in kinds  # maxlength: the browser's check
    assert ("empty", "E5") not in kinds  # required: the browser's check
    assert ("bad_format", "E3") in kinds and ("bad_format", "E4") not in kinds  # type=email is checked by the browser
    assert len(variants) <= lifecycle.MAX_VARIANTS and [v["id"] for v in variants] == \
        [f"v{i}" for i in range(1, len(variants) + 1)]


def test_messages_template_the_record_name_and_skip_echoed_data():
    name = "autotest-0a1b2c3d"
    before = ["Projects", "New project"]
    assert lifecycle._message(before, before + [f"{name} already exists."], name, []) == "{name} already exists."
    assert lifecycle._message(before, before + ["Saved note: not-an-email is invalid"], name,
                              ["not-an-email"]) is None
    assert lifecycle._message(before, before + ["Contact e-mail is not a valid e-mail address."], name, []) == \
        "Contact e-mail is not a valid e-mail address."
    assert lifecycle._message(before, before + ["Welcome back"], name, []) is None  # not worded like validation
    assert lifecycle._message(before, before, name, []) is None  # nothing new


def test_message_with_name_is_rendered_from_the_record():
    assert lifecycle._name_expr("{name} already exists.") == "record[\"name\"] + ' already exists.'"
    assert lifecycle._name_expr("plain") == "'plain'"
    assert lifecycle._name_expr("x" * 5001) == "'x' * 5001"
    assert lifecycle._name_expr("{name}-" + "x" * 300) == "record[\"name\"] + '-' + 'x' * 300"
    assert eval(lifecycle._name_expr("{name}-" + "x" * 300), {"record": {"name": "n"}}) == "n-" + "x" * 300


# ---- end to end: strict server ------------------------------------------------------------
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


def _explore(origin, tmp):
    warn = []
    screens = explorer.explore(origin + "/admin/projects.html", origin, tmp / "screens", max_screens=3,
                               warnings=warn, write_mode="test_env", interact=False)
    return screens, warn


@pytest.fixture(scope="module")
def strict(tmp_path_factory):
    proc, origin = _start()
    try:
        screens, warn = _explore(origin, tmp_path_factory.mktemp("m24s"))
        yield origin, screens, warn
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def lax(tmp_path_factory):
    proc, origin = _start({"DEMO_LAX_VALIDATION": "1"})
    try:
        screens, warn = _explore(origin, tmp_path_factory.mktemp("m24l"))
        yield origin, screens, warn
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def _record(screens):
    return next(s for s in screens if s.lifecycle)


def _reject_cases(screens):
    drafts = [d for d in lifecycle.cases(screens) if any((s.value or "").startswith("reject:") for s in d[1].steps)]
    cases, rejected = accept_drafts(drafts, screens)
    assert not rejected, rejected
    for c in cases:
        c.status = ReviewStatus.APPROVED
    return cases


def test_invalid_saves_are_observed_and_existing_data_stays(strict):
    origin, screens, warn = strict
    outcome = {(v["kind"], v["field_id"]): v for v in _record(screens).lifecycle["validation"]}
    by_label = {e.label: e.id for e in _record(screens).elements}
    dup = outcome[("duplicate", by_label["Project name"])]
    assert dup["outcome"] == "rejected" and dup["message"] == "A project with this name already exists."
    assert outcome[("too_long", by_label["Description"])]["message"] == "Description must be at most 500 characters."
    fmt = outcome[("bad_format", by_label["Contact e-mail"])]
    assert fmt["outcome"] == "rejected" and fmt["format"] == "e-mail address"
    assert outcome[("empty", by_label["Description"])]["outcome"] == "accepted"  # optional: fine, and removed
    assert not any("could not delete" in w for w in warn)
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}


def test_only_refusals_with_a_message_become_cases(strict):
    _o, screens, _w = strict
    cases = _reject_cases(screens)
    rec = _record(screens).lifecycle
    assert len(cases) == len(lifecycle.rejected(rec)) >= 3
    assert all(c.requires_writes and c.verification_level == "outcome" for c in cases)
    dup = next(c for c in cases if "same Project name" in c.title)
    assert dup.category == "validation" and "A project with this name already exists." in dup.expected_result
    assert not manual.defects(screens)  # nothing was wrongly accepted on the strict server


def test_tampered_invalid_save_cases_are_refused(strict):
    _o, screens, _w = strict
    screen = _record(screens)
    rec = screen.lifecycle
    accepted = next(v for v in rec["validation"] if v["outcome"] == "accepted")
    go = TestStep(action="goto", screen_id=screen.id)
    stage = lambda v: TestStep(action="lifecycle", screen_id=screen.id, value=v)  # noqa: E731
    for steps in ([go, stage(f"reject:{accepted['id']}")],  # was accepted, not refused: nothing to check
                  [go, stage("reject:v99")],
                  [go, stage("create"), stage("reject:v1")],
                  [go, stage("reject:v1"), stage("delete")]):
        draft = TestCaseDraft(title="Tampered invalid save", category="validation", steps=steps,
                              expected_result="Something is shown on the page.")
        assert validate_case(draft, screens), steps


def test_generated_invalid_save_tests_pass_and_clean_up(strict, tmp_path):
    origin, screens, _w = strict
    cases = _reject_cases(screens)
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    source = (suite / "test_generated.py").read_text()
    assert "to_have_count(shown)" in source and "clean_up(page, record" in source
    results, output = executor.execute(suite, cases, timeout_s=240, write_mode="test_env", origin=origin,
                                       max_retries=0)
    assert [r.outcome for r in results] == ["passed"] * len(cases), output[-3000:]
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}


def test_invalid_save_tests_are_not_run_outside_test_environment_mode(strict, tmp_path):
    origin, screens, _w = strict
    cases = _reject_cases(screens)
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    results, _ = executor.execute(suite, cases, timeout_s=60, write_scope=["/admin/*"], origin=origin,
                                  max_retries=0)
    assert all(r.outcome == "blocked" for r in results)
    assert _state(origin)["projects"] == SEEDS


# ---- end to end: a server that wrongly accepts duplicates -----------------------------------------
def test_an_accepted_duplicate_is_a_possible_defect_not_a_pass(lax):
    origin, screens, warn = lax
    rec = _record(screens).lifecycle
    dup = next(v for v in rec["validation"] if v["kind"] == "duplicate")
    assert dup["outcome"] == "accepted"
    assert not any("could not delete" in w for w in warn)  # both records of the duplicate were removed
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}

    drafts = lifecycle.cases(screens)
    assert not any(s.value == f"reject:{dup['id']}" for _sid, d, _src in drafts for s in d.steps)
    defects = manual.defects(screens, start_index=50)
    assert len(defects) == 1
    case = defects[0]
    assert case.automation == "manual" and case.verification_level == "manual" and not case.verifies
    assert "possible defect" in case.title and case.manual_reason == manual.REASONS["possible_defect"]
    assert "Not decided by AutoTest" in case.expected_result
    assert not validate_case(case, screens)
    case.status = ReviewStatus.APPROVED
    with pytest.raises(ScriptValidationError):  # a manual case is never turned into an executable test
        codegen.build_suite([case], screens, origin, Path("/nonexistent/never-written"))


def test_the_duplicate_case_fails_and_cleans_up_where_duplicates_are_accepted(strict, lax, tmp_path):
    """A regression: the strict server's duplicate case, run against the lax server, fails and leaves nothing."""
    _o, screens, _w = strict
    origin = lax[0]
    cases = [c for c in _reject_cases(screens) if "same Project name" in c.title]
    suite = codegen.build_suite(cases, screens, origin, tmp_path / "suite")
    results, output = executor.execute(suite, cases, timeout_s=120, write_mode="test_env", origin=origin,
                                       max_retries=0)
    assert results[0].outcome == "failed", output[-3000:]
    assert "Left behind" not in results[0].message
    assert _state(origin) == {"projects": SEEDS, "jobs_run": 0}
