"""Offline review-workspace tests using a temporary central ReviewStore."""

from io import BytesIO

from streamlit.testing.v1 import AppTest

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.improvement import ImprovementItem, ImprovementSuggestion, ImprovementType
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.models.rewrite import RewriteField, RewriteItem, RewriteSuggestion
from src.qa_analyst.models.scenario_suggestion import ScenarioSuggestion, ScenarioSuggestionItem, ScenarioSuggestionReview
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint, run_analysis_for_active_upload
from src.qa_analyst.ui.review_controller import (
    perform_review_action,
    refresh_queue,
    sync_current_results,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_ASSESSED_ENVIRONMENT,
    AUTOMATION_MAPPINGS,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_READINESS_RESULT,
    AUTOMATION_SOURCE_FINGERPRINT,
    IMPROVEMENT_RESULT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    REVIEW_QUEUE_ITEMS,
    SCRIPT_GENERATION_RESULT,
    SCRIPT_LAST_EXPORT,
    SCRIPT_SOURCE_FINGERPRINT,
    SCRIPT_VALIDATION_REPORT,
    STANDARDIZED_CASES,
    SUGGESTION_SOURCE_FINGERPRINT,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import validate_uploaded_file
from src.qa_analyst.models.improvement import ImprovementResult, ProviderState
from src.qa_analyst.models.rewrite import RewriteResult
from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult


CSV = (
    b"Test Case ID,Module,Screen Name,Test Scenario,Priority,Test Steps,Expected Result\n"
    b"DUP,Accounts,Account Form,Create account with valid name,P1,Enter account name,Account created\n"
    b"DUP,Accounts,Account Form,Edit account name,P2,Edit account name,Name updated\n"
)


def _state():
    outcome = validate_uploaded_file(BytesIO(CSV), "review.csv")
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename="review.csv", content=CSV, validation=outcome)
    run_analysis_for_active_upload(state)
    cases = outcome.validation.cases
    first = cases[0]
    reference = case_reference(first)
    standardized = standardize_test_case(first)
    improvement = ImprovementItem(ImprovementSuggestion(
        "ui-improvement", reference, "test_steps", ImprovementType.CLARIFICATION_REQUIRED,
        None, None, "Confirm the source steps.", ("Source row contains no step detail",),
    ))
    rewrite = RewriteItem(RewriteSuggestion(
        "ui-rewrite", reference, RewriteField.SCENARIO_TITLE, first.test_scenario,
        first.test_scenario, "Create an account with a valid name", "Grammar proposal",
        ("Create account with valid name",), 0.9,
    ))
    scenario = ScenarioSuggestionItem(
        ScenarioSuggestion("ui-scenario", "Accounts", "Account Form", "Boundary conditions",
                           "Review account-name boundaries", "Potential coverage proposal.",
                           (reference,), 0.75),
        ScenarioSuggestionReview("ui-scenario"),
    )
    state[STANDARDIZED_CASES] = (standardized,)
    state[IMPROVEMENT_RESULT] = ImprovementResult((improvement,), ProviderState.NOT_REQUESTED)
    state[REWRITE_RESULT] = RewriteResult((rewrite,), ProviderState.NOT_CONFIGURED)
    state[SCENARIO_RESULT] = ScenarioGenerationResult((scenario,), (), ())
    state[SUGGESTION_SOURCE_FINGERPRINT] = active_source_fingerprint(state)
    return state, cases


def test_register_filter_actions_and_history_use_central_service(tmp_path):
    state, _cases = _state()
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    items = sync_current_results(state, service)

    assert len(items) == 4
    assert {item.category for item in items} == {category.value for category in ReviewCategory}
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in items)
    assert len(service.list_queue(module_name="Accounts", screen_name="Account Form")) == 4
    assert len(refresh_queue(state, service, module_name="Accounts", screen_name="Account Form")) == 4
    assert len(refresh_queue(state, service, category=ReviewCategory.REWRITE)) == 1
    assert len(refresh_queue(state, service, status=ReviewStatus.PENDING_REVIEW)) == 4

    selected = next(item for item in items if item.category is ReviewCategory.STANDARDIZED_CASE)
    updated = perform_review_action(state, service, item_id=selected.review_item_id, action="approve")
    approved = next(item for item in updated if item.review_item_id == selected.review_item_id)
    assert approved.status is ReviewStatus.APPROVED
    assert len(service.approved_items()) == 1

    improvement = next(item for item in updated if item.category is ReviewCategory.IMPROVEMENT)
    perform_review_action(state, service, item_id=improvement.review_item_id,
                          action="reject", reason="Duplicate source coverage", comment="Checked rows")
    rejected = service.store.get(improvement.review_item_id)
    assert rejected.status is ReviewStatus.REJECTED
    assert service.events(improvement.review_item_id)[-1].reason == "Duplicate source coverage"

    rewrite = next(item for item in updated if item.category is ReviewCategory.REWRITE)
    perform_review_action(state, service, item_id=rewrite.review_item_id,
                          action="clarify", reason="Confirm the intended terminology.")
    perform_review_action(state, service, item_id=rewrite.review_item_id,
                          action="comment", comment="Please check the terminology source.")
    events = service.events(rewrite.review_item_id)
    assert [event.event_type for event in events][-2:] == ["status_changed", "comment_added"]
    assert state[REVIEW_QUEUE_ITEMS] == service.list_queue()


