"""Thin UI adapters over the central review queue and SQLite store."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory, UnifiedReviewItem
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint, validated_cases_from_state
from src.qa_analyst.ui.session_state import (
    IMPROVEMENT_RESULT,
    REWRITE_RESULT,
    REVIEW_QUEUE_ITEMS,
    SCENARIO_RESULT,
    STANDARDIZED_CASES,
    SUGGESTION_SOURCE_FINGERPRINT,
    invalidate_automation_state,
)


class ReviewUIError(ValueError):
    """Safe message for review workspace errors."""


def get_review_service() -> ReviewQueueService:
    """Create the existing central service using its configured local store."""
    return ReviewQueueService(ReviewStore())


def sync_current_results(state: MutableMapping[str, Any], service: ReviewQueueService) -> tuple[UnifiedReviewItem, ...]:
    """Explicitly register current session suggestions, then refresh the central queue."""
    current_fingerprint = active_source_fingerprint(state)
    if not current_fingerprint or current_fingerprint != state.get(SUGGESTION_SOURCE_FINGERPRINT):
        raise ReviewUIError("Generate current results for the active validated upload before adding them to review.")
    cases = validated_cases_from_state(state)
    if not cases:
        raise ReviewUIError("A successfully validated upload is required before adding results to review.")

    standardized = state.get(STANDARDIZED_CASES) or ()
    improvement_result = state.get(IMPROVEMENT_RESULT)
    rewrite_result = state.get(REWRITE_RESULT)
    scenario_result = state.get(SCENARIO_RESULT)
    service.register_all(
        standardized_cases=standardized,
        improvements=improvement_result.suggestions if improvement_result else (),
        rewrites=rewrite_result.suggestions if rewrite_result else (),
        scenarios=scenario_result.suggestions if scenario_result else (),
        source_cases=cases,
    )
    return refresh_queue(state, service)


def refresh_queue(
    state: MutableMapping[str, Any],
    service: ReviewQueueService,
    *,
    category: ReviewCategory | None = None,
    status: ReviewStatus | None = None,
    module_name: str | None = None,
    screen_name: str | None = None,
) -> tuple[UnifiedReviewItem, ...]:
    """Query current persisted state and replace the session's display snapshot."""
    items = service.list_queue(
        category=category, status=status,
        module_name=module_name, screen_name=screen_name,
    )
    state[REVIEW_QUEUE_ITEMS] = items
    return items


def perform_review_action(
    state: MutableMapping[str, Any],
    service: ReviewQueueService,
    *,
    item_id: str,
    action: str,
    reason: str | None = None,
    comment: str | None = None,
) -> tuple[UnifiedReviewItem, ...]:
    """Delegate a confirmed decision/comment to ReviewQueueService and refresh."""
    if action == "approve":
        service.approve(item_id, comment=comment)
    elif action == "reject":
        service.reject(item_id, reason or "", comment=comment)
    elif action == "clarify":
        service.request_clarification(item_id, reason or "", comment=comment)
    elif action == "comment":
        service.add_comment(item_id, comment or "")
    else:
        raise ReviewUIError("Unsupported review action.")
    if action in {"approve", "reject", "clarify"}:
        invalidate_automation_state(state)
    return refresh_queue(state, service)
