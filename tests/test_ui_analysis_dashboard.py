"""Offline controller and Streamlit tests for the QA analysis dashboard."""

from io import BytesIO
from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.ui.analysis_controller import (
    AnalysisUIError,
    current_analysis_from_state,
    run_analysis_for_active_upload,
    validated_cases_from_state,
)
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    ANALYSIS_RESULT,
    ANALYSIS_SOURCE_FINGERPRINT,
    UPLOAD_VALIDATION,
    clear_upload_state,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import validate_uploaded_file


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CSV = (
    b"Test Case ID,Module,Screen Name,Test Scenario,Priority,Test Steps,Expected Result\n"
    b"DUP-1,Account,Login,Submit valid credentials,P1,Enter credentials and submit,Dashboard appears\n"
    b"DUP-2,Account,Login,Submit valid credentials,P1,Enter credentials and submit,Dashboard appears\n"
    b"INC-1,Account,Login,Do it,, ,\n"
)


def _validated_state(content: bytes = CSV, filename: str = "synthetic.csv") -> dict:
    outcome = validate_uploaded_file(BytesIO(content), filename)
    assert outcome.is_readable
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename=filename, content=content, validation=outcome)
    return state


def test_analysis_requires_successfully_validated_current_upload():
    state = _validated_state()
    assert len(validated_cases_from_state(state)) == 3
    assert isinstance(run_analysis_for_active_upload(state), AnalysisResult)
    assert current_analysis_from_state(state) is state[ANALYSIS_RESULT]

    state[UPLOAD_VALIDATION] = None
    assert current_analysis_from_state(state) is None
    try:
        run_analysis_for_active_upload(state)
    except AnalysisUIError as exc:
        assert "successfully validated" in str(exc)
    else:
        raise AssertionError("Unvalidated upload was analyzed")


def test_analysis_results_include_incomplete_duplicate_coverage_and_traceability():
    state = _validated_state()
    result = run_analysis_for_active_upload(state)

    assert result.total_test_cases == 3
    assert result.incomplete_case_report
    assert result.incomplete_case_report[0].test_case_reference.source_filename == "synthetic.csv"
    assert result.incomplete_case_report[0].test_case_reference.worksheet_name == "CSV"
    assert result.incomplete_case_report[0].test_case_reference.original_row_number == 4
    assert result.duplicate_report
    duplicate_refs = result.duplicate_report[0]
    assert duplicate_refs.first_test_case_reference.original_row_number == 2
    assert duplicate_refs.second_test_case_reference.original_row_number == 3
    assert result.coverage_report
    assert result.module_statistics[0].module_name == "Account"
    assert result.screen_analyses[0].screen_name == "Login"


def test_analysis_is_cached_across_reruns_and_replaced_or_cleared_with_upload():
    state = _validated_state()
    first = run_analysis_for_active_upload(state)
    fingerprint = state[ANALYSIS_SOURCE_FINGERPRINT]
    assert run_analysis_for_active_upload(state) is not first  # explicit rerun requests fresh analysis
    cached = state[ANALYSIS_RESULT]
    assert current_analysis_from_state(state) is cached

    replacement = b"Test Scenario,Screen Name,Priority\nDifferent scenario,Profile,P2\n"
    replacement_outcome = validate_uploaded_file(BytesIO(replacement), "replacement.csv")
    store_active_upload(state, filename="replacement.csv", content=replacement, validation=replacement_outcome)
    assert state[ANALYSIS_RESULT] is None
    assert state[ANALYSIS_SOURCE_FINGERPRINT] is None
    assert current_analysis_from_state(state) is None
    assert fingerprint != state.get(ANALYSIS_SOURCE_FINGERPRINT)

    run_analysis_for_active_upload(state)
    clear_upload_state(state)
    assert state[ACTIVE_UPLOAD] is None
    assert state[ANALYSIS_RESULT] is None
    assert current_analysis_from_state(state) is None


def test_dashboard_does_not_analyze_on_normal_rerun_and_presents_backend_findings():
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.analysis_dashboard_page import render_analysis_dashboard\n"
        "render_analysis_dashboard()"
    )
    state = _validated_state()
    for key, value in state.items():
        app.session_state[key] = value

    app.run()
    assert app.exception == []
    assert app.session_state[ANALYSIS_RESULT] is None
    assert any(button.label == "Run Analysis" for button in app.button)
    assert any("has not been run" in (item.value or "") for item in app.info)

    app.button[0].click().run()
    assert app.exception == []
    result = app.session_state[ANALYSIS_RESULT]
    assert isinstance(result, AnalysisResult)
    assert result.incomplete_case_report and result.duplicate_report and result.coverage_report
    assert any(metric.label == "Total test cases" and metric.value == "3" for metric in app.metric)
    assert any(tab.label == "Incomplete Test Cases" for tab in app.tabs)
    assert app.dataframe
    displayed_frames = [frame.value for frame in app.dataframe]
    assert any("Missing / affected field" in frame.columns for frame in displayed_frames)
    assert any("Matching source rows" in frame.columns for frame in displayed_frames)
    assert any("Potential duplicates" in frame.columns for frame in displayed_frames)

    app.run()
    assert app.exception == []
    assert app.session_state[ANALYSIS_RESULT] is result


def test_upload_session_helper_clears_previous_analysis_on_new_upload():
    state = _validated_state()
    run_analysis_for_active_upload(state)
    assert state[ANALYSIS_RESULT] is not None
    store_active_upload(state, filename="bad.xlsx", content=b"bad", validation=None)
    assert state[ANALYSIS_RESULT] is None
    assert state[ANALYSIS_SOURCE_FINGERPRINT] is None
