"""Offline tests for the dedicated coverage analysis page."""

from dataclasses import replace
from io import BytesIO

from streamlit.testing.v1 import AppTest

from src.qa_analyst.analysis.results import CoverageFinding, CoverageStatus
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.ui.analysis_controller import run_analysis_for_active_upload
from src.qa_analyst.ui.coverage_analysis_page import (
    coverage_breakdown,
    coverage_summary,
    filter_coverage_findings,
)
from src.qa_analyst.ui.session_state import (
    ANALYSIS_RESULT,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import validate_uploaded_file


CSV = (
    b"Test Case ID,Module,Screen Name,Test Scenario,Priority,Test Steps,Expected Result\n"
    b"DUP,Accounts,Login,Submit valid credentials,P1,Enter credentials,Dashboard appears\n"
    b"DUP,Accounts,Login,Reject invalid credentials,P2,Enter invalid credentials,Error appears\n"
    b"SEC-1,Security,Profile,View profile details,P1,Open profile,Profile details appear\n"
)


def _coverage_state() -> dict:
    outcome = validate_uploaded_file(BytesIO(CSV), "coverage.csv")
    assert outcome.is_readable
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename="coverage.csv", content=CSV, validation=outcome)
    analysis = run_analysis_for_active_upload(state)
    cases = outcome.validation.cases
    refs = [case_reference(case) for case in cases]
    report = (
        CoverageFinding("Login", "Accounts", "Positive scenarios", CoverageStatus.COVERED, (refs[0],), "A successful credential submission is described.", False),
        CoverageFinding("Profile", "Security", "Read operations", CoverageStatus.COVERED, (refs[2],), "A profile view is described.", False),
        CoverageFinding("Login", "Accounts", "Negative scenarios", CoverageStatus.POSSIBLY_COVERED, (refs[1],), "An error outcome is described but needs confirmation.", True),
        CoverageFinding("Profile", "Security", "Navigation", CoverageStatus.NOT_EVIDENT, (refs[2],), "No navigation scenario was identified in the imported cases.", True),
        CoverageFinding("Login", "Accounts", "Delete operations", CoverageStatus.NOT_APPLICABLE, (refs[0],), "The source context does not indicate this category applies.", False),
        CoverageFinding("Profile", "Security", "Authorisation", CoverageStatus.NEEDS_REVIEW, (refs[2],), "The available scenario text is insufficient to classify this category.", True),
    )
    state[ANALYSIS_RESULT] = replace(analysis, coverage_report=report)
    return state


def test_category_summary_counts_and_percentages_use_backend_findings():
    findings = _coverage_state()[ANALYSIS_RESULT].coverage_report
    summary = coverage_summary(findings)
    by_status = {row["Coverage status"]: row for row in summary}

    assert len(summary) == len(CoverageStatus)
    assert by_status["Covered"]["Finding count"] == 2
    assert by_status["Covered"]["Percent of displayed findings"] == 33.3
    for status in (
        CoverageStatus.POSSIBLY_COVERED,
        CoverageStatus.NOT_EVIDENT,
        CoverageStatus.NOT_APPLICABLE,
        CoverageStatus.NEEDS_REVIEW,
    ):
        assert by_status[status.value]["Finding count"] == 1
        assert by_status[status.value]["Percent of displayed findings"] == 16.7


def test_coverage_filters_and_module_screen_breakdown():
    findings = _coverage_state()[ANALYSIS_RESULT].coverage_report
    assert len(filter_coverage_findings(findings, category="Covered")) == 2
    security = filter_coverage_findings(findings, module="Security", screen="Profile")
    assert len(security) == 3
    assert {finding.status for finding in security} == {
        CoverageStatus.COVERED, CoverageStatus.NOT_EVIDENT, CoverageStatus.NEEDS_REVIEW,
    }
    breakdown = coverage_breakdown(findings)
    assert {(row["Module"], row["Screen"]) for row in breakdown} == {
        ("Accounts", "Login"), ("Security", "Profile"),
    }
    assert sum(row["Total findings"] for row in breakdown) == len(findings)


def test_coverage_page_shows_traceability_breakdown_and_filter_results():
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.coverage_analysis_page import render_coverage_analysis_page\n"
        "render_coverage_analysis_page()"
    )
    state = _coverage_state()
    for key, value in state.items():
        app.session_state[key] = value

    app.run()
    assert app.exception == []
    assert any(metric.label == "Displayed findings" and metric.value == "6" for metric in app.metric)
    frames = [frame.value for frame in app.dataframe]
    assert any("Coverage status" in frame.columns and "Percent of displayed findings" in frame.columns for frame in frames)
    assert any("Module" in frame.columns and "Screen" in frame.columns and "Total findings" in frame.columns for frame in frames)
    findings_frame = next(frame for frame in frames if "Source filename(s)" in frame.columns)
    assert "Original Excel row(s)" in findings_frame.columns
    assert "coverage.csv" in findings_frame["Source filename(s)"].values
    reference_frame = next(frame for frame in frames if "Source filename" in frame.columns)
    assert "Worksheet" in reference_frame.columns
    assert "Original Excel row" in reference_frame.columns
    assert "CSV" in reference_frame["Worksheet"].values
    assert 2 in reference_frame["Original Excel row"].values
    assert any(item.label == "Finding evidence and related source cases" for item in app.expander)

    app.selectbox[0].select("Security").run()
    assert app.exception == []
    assert any(metric.label == "Displayed findings" and metric.value == "3" for metric in app.metric)
    updated_frames = [frame.value for frame in app.dataframe]
    updated_findings = next(frame for frame in updated_frames if "Source filename(s)" in frame.columns)
    assert set(updated_findings["Module"]) == {"Security"}


def test_missing_analysis_and_upload_replacement_show_empty_state():
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.coverage_analysis_page import render_coverage_analysis_page\n"
        "render_coverage_analysis_page()"
    )
    state = _coverage_state()
    state[ANALYSIS_RESULT] = None
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert any("Run Analysis on the Dashboard first" in item.value for item in app.info)

    replacement = b"Test Scenario,Screen Name,Priority\nAnother scenario,Settings,P2\n"
    replacement_outcome = validate_uploaded_file(BytesIO(replacement), "replacement.csv")
    store_active_upload(
        state, filename="replacement.csv", content=replacement, validation=replacement_outcome,
    )
    assert state[ANALYSIS_RESULT] is None
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert any("Run Analysis on the Dashboard first" in item.value for item in app.info)
