"""Offline tests for the standardisation and AI suggestions page."""

from io import BytesIO

from streamlit.testing.v1 import AppTest

from config.settings import Settings
from src.qa_analyst.models.improvement import ImprovementResult, ProviderState
from src.qa_analyst.models.rewrite import RewriteResult
from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult
from src.qa_analyst.ui.analysis_controller import run_analysis_for_active_upload
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    IMPROVEMENT_RESULT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    STANDARDIZED_CASES,
    SUGGESTION_SOURCE_FINGERPRINT,
    clear_upload_state,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import validate_uploaded_file
from src.qa_analyst.ui.suggestions_controller import (
    SuggestionUIError,
    improve_for_active_upload,
    rewrite_for_active_upload,
    scenarios_for_active_upload,
    standardize_for_active_upload,
)


CSV = (
    b"Test Case ID,Module,Screen Name,Test Scenario,Priority,Preconditions,Test Steps,Expected Result,Extra\n"
    b"TC-1,Account,Login,  Submit   valid credentials  ,P1,,Enter credentials,Dashboard appears,keep me\n"
    b"TC-2,Account,Login,Do it,, ,,,unknown cell\n"
)


def _state(content: bytes = CSV, filename: str = "suggestions.csv") -> dict:
    outcome = validate_uploaded_file(BytesIO(content), filename)
    assert outcome.is_readable
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename=filename, content=content, validation=outcome)
    run_analysis_for_active_upload(state)
    return state


def _page_app(state: dict, monkeypatch, *, ai_available: bool = False):
    monkeypatch.setattr(
        "src.qa_analyst.ui.standardisation_page.get_settings",
        lambda: Settings("test-key" if ai_available else None, "synthetic-model", ai_available),
    )
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.standardisation_page import render_standardisation_page\n"
        "render_standardisation_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    return app


def test_standardization_is_explicit_side_by_side_and_does_not_mutate_source(monkeypatch):
    state = _state()
    source_cases = state["qa_upload_validation"].validation.cases
    original_snapshot = tuple((case.original_data.copy(), case.test_scenario) for case in source_cases)
    monkeypatch.setattr(
        "src.qa_analyst.ui.standardisation_page.get_settings",
        lambda: Settings(None, "synthetic-model", False),
    )
    app = _page_app(state, monkeypatch)

    app.run()
    assert app.exception == []
    assert state[STANDARDIZED_CASES] is None
    assert any(button.label == "Standardize Test Cases" for button in app.button)

    app.button[0].click().run()
    assert app.exception == []
    standardized = app.session_state[STANDARDIZED_CASES]
    assert len(standardized) == len(source_cases)
    assert standardized[0].source_filename == "suggestions.csv"
    assert standardized[0].worksheet_name == "CSV"
    assert standardized[0].excel_row_number == 2
    assert standardized[0].original_scenario == "  Submit   valid credentials  "
    assert standardized[0].title == "Submit valid credentials"
    assert source_cases[0].original_data["Extra"] == "keep me"
    assert tuple((case.original_data.copy(), case.test_scenario) for case in source_cases) == original_snapshot

    frames = [frame.value for frame in app.dataframe]
    assert any("Original Scenario / Title" in frame.columns for frame in frames)
    assert any("Standardized Scenario / Title" in frame.columns for frame in frames)
    assert any("Source" in frame.columns for frame in frames)


def test_analysis_and_successful_upload_are_required_before_suggestions():
    state = _state()
    state["qa_analysis_result"] = None
    try:
        standardize_for_active_upload(state)
    except SuggestionUIError as exc:
        assert "run analysis" in str(exc)
    else:
        raise AssertionError("Standardization accepted missing analysis")


def test_deterministic_improvements_do_not_construct_or_call_gemini(monkeypatch):
    state = _state()
    monkeypatch.setattr(
        "src.qa_analyst.ui.suggestions_controller._provider_for_explicit_request",
        lambda: (_ for _ in ()).throw(AssertionError("Provider called without AI opt-in")),
    )
    result = improve_for_active_upload(state)

    assert isinstance(result, ImprovementResult)
    assert result.provider_state is ProviderState.NOT_CONFIGURED
    assert any(item.suggestion.source_reference.original_row_number == 3 for item in result.suggestions)
    assert all(item.review.status.value == "Pending Review" for item in result.suggestions)


def test_ai_provider_is_requested_only_for_explicit_opted_in_controller_actions(monkeypatch):
    state = _state()
    calls = []
    marker_provider = object()
    monkeypatch.setattr(
        "src.qa_analyst.ui.suggestions_controller._provider_for_explicit_request",
        lambda: calls.append("provider") or marker_provider,
    )
    monkeypatch.setattr(
        "src.qa_analyst.ui.suggestions_controller.improve_incomplete_cases",
        lambda cases, analysis, **kwargs: calls.append(kwargs) or ImprovementResult((), ProviderState.SUCCEEDED_NO_SUGGESTIONS),
    )
    result = improve_for_active_upload(state, use_ai=True)

    assert isinstance(result, ImprovementResult)
    assert calls[0] == "provider"
    assert calls[1]["provider"] is marker_provider
    assert calls[1]["external_processing_approved"] is True


