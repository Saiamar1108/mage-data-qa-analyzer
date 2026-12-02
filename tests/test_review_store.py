"""Offline persistence and transition tests for AI human review."""

import pytest

from src.qa_analyst.ai.review_store import ReviewStateError, ReviewStatus, ReviewStore


def test_findings_start_pending_and_reviewer_decisions_are_persisted(tmp_path):
    database = tmp_path / "reviews.sqlite"
    store = ReviewStore(database)

    created = store.create_pending("finding-1", "missing_scenario", {"scenario": "Check boundary input", "row": 8})
    assert created.status is ReviewStatus.PENDING_REVIEW
    assert created.reviewer is None

    approved = store.transition("finding-1", ReviewStatus.APPROVED, reviewer="qa-user", comment="Reviewed against requirements")
    assert approved.status is ReviewStatus.APPROVED
    assert approved.reviewer == "qa-user"
    assert store.list_records(ReviewStatus.PENDING_REVIEW) == ()
    assert store.list_records(ReviewStatus.APPROVED) == (approved,)

    restored = ReviewStore(database).get("finding-1")
    assert restored == approved


@pytest.mark.parametrize("decision", [ReviewStatus.APPROVED, ReviewStatus.REJECTED, ReviewStatus.NEEDS_CLARIFICATION])
def test_pending_review_can_transition_to_each_required_human_state(tmp_path, decision):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    store.create_pending("finding", "coverage_reasoning", {"screen": "Users"})

    updated = store.transition("finding", decision)

    assert updated.status is decision
    assert len(store.history("finding")) == 1
    assert store.history("finding")[0].to_status is decision


def test_needs_clarification_can_return_to_pending_and_terminal_states_require_reopen(tmp_path):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    store.create_pending("finding", "semantic_duplicate", {"refs": [2, 3]})
    store.transition("finding", ReviewStatus.NEEDS_CLARIFICATION, reviewer="qa", comment="Need requirement details")
    store.transition("finding", ReviewStatus.PENDING_REVIEW, reviewer="analyst", comment="Clarification added")
    store.transition("finding", ReviewStatus.REJECTED, reviewer="qa", comment="Not a duplicate")

    with pytest.raises(ReviewStateError, match="not allowed"):
        store.transition("finding", ReviewStatus.APPROVED)

    reopened = store.transition("finding", ReviewStatus.NEEDS_CLARIFICATION, reviewer="lead", comment="Recheck")
    assert reopened.status is ReviewStatus.NEEDS_CLARIFICATION
    assert [event.to_status for event in store.history("finding")] == [
        ReviewStatus.NEEDS_CLARIFICATION,
        ReviewStatus.PENDING_REVIEW,
        ReviewStatus.REJECTED,
        ReviewStatus.NEEDS_CLARIFICATION,
    ]


def test_duplicate_ids_invalid_content_and_unknown_findings_are_rejected(tmp_path):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    store.create_pending("finding", "case_improvement", {"value": "suggestion"})
    with pytest.raises(ReviewStateError, match="already exists"):
        store.create_pending("finding", "case_improvement", {})
    with pytest.raises(ValueError, match="finite JSON"):
        store.create_pending("bad", "case_improvement", {"confidence": float("nan")})
    with pytest.raises(ReviewStateError, match="not found"):
        store.transition("missing", ReviewStatus.APPROVED)