def test_stale_session_results_cannot_be_registered(tmp_path):
    state, _cases = _state()
    state[SUGGESTION_SOURCE_FINGERPRINT] = "stale-fingerprint"
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    try:
        sync_current_results(state, service)
    except ValueError as exc:
        assert "Generate current results" in str(exc)
    else:
        raise AssertionError("Stale results were registered")
    assert service.list_queue() == ()


def test_review_page_requires_confirmation_and_refreshes_after_action(tmp_path, monkeypatch):
    from src.qa_analyst.ui import review_page

    state, _cases = _state()
    service = ReviewQueueService(ReviewStore(tmp_path / "ui-reviews.sqlite"))
    items = service.register_all(standardized_cases=state[STANDARDIZED_CASES])
    monkeypatch.setattr(review_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.review_page import render_review_page\n"
        "render_review_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value

    app.run()
    assert app.exception == []
    assert any("Review history and audit events" in expander.label for expander in app.expander)
    assert any("Confirm approval" == button.label for button in app.button)
    next(button for button in app.button if button.label == "Confirm approval").click().run()
    assert service.list_queue()[0].status is ReviewStatus.PENDING_REVIEW
    confirmation = next(item for item in app.checkbox if "confirm approval" in item.label.casefold())
    confirmation.check().run()
    next(button for button in app.button if button.label == "Confirm approval").click().run()
    assert app.exception == []
    assert service.list_queue()[0].status is ReviewStatus.APPROVED
    assert any("Suggestion approved" in item.value for item in app.success)
    assert app.session_state[REVIEW_QUEUE_ITEMS][0].status is ReviewStatus.APPROVED
    assert len(service.events(items[0].review_item_id)) == 2


def test_review_page_requires_rejection_confirmation_and_reason(tmp_path, monkeypatch):
    from src.qa_analyst.ui import review_page

    state, _cases = _state()
    service = ReviewQueueService(ReviewStore(tmp_path / "reject-ui.sqlite"))
    item = service.register_all(standardized_cases=state[STANDARDIZED_CASES])[0]
    monkeypatch.setattr(review_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.review_page import render_review_page\n"
        "render_review_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()

    next(button for button in app.button if button.label == "Confirm rejection").click().run()
    assert service.list_queue()[0].status is ReviewStatus.PENDING_REVIEW
    assert any("Confirm rejection" in item.value for item in app.warning)

    next(item for item in app.checkbox if "confirm rejection" in item.label.casefold()).check().run()
    next(button for button in app.button if button.label == "Confirm rejection").click().run()
    assert service.list_queue()[0].status is ReviewStatus.PENDING_REVIEW
    assert any("reason is required" in item.value for item in app.warning)

    next(area for area in app.text_area if area.label.startswith("Rejection reason")).set_value("Not supported by source")
    app.run()
    next(button for button in app.button if button.label == "Confirm rejection").click().run()
    assert app.exception == []
    assert service.list_queue()[0].status is ReviewStatus.REJECTED
    assert service.events(item.review_item_id)[-1].reason == "Not supported by source"


def _standardized_review_queue(tmp_path, case_statuses=None):
    state, cases = _state()
    standardized = tuple(standardize_test_case(case) for case in cases)
    service = ReviewQueueService(ReviewStore(tmp_path / "bulk-review.sqlite"))
    items = service.register_all(standardized_cases=standardized, source_cases=cases)
    if case_statuses:
        for item, status in zip(items, case_statuses):
            if status is ReviewStatus.APPROVED:
                service.approve(item.review_item_id)
            elif status is ReviewStatus.REJECTED:
                service.reject(item.review_item_id, "Previously reviewed")
    return state, cases, service, service.list_queue()


def _review_app(state, service, monkeypatch):
    from src.qa_analyst.ui import review_page

    monkeypatch.setattr(review_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "from src.qa_analyst.ui.review_page import render_review_page\n"
        "render_review_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    return app.run()


def test_select_all_pending_bulk_approval_confirms_and_audits_each_duplicate_id(tmp_path, monkeypatch):
    state, _cases, service, items = _standardized_review_queue(tmp_path)
    state[AUTOMATION_PLANNING_RESULT] = object()
    state[SCRIPT_GENERATION_RESULT] = object()
    assert len(items) == 2
    assert items[0].source_references[0].original_test_case_id == items[1].source_references[0].original_test_case_id
    assert items[0].source_references[0].key != items[1].source_references[0].key

    app = _review_app(state, service, monkeypatch)
    next(button for button in app.button if button.label == "Select All Pending").click().run()
    assert any("2 selected" in item.value for item in app.markdown)

    next(button for button in app.button if button.label == "Approve Selected").click().run()
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in service.list_queue())
    assert any("Confirm the selected approvals" in item.value for item in app.warning)

    next(item for item in app.checkbox if item.label.startswith("Confirm approval of 2 selected")).check().run()
    next(button for button in app.button if button.label == "Approve Selected").click().run()
    assert app.exception == []
    assert all(item.status is ReviewStatus.APPROVED for item in service.list_queue())
    assert app.session_state[AUTOMATION_PLANNING_RESULT] is None
    assert app.session_state[SCRIPT_GENERATION_RESULT] is None
    assert all(item.status is ReviewStatus.APPROVED for item in app.session_state[REVIEW_QUEUE_ITEMS])
    for item in items:
        decision = service.events(item.review_item_id)[-1]
        assert decision.to_status is ReviewStatus.APPROVED


def test_bulk_rejection_requires_reason_and_audits_each_selected_item(tmp_path, monkeypatch):
    state, _cases, service, items = _standardized_review_queue(tmp_path)
    app = _review_app(state, service, monkeypatch)
    next(button for button in app.button if button.label == "Select All Pending").click().run()

    next(item for item in app.checkbox if item.label.startswith("Confirm rejection of 2 selected")).check().run()
    next(button for button in app.button if button.label == "Reject Selected").click().run()
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in service.list_queue())
    assert any("rejection reason is required" in item.value for item in app.warning)

    next(area for area in app.text_area if area.label.startswith("Rejection reason for selected cases")).set_value("Source does not support this case")
    app.run()
    next(button for button in app.button if button.label == "Reject Selected").click().run()
    assert app.exception == []
    assert all(item.status is ReviewStatus.REJECTED for item in service.list_queue())
    for item in items:
        event = service.events(item.review_item_id)[-1]
        assert event.to_status is ReviewStatus.REJECTED
        assert event.reason == "Source does not support this case"


def test_bulk_selection_is_partial_and_excludes_already_approved_cases(tmp_path, monkeypatch):
    state, _cases, service, items = _standardized_review_queue(
        tmp_path, (ReviewStatus.APPROVED, ReviewStatus.PENDING_REVIEW),
    )
    app = _review_app(state, service, monkeypatch)
    pending_row = items[1].source_references[0].original_row_number
    assert not any(
        item.label.endswith(f"row {items[0].source_references[0].original_row_number}")
        for item in app.checkbox if item.label.startswith("Select ·")
    )
    next(item for item in app.checkbox if item.label.endswith(f"row {pending_row}")).check().run()
    assert any("1 selected" in item.value for item in app.markdown)
    next(item for item in app.checkbox if item.label.startswith("Confirm approval of 1 selected")).check().run()
    next(button for button in app.button if button.label == "Approve Selected").click().run()
    statuses = {item.review_item_id: item.status for item in service.list_queue()}
    assert statuses[items[0].review_item_id] is ReviewStatus.APPROVED
    assert statuses[items[1].review_item_id] is ReviewStatus.APPROVED


def test_central_decision_invalidates_stale_automation_and_script_state(tmp_path):
    state, _cases = _state()
    service = ReviewQueueService(ReviewStore(tmp_path / "invalidate-review.sqlite"))
    item = service.register_all(standardized_cases=state[STANDARDIZED_CASES])[0]
    state.update({
        AUTOMATION_READINESS_RESULT: object(),
        AUTOMATION_PLANNING_RESULT: object(),
        AUTOMATION_SOURCE_FINGERPRINT: "old-source-fingerprint",
        AUTOMATION_MAPPINGS: {"old": "mapping"},
        AUTOMATION_ASSESSED_ENVIRONMENT: "old-environment",
        SCRIPT_GENERATION_RESULT: object(),
        SCRIPT_VALIDATION_REPORT: object(),
        SCRIPT_SOURCE_FINGERPRINT: "old-script-fingerprint",
        SCRIPT_LAST_EXPORT: object(),
        "qa_script_export_history": ("previous export record",),
    })

    perform_review_action(state, service, item_id=item.review_item_id, action="approve")

    assert state[AUTOMATION_READINESS_RESULT] is None
    assert state[AUTOMATION_PLANNING_RESULT] is None
    assert state[AUTOMATION_SOURCE_FINGERPRINT] is None
    assert state[AUTOMATION_MAPPINGS] == {}
    assert state[AUTOMATION_ASSESSED_ENVIRONMENT] is None
    assert state[SCRIPT_GENERATION_RESULT] is None
    assert state[SCRIPT_VALIDATION_REPORT] is None
    assert state[SCRIPT_SOURCE_FINGERPRINT] is None
    assert state[SCRIPT_LAST_EXPORT] is None
    assert state["qa_script_export_history"] == ("previous export record",)
    assert state[REVIEW_QUEUE_ITEMS][0].status is ReviewStatus.APPROVED
