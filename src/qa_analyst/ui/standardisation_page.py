"""Streamlit view for standardized cases and review-only suggestions."""

from __future__ import annotations

import streamlit as st

from config.settings import get_settings
from src.qa_analyst.ai.gemini_provider import GeminiProviderError
from src.qa_analyst.models.improvement import ImprovementResult
from src.qa_analyst.models.rewrite import RewriteResult
from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.ui.analysis_controller import (
    active_source_fingerprint,
    current_analysis_from_state,
    validated_cases_from_state,
)
from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    IMPROVEMENT_RESULT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    STANDARDIZED_CASES,
    SUGGESTION_ERRORS,
    SUGGESTION_SOURCE_FINGERPRINT,
)
from src.qa_analyst.ui.suggestions_controller import (
    SuggestionUIError,
    improve_for_active_upload,
    rewrite_for_active_upload,
    scenarios_for_active_upload,
    standardize_for_active_upload,
)


def render_standardisation_page() -> None:
    """Render explicit, source-preserving standardisation and proposal actions."""
    st.title("Standardisation & Improvements")
    st.caption("Compare source records with standardized views and review-only suggestions.")
    cases = validated_cases_from_state(st.session_state)
    analysis = current_analysis_from_state(st.session_state)
    if not cases or analysis is None:
        st.info("Validate an upload and run analysis on the Dashboard before continuing.")
        return

    upload = st.session_state[ACTIVE_UPLOAD]
    st.write(f"**Source:** {safe_display_text(upload['filename'])} · {len(cases):,} test cases")
    settings = get_settings()
    ai_available = settings.gemini_configured and settings.gemini_free_tier_confirmed
    if ai_available:
        st.caption("Gemini is configured for the existing model. AI requests remain opt-in below.")
    else:
        st.caption("Gemini AI actions are unavailable until the API key and free-tier confirmation are configured.")

    current_fingerprint = active_source_fingerprint(st.session_state)
    if st.session_state.get(SUGGESTION_SOURCE_FINGERPRINT) != current_fingerprint:
        st.session_state[STANDARDIZED_CASES] = None
        st.session_state[IMPROVEMENT_RESULT] = None
        st.session_state[REWRITE_RESULT] = None
        st.session_state[SCENARIO_RESULT] = None
        st.session_state[SUGGESTION_SOURCE_FINGERPRINT] = None

    with st.expander("External AI processing", expanded=False):
        st.warning(
            "When enabled, source scenario text and relevant test-case context are sent to Google Gemini "
            "for AI wording or missing-scenario suggestions. Do not submit confidential company or customer "
            "data without company approval. Checking this box does not send data; you must also select an AI action."
        )
        ai_opt_in = st.checkbox(
            "I approve sending this upload's relevant test-case text to the configured Gemini model for this session.",
            key="qa_suggestions_ai_opt_in",
            disabled=not ai_available,
        )

    standard_tab, improvement_tab, rewrite_tab, scenario_tab = st.tabs((
        "Standardized Cases", "Improvement Suggestions", "AI Rewrite Proposals", "Missing Scenarios",
    ))
    with standard_tab:
        _render_standardization(cases)
    with improvement_tab:
        _render_improvements(ai_available, ai_opt_in)
    with rewrite_tab:
        _render_rewrites(ai_available, ai_opt_in)
    with scenario_tab:
        _render_scenarios(ai_available, ai_opt_in)


def _render_standardization(cases) -> None:
    st.subheader("Original and standardized values")
    if st.button("Standardize Test Cases", key="qa_standardize_cases", type="primary"):
        _invoke("standardize", lambda: standardize_for_active_upload(st.session_state))
    standardized = st.session_state.get(STANDARDIZED_CASES)
    if standardized is None:
        st.info("Standardization has not been run for this upload.")
        return
    source_by_trace = {
        (case.source_filename, case.worksheet_name, case.source_row_number): case
        for case in cases
    }
    rows = [
        _standardized_row(source_by_trace.get(record.traceability), record)
        for record in standardized
    ]
    render_table(rows, empty_message="No standardized cases were produced.")
    st.caption("Standardized records are separate immutable views; the original imported records are not changed.")


