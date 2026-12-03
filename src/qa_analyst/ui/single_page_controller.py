"""Small orchestration adapters for the unified, explicit-click workspace."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

from src.qa_analyst.ui.analysis_controller import (
    ORGANISATION_RESULT,
    build_organisation_for_active_upload,
    categorise_with_ai_for_active_upload,
    run_analysis_for_active_upload,
)
from src.qa_analyst.ui.review_controller import get_review_service, sync_current_results
from src.qa_analyst.ui.session_state import (
    IMPROVEMENT_RESULT,
    ORGANIZATION_ERROR,
    ORGANIZATION_SOURCE_FINGERPRINT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    SUGGESTION_ERRORS,
)
from src.qa_analyst.ui.suggestions_controller import (
    improve_for_active_upload,
    rewrite_for_active_upload,
    scenarios_for_active_upload,
    standardize_for_active_upload,
)


def organize_active_upload(
    state: MutableMapping[str, Any],
    *,
    use_ai: bool = False,
    review_service=None,
) -> tuple[str, ...]:
    """Run analysis, standardisation and deterministic suggestions on demand.

    Optional AI work is invoked only when the caller has an explicit opt-in.
    Each AI operation is isolated so a provider failure does not erase other
    completed outputs. All results stay separate from imported source cases.
    """
    errors: list[str] = []
    state[ORGANIZATION_ERROR] = None
    state[ORGANIZATION_SOURCE_FINGERPRINT] = None
    state[IMPROVEMENT_RESULT] = None
    state[REWRITE_RESULT] = None
    state[SCENARIO_RESULT] = None
    state[SUGGESTION_ERRORS] = {}
    state[ORGANISATION_RESULT] = None
    try:
        analysis = run_analysis_for_active_upload(state)
        build_organisation_for_active_upload(state, analysis)
        standardize_for_active_upload(state)
        improve_for_active_upload(state, use_ai=False)
    except Exception as exc:
        state[ORGANIZATION_ERROR] = _safe_operation_error(exc)
        return (state[ORGANIZATION_ERROR],)

    if use_ai:
        for label, operation in (
            ("AI improvement suggestions", lambda current: improve_for_active_upload(current, use_ai=True)),
            ("AI rewriting", rewrite_for_active_upload),
            ("Missing-scenario suggestions", scenarios_for_active_upload),
            ("AI scenario grouping", categorise_with_ai_for_active_upload),
        ):
            try:
                operation(state)
            except Exception:
                errors.append(f"{label} could not be completed. Rule-based results remain available.")

    try:
        sync_current_results(state, review_service or get_review_service())
    except Exception:
        # Keep successful analysis/suggestion results visible. Review service
        # errors are surfaced separately; they must not masquerade as approval.
        errors.append("Results were created, but the central review queue could not be refreshed.")

    from src.qa_analyst.ui.analysis_controller import active_source_fingerprint

    state[ORGANIZATION_SOURCE_FINGERPRINT] = active_source_fingerprint(state)
    state[ORGANIZATION_ERROR] = None
    state[SUGGESTION_ERRORS] = {
        **state.get(SUGGESTION_ERRORS, {}),
        **({"workspace": " ".join(errors)} if errors else {}),
    }
    return tuple(errors)


def _safe_operation_error(error: Exception) -> str:
    """Return a fixed message so parser/provider/source values cannot leak."""
    del error
    return "Test cases could not be organised. Check the validated upload and try again."
