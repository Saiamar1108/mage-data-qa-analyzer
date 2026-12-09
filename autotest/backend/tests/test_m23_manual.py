"""Manual cases: controls exploration saw but AutoTest will not use are listed for a tester, clearly marked,
never executed and never counted as passed or failed."""

import io
import json
import urllib.request
import zipfile

import pytest

from app import codegen, manual, sheets
from app.models import Element, LocatorSpec, ReviewStatus, Screen, TestCase, TestStep

LOC = LocatorSpec(strategy="css", value="#x")


def _el(i, label, kind="button", **kw):
    return Element(id=f"S01-E{i:02d}", kind=kind, label=label, locator=LOC, **kw)


@pytest.mark.parametrize("el, expected", [
    (_el(1, "Run nightly cleanup", writes=True, form_action="/admin/jobs/nightly/run"), "job"),
    (_el(1, "Start masking", writes=True, form_action="/jobs"), "job"),
    (_el(1, "Go", writes=True, form_action="/datasets/7/sync"), "job"),
    (_el(1, "Delete", destructive=True, writes=True, form_action="/admin/projects/1/delete"), "delete"),
    (_el(1, "Save changes", writes=True, form_action="/admin/projects/1/update"), "edit"),
    (_el(1, "Add project", writes=True, form_action="/admin/projects"), "save"),
    (_el(1, "Log out", kind="link", href="http://x/logout.html", destructive=True), "logout"),
    (_el(1, "Place order", destructive=True), "payment"),
    (_el(1, "Close account", destructive=True), "account"),
    (_el(1, "Next"), None),
    (_el(1, "Products", kind="link", href="http://x/products.html"), None),
    (_el(1, "Email", kind="input"), None),
    (_el(1, "Run report", writes=True, disabled=True), None),  # disabled: nothing a tester can do either
])
def test_controls_are_classified_by_why_autotest_will_not_use_them(el, expected):
    assert manual.kind_of(el) == expected


def _screens():
    nav = _el(1, "Log out", kind="link", href="http://x/logout.html", destructive=True, global_nav=True)
    s1 = Screen(id="S01", url="http://x/a", path="/a", name="Projects", elements=[
        nav, _el(2, "Project name", kind="input", form_action="/admin/projects"),
        _el(3, "Add project", writes=True, form_action="/admin/projects"),
        _el(4, "Run nightly cleanup", writes=True, form_action="/admin/jobs/nightly/run"),
        _el(5, "Next", kind="link", href="http://x/b")],
        unlocated=[{"id": "S01-R01", "kind": "button", "label": "Delete", "form_action": "/admin/projects/1/delete",
                    "writes": True, "destructive": True, "count": 2}])
    s2 = Screen(id="S02", url="http://x/b", path="/b", name="Other", elements=[
        nav.model_copy(update={"id": "S02-E01"})])
    return [s1, s2]


def test_each_unsafe_control_is_listed_once_with_its_reason():
    cases = manual.cases(_screens(), [], "read_only", start_index=10)
    titles = {c.title: c for c in cases}
    assert [c.id for c in cases] == ["TC-010", "TC-011", "TC-012", "TC-013"]
    assert set(titles) == {"Log out with 'Log out'", "Projects: save the form with 'Add project'",
                           "Projects: start the job 'Run nightly cleanup'",
                           "Projects: delete an existing record with 'Delete'"}  # logout once, not per page
    save = titles["Projects: save the form with 'Add project'"]
    assert save.manual_reason == manual.REASONS["save_read_only"]
    assert [s.action for s in save.steps] == ["goto", "fill", "click"] and save.steps[1].value is None
    assert "2 times (one per row" in titles["Projects: delete an existing record with 'Delete'"].evidence
    for c in cases:
        assert c.automation == "manual" and c.verification_level == "manual" and not c.verifies
        assert c.expected_result.startswith("Not observed by AutoTest")
        assert manual.validate(c, {s.id: s for s in _screens()}) == []


def test_controls_an_automated_case_already_covers_are_not_listed_again():
    screens = _screens()
    covered = TestCase(id="TC-001", screen_id="S01", title="Add a project", category="functional",
                       expected_result="The project is listed", steps=[
                           TestStep(action="goto", screen_id="S01"), TestStep(action="click", element_id="S01-E03")])
    titles = [c.title for c in manual.cases(screens, [covered], "scope")]
    assert "Projects: save the form with 'Add project'" not in titles and len(titles) == 3
    # a test-environment case that adds, edits and deletes its own record covers those controls on its screen
    screens[0].lifecycle = {"submit_id": "S01-E03", "delete": {"name": "Delete"}, "edit": None}
    own = covered.model_copy(update={"steps": [TestStep(action="goto", screen_id="S01"),
                                               TestStep(action="lifecycle", screen_id="S01", value="create")]})
    titles = [c.title for c in manual.cases(screens, [own], "test_env")]
    assert titles == ["Log out with 'Log out'", "Projects: start the job 'Run nightly cleanup'"]


