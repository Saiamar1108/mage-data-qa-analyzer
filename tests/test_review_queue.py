"""Offline tests for unified central human review and audit behavior."""

import sqlite3
from dataclasses import replace

import pytest

from src.qa_analyst.ai.review_store import ReviewStateError, ReviewStatus, ReviewStore
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.improvement import ImprovementItem, ImprovementSuggestion, ImprovementType
from src.qa_analyst.models.rewrite import RewriteField, RewriteItem, RewriteSuggestion
from src.qa_analyst.models.scenario_suggestion import (
    ScenarioSuggestion, ScenarioSuggestionItem, ScenarioSuggestionReview,
)
from src.qa_analyst.models.review import ReviewCategory
from tests.test_analysis_engine import make_case


def _all_categories():
    case = make_case(8, "Create account with valid name", "Account Form", "Accounts")
    reference = case_reference(case)
    standardized = standardize_test_case(case)
    improvement_suggestion = ImprovementSuggestion(
        "improvement-1", reference, "test_steps", ImprovementType.CLARIFICATION_REQUIRED,
        None, None, "Confirm the missing source steps.",
    )
    improvement = ImprovementItem(improvement_suggestion)
    rewrite_suggestion = RewriteSuggestion(
        "rewrite-1", reference, RewriteField.SCENARIO_TITLE,
        "Create account with valid name", "Create account with valid name",
        "Create an account with a valid name", "Grammar edit", ("Create account",), 0.9,
    )
    rewrite = RewriteItem(rewrite_suggestion)
    scenario_suggestion = ScenarioSuggestion(
        "scenario-1", "Accounts", "Account Form", "Boundary conditions",
        "Check boundary condition for account name", "Potential coverage candidate.",
        (reference,), 0.8,
    )
    scenario = ScenarioSuggestionItem(scenario_suggestion, ScenarioSuggestionReview("scenario-1"))
    return case, standardized, improvement, rewrite, scenario


def test_unified_queue_adapts_all_four_categories_and_filters(tmp_path):
    case, standardized, improvement, rewrite, scenario = _all_categories()
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    items = service.register_all(
        standardized_cases=[standardized], improvements=[improvement], rewrites=[rewrite],
        scenarios=[scenario], source_cases=[case],
    )

    assert len(items) == 4
    assert {item.category for item in items} == {category.value for category in ReviewCategory}
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in items)
    assert all(item.source_references[0].key == case_reference(case).key for item in items)
    assert len(service.list_queue(module_name="Accounts", screen_name="Account Form")) == 4
    assert len(service.list_queue(category=ReviewCategory.REWRITE)) == 1
    assert service.approved_items() == ()


def test_approve_reject_clarify_and_comment_are_audited(tmp_path):
    _case, standardized, _improvement, _rewrite, _scenario = _all_categories()
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    item = service.add_standardized_case(standardized)
    assert service.add_standardized_case(standardized) == item

    approved = service.approve(item.review_item_id, reviewer="qa-reviewer", comment="Checked source", action_id="approve-1")
    assert approved.status is ReviewStatus.APPROVED
    assert approved.reviewer == "qa-reviewer"
    assert approved.created_at and approved.updated_at
    assert service.approved_items()[0].review_item_id == item.review_item_id
    with pytest.raises(ReviewStateError, match="not allowed"):
        service.approve(item.review_item_id, reviewer="qa-reviewer")

    reopened = service.request_clarification(item.review_item_id, "Confirm this source field.", reviewer="lead")
    assert reopened.status is ReviewStatus.NEEDS_CLARIFICATION
    returned = service.return_to_pending(item.review_item_id, reviewer="analyst", comment="Source clarified")
    assert returned.status is ReviewStatus.PENDING_REVIEW
    commented = service.add_comment(item.review_item_id, "Follow-up note", reviewer="analyst", action_id="comment-1")
    assert commented.status is ReviewStatus.PENDING_REVIEW

    events = service.events(item.review_item_id)
    assert [event.event_type for event in events] == [
        "created", "status_changed", "status_changed", "status_changed", "comment_added",
    ]
    assert events[1].reason is None
    assert events[2].reason == "Confirm this source field."
    assert events[1].reviewer == "qa-reviewer"
    assert len({event.created_at for event in events}) >= 1