def test_ai_page_actions_are_opt_in_and_no_provider_is_called_on_reruns(monkeypatch):
    state = _state()
    provider_calls = []
    monkeypatch.setattr(
        "src.qa_analyst.ui.suggestions_controller._provider_for_explicit_request",
        lambda: provider_calls.append("called"),
    )
    app = _page_app(state, monkeypatch, ai_available=False)

    app.run()
    assert app.exception == []
    assert app.session_state[IMPROVEMENT_RESULT] is None
    assert app.session_state[REWRITE_RESULT] is None
    assert app.session_state[SCENARIO_RESULT] is None
    assert provider_calls == []
    assert any("sent to Google Gemini" in item.value for item in app.warning)
    ai_buttons = [button for button in app.button if button.label in {
        "Generate AI Rewrite Proposals", "Generate Missing Scenario Suggestions",
    }]
    assert len(ai_buttons) == 2 and all(button.disabled for button in ai_buttons)
    app.run()
    assert provider_calls == []


def test_ai_improvement_requires_opt_in_and_then_calls_existing_service(monkeypatch):
    state = _state()
    from src.qa_analyst.ui import suggestions_controller
    from src.qa_analyst.ui import standardisation_page

    calls = []
    marker = object()
    monkeypatch.setattr(standardisation_page, "get_settings", lambda: Settings("sentinel", "synthetic-model", True))
    monkeypatch.setattr(suggestions_controller, "_provider_for_explicit_request", lambda: marker)
    monkeypatch.setattr(
        suggestions_controller,
        "improve_incomplete_cases",
        lambda cases, analysis, **kwargs: calls.append(kwargs) or ImprovementResult((), ProviderState.SUCCEEDED_NO_SUGGESTIONS),
    )
    app = _page_app(state, monkeypatch, ai_available=True).run()
    ai_button = next(button for button in app.button if button.label == "Generate Improvement Suggestions")
    ai_button.click().run()
    assert len(calls) == 1
    assert calls[0]["provider"] is None
    assert calls[0]["external_processing_approved"] is False
    calls.clear()
    checkbox = next(item for item in app.checkbox if "I approve sending" in item.label)
    checkbox.check().run()
    next(button for button in app.button if button.label == "Generate Improvement Suggestions").click().run()
    assert len(calls) == 1
    assert calls[0]["provider"] is marker
    assert calls[0]["external_processing_approved"] is True
    assert app.exception == []


def test_rewrite_and_missing_scenario_actions_reuse_existing_engines(monkeypatch):
    from src.qa_analyst.ui import suggestions_controller

    state = _state()
    calls = []
    monkeypatch.setattr(suggestions_controller, "_provider_for_explicit_request", lambda: object())
    monkeypatch.setattr(
        suggestions_controller,
        "rewrite_test_cases",
        lambda cases, analysis, **kwargs: calls.append(("rewrite", kwargs["external_processing_approved"]))
        or RewriteResult((), ProviderState.SUCCEEDED_NO_SUGGESTIONS),
    )
    monkeypatch.setattr(
        suggestions_controller,
        "generate_missing_scenarios",
        lambda analysis, provider: calls.append(("scenarios", provider is not None))
        or ScenarioGenerationResult((), (), ()),
    )

    assert isinstance(rewrite_for_active_upload(state), RewriteResult)
    assert isinstance(scenarios_for_active_upload(state), ScenarioGenerationResult)
    assert calls == [("rewrite", True), ("scenarios", True)]


def test_missing_gemini_configuration_fails_safely_without_exposing_values(monkeypatch):
    from src.qa_analyst.ui import suggestions_controller

    state = _state()
    secret_sentinel = "synthetic-api-key-sentinel"
    monkeypatch.setattr(
        suggestions_controller, "get_settings",
        lambda: Settings(None, "synthetic-model", False),
    )
    try:
        rewrite_for_active_upload(state)
    except SuggestionUIError as exc:
        assert "GEMINI_API_KEY is not configured" in str(exc)
        assert secret_sentinel not in str(exc)
    else:
        raise AssertionError("Missing Gemini configuration unexpectedly proceeded")


def test_upload_replacement_and_clear_invalidate_all_suggestion_outputs():
    state = _state()
    standardize_for_active_upload(state)
    improve_for_active_upload(state)
    state[REWRITE_RESULT] = RewriteResult((), ProviderState.NOT_CONFIGURED)
    state[SCENARIO_RESULT] = ScenarioGenerationResult((), (), ())
    assert state[STANDARDIZED_CASES] is not None
    assert state[IMPROVEMENT_RESULT] is not None

    replacement = b"Test Scenario,Screen Name,Priority\nAnother case,Profile,P2\n"
    outcome = validate_uploaded_file(BytesIO(replacement), "new.csv")
    store_active_upload(state, filename="new.csv", content=replacement, validation=outcome)
    assert state[STANDARDIZED_CASES] is None
    assert state[IMPROVEMENT_RESULT] is None
    assert state[REWRITE_RESULT] is None
    assert state[SCENARIO_RESULT] is None
    assert state[SUGGESTION_SOURCE_FINGERPRINT] is None

    run_analysis_for_active_upload(state)
    standardize_for_active_upload(state)
    clear_upload_state(state)
    assert state[ACTIVE_UPLOAD] is None
    assert state[STANDARDIZED_CASES] is None
    assert state[IMPROVEMENT_RESULT] is None