def _render_improvements(ai_available: bool, ai_opt_in: bool) -> None:
    st.subheader("Improvement suggestions")
    st.caption("Deterministic missing-field and clarification suggestions are available offline.")
    if st.button("Generate Improvement Suggestions", key="qa_generate_improvements", type="primary"):
        _invoke("improve", lambda: improve_for_active_upload(st.session_state, use_ai=bool(ai_opt_in)))
    result = st.session_state.get(IMPROVEMENT_RESULT)
    if not isinstance(result, ImprovementResult):
        st.info("Improvement suggestions have not been generated for this upload.")
        return
    st.caption(f"Provider state: {result.provider_state.value}")
    _render_provider_outcomes(result.provider_outcomes)
    rows = []
    for item in result.suggestions:
        suggestion = item.suggestion
        rows.append({
            "Source": _reference_label(suggestion.source_reference),
            "Field": suggestion.field_name,
            "Suggestion type": suggestion.improvement_type.value,
            "Original value": suggestion.original_value or "",
            "Suggested value": suggestion.suggested_value or "",
            "Reason": suggestion.explanation,
            "Evidence": "; ".join(suggestion.evidence),
            "Confidence": suggestion.confidence if suggestion.confidence is not None else "",
            "Review status": item.review.status.value,
        })
    render_table(rows, empty_message="No improvement suggestions were returned by the selected rules/provider.")


def _render_rewrites(ai_available: bool, ai_opt_in: bool) -> None:
    st.subheader("AI rewrite proposals")
    st.caption("Rewrites are proposals only. Original and standardized text remains unchanged.")
    if st.button("Generate AI Rewrite Proposals", key="qa_generate_rewrites", type="primary", disabled=not (ai_available and ai_opt_in)):
        _invoke("rewrite", lambda: rewrite_for_active_upload(st.session_state))
    result = st.session_state.get(REWRITE_RESULT)
    if not isinstance(result, RewriteResult):
        if not ai_opt_in:
            st.info("Opt in to external Gemini processing, then select Generate AI Rewrite Proposals.")
        else:
            st.info("Rewrite proposals have not been generated for this upload.")
        return
    st.caption(f"Provider state: {result.provider_state.value}")
    _render_provider_outcomes(result.provider_outcomes)
    rows = []
    for item in result.suggestions:
        suggestion = item.suggestion
        rows.append({
            "Source": _reference_label(suggestion.source_reference),
            "Field": suggestion.field.value,
            "Original value": suggestion.original_value,
            "Standardized value": suggestion.standardized_value,
            "Proposed rewrite": suggestion.rewritten_value,
            "Reason": suggestion.explanation,
            "Evidence": "; ".join(suggestion.evidence),
            "Confidence": suggestion.confidence,
            "Review status": item.review.status.value,
        })
    render_table(rows, empty_message="Gemini returned no grounded rewrite proposals.")


def _render_scenarios(ai_available: bool, ai_opt_in: bool) -> None:
    st.subheader("Missing scenario suggestions")
    st.caption("Coverage signals are potential gaps, not proof that application functionality is missing.")
    if st.button("Generate Missing Scenario Suggestions", key="qa_generate_scenarios", type="primary", disabled=not (ai_available and ai_opt_in)):
        _invoke("scenarios", lambda: scenarios_for_active_upload(st.session_state))
    result = st.session_state.get(SCENARIO_RESULT)
    if not isinstance(result, ScenarioGenerationResult):
        if not ai_opt_in:
            st.info("Opt in to external Gemini processing, then select Generate Missing Scenario Suggestions.")
        else:
            st.info("Missing scenario suggestions have not been generated for this upload.")
        return
    _render_scenario_result(result)