def test_an_automated_case_cannot_be_disguised_as_manual():
    screens = {s.id: s for s in _screens()}
    case = manual.cases(_screens(), [], "read_only")[0]
    safe = case.model_copy(update={"steps": [TestStep(action="goto", screen_id="S01"),
                                             TestStep(action="click", element_id="S01-E05")]})
    assert "can test by itself" in manual.validate(safe, screens)[0]
    typed = case.model_copy(update={"steps": [TestStep(action="goto", screen_id="S01"),
                                              TestStep(action="fill", element_id="S01-E02", value="x"),
                                              TestStep(action="click", element_id="S01-E04")]})
    assert manual.validate(typed, screens)
    with pytest.raises(codegen.ScriptValidationError):
        codegen.build_suite([case], _screens(), "http://x", __import__("pathlib").Path("/nonexistent/never"))


def test_sheet_score_separates_manual_matches():
    screens = _screens()
    auto = TestCase(id="TC-001", screen_id="S01", title="Projects: add project shows the project in the list",
                    category="functional", expected_result="The project is listed", steps=[
                        TestStep(action="goto", screen_id="S01")])
    job = next(c for c in manual.cases(screens, [], "read_only") if "job" in c.title)
    sheet = [sheets.Scenario(row=2, text="Verify add project adds the project to the projects list", screen="Projects",
                             priority="P"),
             sheets.Scenario(row=3, text="Verify nightly cleanup job can be run from projects", screen="Projects",
                             priority="")]
    s = sheets.score([auto, job], sheet).summary()
    assert s["likely_matched"] == 2 and s["likely_matched_automated"] == 1 and s["likely_matched_manual"] == 1


def _state(base):
    return json.load(urllib.request.urlopen(base + "/admin/state.json"))


def test_manual_cases_are_listed_exported_and_never_run(api, demo_url):
    client, main = api
    base = demo_url.rsplit("/", 1)[0]
    before = _state(base)
    run_id = main.pipeline.start(base + "/admin/projects.html", True, "heuristic", 4, background=False)
    cases = main.store.get_test_cases(run_id)
    manual_cases = [c for c in cases if c.automation == "manual"]
    titles = {c.title for c in manual_cases}
    assert {"Projects: start the job 'Run nightly cleanup'", "Projects: delete an existing record with 'Delete'",
            "Log out with 'Log out'", "Projects: save the form with 'Add project'"} <= titles

    # automation cannot be switched off by an edit; a manual case's steps must still end on an unsafe control
    job = next(c for c in manual_cases if "job" in c.title)
    r = client.patch(f"/api/runs/{run_id}/test-cases/{job.id}", json={"automation": "automated", "priority": "P"})
    assert r.status_code == 200 and r.json()["automation"] == "manual"
    link = next(e for s in main.store.get_screens(run_id) if s.id == job.screen_id for e in s.elements
                if e.kind == "link" and not e.destructive)
    r = client.patch(f"/api/runs/{run_id}/test-cases/{job.id}", json={"steps": [
        {"action": "goto", "screen_id": job.screen_id}, {"action": "click", "element_id": link.id}]})
    assert r.status_code == 422

    # only manual cases approved: nothing to run
    client.post(f"/api/runs/{run_id}/test-cases/status", json={"status": "approved", "ids": [c.id for c in manual_cases]})
    r = client.post(f"/api/runs/{run_id}/execute")
    assert r.status_code == 409 and "manual" in r.json()["error"]["message"].lower()

    client.post(f"/api/runs/{run_id}/test-cases/status", json={"status": "approved"})
    main.pipeline.execute(run_id, background=False)
    results = {r.test_case_id for r in main.store.get_results(run_id)}
    assert results and not results & {c.id for c in manual_cases}
    summary = main.store.get_run(run_id)["summary"]
    assert summary["total"] == len(cases) - len(manual_cases) == len(results)
    assert summary["manual"]["approved"] == len(manual_cases) and summary["generated_manual"] == len(manual_cases)
    report = (main.pipeline.run_dir(run_id) / "report.html").read_text()
    assert "Manual (not automated)" in report and "Run nightly cleanup" in report
    assert _state(base) == before  # no job started, no existing project touched

    rows = sheets.read_sheet(client.get(f"/api/runs/{run_id}/export.xlsx").content)
    header = rows[0]
    col = header.index("Automation")
    marked = {r[header.index("AutoTest ID")]: r[col] for r in rows[1:]}
    assert all(marked[c.id].startswith("Manual: ") for c in manual_cases)
    assert sum(v == "Automated" for v in marked.values()) == len(cases) - len(manual_cases)
    assert zipfile.ZipFile(io.BytesIO(client.get(f"/api/runs/{run_id}/export.xlsx").content)).testzip() is None
    assert all(c.status == ReviewStatus.APPROVED for c in main.store.get_test_cases(run_id))
