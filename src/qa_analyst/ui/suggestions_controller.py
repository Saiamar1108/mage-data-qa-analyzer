"""Session adapters for explicit standardisation and suggestion requests."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

from config.settings import get_settings
from src.qa_analyst.ai.gemini_provider import GeminiProvider
from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.generation.improvement_engine import improve_incomplete_cases
from src.qa_analyst.generation.rewrite_engine import rewrite_test_cases
from src.qa_analyst.generation.scenario_generator import generate_missing_scenarios
from src.qa_analyst.generation.standardizer import standardize_test_cases
from src.qa_analyst.models.improvement import ImprovementResult
from src.qa_analyst.models.rewrite import RewriteResult
from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.ui.analysis_controller import (
    AnalysisUIError,
    active_source_fingerprint,
    current_analysis_from_state,
    validated_cases_from_state,
)
from src.qa_analyst.ui.session_state import (
    IMPROVEMENT_RESULT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    STANDARDIZED_CASES,
    SUGGESTION_ERRORS,
    SUGGESTION_SOURCE_FINGERPRINT,
)


class SuggestionUIError(ValueError):
    """Sanitized message suitable for presentation in the UI."""


def _inputs(state: MutableMapping[str, Any]) -> tuple[tuple, AnalysisResult, str]:
    cases = validated_cases_from_state(state)
    analysis = current_analysis_from_state(state)
    fingerprint = active_source_fingerprint(state)
    if not cases or analysis is None or fingerprint is None:
        raise SuggestionUIError("Validate an upload and run analysis before generating these results.")
    return cases, analysis, fingerprint


def _provider_for_explicit_request() -> GeminiProvider:
    """Load the configured provider only after an explicit AI action."""
    settings = get_settings()
    if not settings.gemini_configured:
        raise SuggestionUIError("Gemini is unavailable because GEMINI_API_KEY is not configured.")
    if not settings.gemini_free_tier_confirmed:
        raise SuggestionUIError("Gemini requests are disabled until free-tier access is confirmed in settings.")
    return GeminiProvider(settings)


def _save_error(state: MutableMapping[str, Any], operation: str, exc: Exception) -> None:
    """Store a stable error category without exposing provider payloads or source text."""
    state[SUGGESTION_ERRORS] = {**state.get(SUGGESTION_ERRORS, {}), operation: str(exc)}


def _run(state: MutableMapping[str, Any], operation: str, function):
    cases, analysis, fingerprint = _inputs(state)
    try:
        result = function(cases, analysis)
    except SuggestionUIError as exc:
        _save_error(state, operation, exc)
        raise
    except Exception:
        message = "This operation could not be completed. Check provider configuration or try again."
        _save_error(state, operation, message)
        raise SuggestionUIError(message) from None
    state[SUGGESTION_SOURCE_FINGERPRINT] = fingerprint
    errors = dict(state.get(SUGGESTION_ERRORS, {}))
    errors.pop(operation, None)
    state[SUGGESTION_ERRORS] = errors
    return result


def standardize_for_active_upload(state: MutableMapping[str, Any]) -> tuple[StandardizedTestCase, ...]:
    """Standardize only after the caller explicitly invokes this operation."""
    cases, _analysis, fingerprint = _inputs(state)
    try:
        result = standardize_test_cases(cases)
    except Exception:
        message = "Standardisation could not be completed for this upload."
        _save_error(state, "standardize", message)
        raise SuggestionUIError(message) from None
    state[STANDARDIZED_CASES] = result
    state[SUGGESTION_SOURCE_FINGERPRINT] = fingerprint
    return result


def improve_for_active_upload(
    state: MutableMapping[str, Any], *, use_ai: bool = False,
) -> ImprovementResult:
    """Create deterministic suggestions, optionally requesting AI wording."""
    def operation(cases, analysis):
        provider = _provider_for_explicit_request() if use_ai else None
        standardized = state.get(STANDARDIZED_CASES)
        return improve_incomplete_cases(
            cases, analysis, standardized_cases=standardized, provider=provider,
            external_processing_approved=use_ai,
        )
    result = _run(state, "improve", operation)
    state[IMPROVEMENT_RESULT] = result
    return result


def rewrite_for_active_upload(state: MutableMapping[str, Any]) -> RewriteResult:
    """Generate AI rewrite proposals only after a caller-initiated request."""
    def operation(cases, analysis):
        provider = _provider_for_explicit_request()
        return rewrite_test_cases(
            cases, analysis, standardized_cases=state.get(STANDARDIZED_CASES),
            provider=provider, external_processing_approved=True,
        )
    result = _run(state, "rewrite", operation)
    state[REWRITE_RESULT] = result
    return result


def scenarios_for_active_upload(state: MutableMapping[str, Any]) -> ScenarioGenerationResult:
    """Generate new scenario proposals only after a caller-initiated request."""
    result = _run(
        state, "scenarios",
        lambda _cases, analysis: generate_missing_scenarios(analysis, _provider_for_explicit_request()),
    )
    state[SCENARIO_RESULT] = result
    return result