def _render_scenario_result(result: ScenarioGenerationResult) -> None:
    for error in result.errors:
        st.warning(f"{safe_display_text(error.module_name)} · {safe_display_text(error.screen_name)}: {error.category}. Details withheld for safety.")
    if result.duplicates:
        with st.expander(f"Potential duplicates filtered ({len(result.duplicates)})"):
            render_table([{
                "Suggested scenario": item.scenario,
                "Coverage category": item.coverage_category,
                "Matched source": _reference_label(item.matched_reference),
                "Similarity": item.similarity_score,
                "Match type": item.match_category.value,
                "Evidence": item.explanation,
            } for item in result.duplicates])
    rows = []
    for item in result.suggestions:
        suggestion = item.suggestion
        rows.append({
            "Module": suggestion.module_name,
            "Screen": suggestion.screen_name,
            "Coverage category": suggestion.coverage_category,
            "Suggested scenario": suggestion.scenario,
            "Support": suggestion.support.value,
            "Reason": suggestion.explanation,
            "Source evidence": "; ".join(_reference_label(ref) for ref in suggestion.evidence),
            "Confidence": suggestion.confidence,
            "Review status": item.review.status.value,
        })
    render_table(rows, empty_message="No source-supported missing scenario suggestions were produced.")


def _standardized_row(source_case, record: StandardizedTestCase) -> dict[str, object]:
    original = record.original_values
    return {
        "Source": f"{record.source_filename} · {record.worksheet_name} · row {record.excel_row_number}",
        "Test Case ID (original)": record.original_test_case_id or "",
        "Original Module": _original_value(source_case, "module", original.get("module")),
        "Standardized Module": record.module or "",
        "Original Screen Name": _original_value(source_case, "screen_name", original.get("screen_name")),
        "Standardized Screen Name": record.screen_name or "",
        "Original Scenario / Title": record.original_scenario or "",
        "Standardized Scenario / Title": record.title or "",
        "Original Preconditions": _original_value(source_case, "preconditions", original.get("preconditions")),
        "Standardized Preconditions": record.preconditions or "",
        "Original Test Steps": _original_value(source_case, "test_steps", original.get("test_steps")),
        "Standardized Test Steps": record.test_steps or "",
        "Original Expected Result": _original_value(source_case, "expected_result", original.get("expected_result")),
        "Standardized Expected Result": record.expected_result or "",
        "Original Priority": _original_value(source_case, "priority", original.get("priority")),
        "Standardized Priority": record.priority or "",
        "Modified fields": ", ".join(change.field_name for change in record.changes),
        "Change reasons": "; ".join(change.reason for change in record.changes),
        "Unknown source columns": ", ".join(record.unknown_columns),
    }


def _original_value(source_case, attribute: str, fallback) -> str:
    value = getattr(source_case, attribute, fallback) if source_case is not None else fallback
    return "" if value is None else str(value)


def _reference_label(reference) -> str:
    return f"{reference.source_filename} · {reference.worksheet_name} · row {reference.original_row_number}"


def _render_provider_outcomes(outcomes) -> None:
    for outcome in outcomes:
        if outcome.message:
            st.warning(f"{safe_display_text(outcome.module_name)} · {safe_display_text(outcome.screen_name)}: {outcome.state.value}. {safe_display_text(outcome.message)}")


def _invoke(operation: str, callback) -> None:
    try:
        with st.spinner("Working…"):
            callback()
    except SuggestionUIError as exc:
        st.error(str(exc))
    except GeminiProviderError as exc:
        # Provider errors are typed and sanitized by the existing boundary.
        status = f" (HTTP {exc.status_code})" if exc.status_code else ""
        st.error(f"Gemini request stopped: {exc.category.value}{status}. {exc.message}")
    except Exception:
        st.error(f"{operation.capitalize()} could not be completed. Sensitive details were withheld.")