def test_rejection_and_clarification_require_reasons_and_keep_history(tmp_path):
    _case, _standardized, improvement, _rewrite, _scenario = _all_categories()
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    item = service.add_improvement(improvement)
    with pytest.raises(ValueError, match="rejection reason"):
        service.reject(item.review_item_id, " ")
    with pytest.raises(ValueError, match="clarification request"):
        service.request_clarification(item.review_item_id, " ")

    rejected = service.reject(item.review_item_id, "Already covered by source row 9", reviewer="qa")
    assert rejected.status is ReviewStatus.REJECTED
    service.request_clarification(item.review_item_id, "Reconsider after requirement review", reviewer="lead")
    assert [event.to_status for event in service.events(item.review_item_id) if event.to_status] == [
        ReviewStatus.PENDING_REVIEW, ReviewStatus.REJECTED, ReviewStatus.NEEDS_CLARIFICATION,
    ]
    assert service.store.history(item.review_item_id)[0].to_status is ReviewStatus.REJECTED


def test_duplicate_action_id_and_duplicate_source_case_ids_are_safe(tmp_path):
    case, standardized, _improvement, _rewrite, _scenario = _all_categories()
    second_case = make_case(9, "Edit account name", "Account Form", "Accounts")
    second_case = replace(second_case, test_case_id=case.test_case_id,
                          original_data={**second_case.original_data, "Test Case ID": case.test_case_id})
    first = standardize_test_case(case)
    second = standardize_test_case(second_case)
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    first_item = service.add_standardized_case(first)
    second_item = service.add_standardized_case(second)
    assert first_item.review_item_id != second_item.review_item_id
    assert first_item.source_references[0].original_test_case_id == second_item.source_references[0].original_test_case_id
    assert first_item.source_references[0].key != second_item.source_references[0].key

    service.add_comment(first_item.review_item_id, "Initial", action_id="same-action")
    with pytest.raises(ReviewStateError, match="Duplicate review action"):
        service.add_comment(first_item.review_item_id, "Duplicate", action_id="same-action")
    service.add_comment(first_item.review_item_id, "Same comment")
    with pytest.raises(ReviewStateError, match="Duplicate review action"):
        service.add_comment(first_item.review_item_id, "Same comment")


def test_immutable_snapshot_and_content_id_conflict(tmp_path):
    case, standardized, _improvement, _rewrite, _scenario = _all_categories()
    store = ReviewStore(tmp_path / "reviews.sqlite")
    service = ReviewQueueService(store)
    item = service.add_standardized_case(standardized)
    original_review_status = standardized.review_status
    exposed = item.content
    exposed["title"] = "mutated locally"
    assert service.list_queue()[0].content["title"] == standardized.title
    assert standardized.review_status == original_review_status
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with store._connect() as db:
            db.execute("UPDATE reviews SET content_json='{}' WHERE finding_id=?", (item.review_item_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with store._connect() as db:
            db.execute("UPDATE review_events SET comment='rewritten' WHERE finding_id=?", (item.review_item_id,))

    changed_case = replace(case, test_scenario="Changed source title",
                           original_data={**case.original_data, "Test Scenario": "Changed source title"})
    changed = standardize_test_case(changed_case)
    with pytest.raises(ReviewStateError, match="different immutable content"):
        service.add_standardized_case(changed)


def test_existing_review_database_is_migrated_without_misclassifying_phase4_findings(tmp_path):
    database = tmp_path / "legacy.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("""CREATE TABLE reviews (
            finding_id TEXT PRIMARY KEY, finding_type TEXT NOT NULL, content_json TEXT NOT NULL,
            status TEXT NOT NULL, reviewer TEXT, comment TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE review_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT, finding_id TEXT NOT NULL,
            from_status TEXT NOT NULL, to_status TEXT NOT NULL, reviewer TEXT, comment TEXT,
            changed_at TEXT NOT NULL, FOREIGN KEY (finding_id) REFERENCES reviews(finding_id)
        )""")
        db.execute("INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
            "phase4-1", "missing_scenario", '{"screen_name":"Users"}', "Approved", "reviewer", None,
            "2025-01-01T00:00:00+00:00", "2025-01-01T00:00:00+00:00",
        ))
        db.execute("INSERT INTO review_history(finding_id, from_status, to_status, reviewer, comment, changed_at) VALUES (?, ?, ?, ?, ?, ?)", (
            "phase4-1", "Pending Review", "Approved", "old reviewer", "legacy decision",
            "2025-01-01T00:00:00+00:00",
        ))
    store = ReviewStore(database)
    service = ReviewQueueService(store)
    legacy = store.get("phase4-1")
    assert legacy.status is ReviewStatus.APPROVED
    assert legacy.module_name is None and legacy.source_references == ()
    assert store.history("phase4-1")[0].comment == "legacy decision"
    assert service.list_queue() == ()
