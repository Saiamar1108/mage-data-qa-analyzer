"""Offline tests for deterministic, approval-gated automation readiness."""

from copy import deepcopy
from dataclasses import replace

import pytest

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.automation import (
    AutomationReadinessContext,
    AutomationReadinessStatus,
    EligibilityStatus,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
    assess_automation_readiness,
)
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.standardized_case import StandardizedFieldStatus
from tests.test_analysis_engine import make_case


def _standardized_case(
    row: int = 2,
    *,
    test_case_id: str | None = "TC-1",
    title: str | None = "Sign in with valid credentials",
    steps: str | None = "1. Open sign-in page\n2. Enter username\n3. Select Sign in",
    expected: str | None = "The home page is displayed",
    preconditions: str | None = "A registered account is available",
):
    case = make_case(
        row, title, steps=steps, expected=expected,
        include_steps_column=True, include_expected_column=True,
    )
    case = replace(
        case,
        test_case_id=test_case_id,
        original_data={
            "Test Case ID": test_case_id,
            "Test Scenario": title,
            "Test Steps": steps,
            "Expected Result": expected,
            "Preconditions": preconditions,
        },
    )
    return standardize_test_case(case)


def _context(case, *, url="https://qa.example.invalid", url_verified=True,
             test_data_required=False, test_data_available=None, overrides=None):
    lines = tuple(line for line in (case.test_steps or "").splitlines() if line.strip())
    actions = (ReadinessAction.NAVIGATE, ReadinessAction.FILL, ReadinessAction.CLICK)
    evidence = []
    for index, source_step in enumerate(lines, start=1):
        action = actions[min(index - 1, len(actions) - 1)]
        evidence.append(StepReadinessEvidence(
            step_number=index,
            source_step=source_step,
            action=action,
            locator_name=None if action is ReadinessAction.NAVIGATE else f"locator_{index}",
            locator_verified=None if action is ReadinessAction.NAVIGATE else True,
        ))
    if overrides:
        evidence = list(overrides(evidence))
    return AutomationReadinessContext(
        base_url=url,
        base_url_verified=url_verified,
        test_data_required=test_data_required,
        test_data_available=test_data_available,
        step_evidence=tuple(evidence),
    )


def _approved_queue(tmp_path, cases):
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    items = [service.add_standardized_case(case) for case in cases]
    for item in items:
        service.approve(item.review_item_id, reviewer="qa-reviewer")
    return service, items


def _assess(tmp_path, case, context):
    service, _items = _approved_queue(tmp_path, [case])
    return assess_automation_readiness([case], service, contexts={
        SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number): context,
    })


def test_ready_case_requires_approved_record_and_verified_evidence(tmp_path):
    case = _standardized_case()
    result = _assess(tmp_path, case, _context(case))
    assessment = result.assessments[0]

    assert assessment.status is AutomationReadinessStatus.READY
    assert assessment.is_fully_ready
    assert assessment.source_reference.key == (case.source_filename, case.worksheet_name, case.excel_row_number)
    assert assessment.assessed_step_count == assessment.mapped_step_count == 3
    assert assessment.blockers == ()


def test_complete_case_without_automation_configuration_needs_configuration(tmp_path):
    case = _standardized_case()
    result = _assess(tmp_path, case, AutomationReadinessContext(configuration_available=False))
    assessment = result.assessments[0]

    assert assessment.status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert any(item.code == "automation_configuration_missing" for item in assessment.blockers)


def test_missing_source_information_without_configuration_still_needs_manual_review(tmp_path):
    case = _standardized_case(preconditions=None)
    result = _assess(tmp_path, case, AutomationReadinessContext(configuration_available=False))

    assert result.assessments[0].status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW


def test_partial_readiness_for_explicit_manual_step(tmp_path):
    case = _standardized_case()

    def mark_manual(evidence):
        evidence[1] = replace(evidence[1], manual_only=True, explanation="A reviewer marked this step manual.")
        return evidence

    result = _assess(tmp_path, case, _context(case, overrides=mark_manual))
    assessment = result.assessments[0]
    assert assessment.status is AutomationReadinessStatus.PARTIALLY_READY
    assert assessment.manual_step_count == 1
    assert any(item.code == "manual_step" for item in assessment.blockers)


def test_missing_url_and_missing_or_unverified_locators_need_configuration(tmp_path):
    case = _standardized_case()
    missing_url = _assess(tmp_path / "url", case, _context(case, url=None))
    assert missing_url.assessments[0].status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert "base_url_missing_or_invalid" in {item.code for item in missing_url.assessments[0].blockers}

    unverified_url = _assess(tmp_path / "url_unverified", case, _context(case, url_verified=False))
    assert unverified_url.assessments[0].status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert "base_url_unverified" in {item.code for item in unverified_url.assessments[0].blockers}

    def remove_locator(evidence):
        evidence[1] = replace(evidence[1], locator_name=None)
        return evidence

    missing_locator = _assess(tmp_path / "locator", case, _context(case, overrides=remove_locator))
    assert missing_locator.assessments[0].status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert "locator_missing" in {item.code for item in missing_locator.assessments[0].blockers}

    def unverify_locator(evidence):
        evidence[1] = replace(evidence[1], locator_verified=False)
        return evidence

    unverified = _assess(tmp_path / "unverified", case, _context(case, overrides=unverify_locator))
    assert unverified.assessments[0].status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert "locator_unverified" in {item.code for item in unverified.assessments[0].blockers}


def test_not_suitable_requires_explicit_suitability_evidence(tmp_path):
    case = _standardized_case()
    context = replace(_context(case), not_suitable_reason="Requires physical inspection of a device.")
    assessment = _assess(tmp_path, case, context).assessments[0]

    assert assessment.status is AutomationReadinessStatus.NOT_SUITABLE
    assert assessment.blockers[0].code == "explicitly_not_suitable"
    assert "physical inspection" not in assessment.blockers[0].explanation
    assert "physical inspection" not in repr(assessment.findings)


def test_ambiguous_actions_require_manual_review(tmp_path):
    case = _standardized_case()

    def mark_ambiguous(evidence):
        evidence[1] = replace(evidence[1], ambiguous=True, explanation="Target is unclear in the source step.")
        return evidence

    assessment = _assess(tmp_path, case, _context(case, overrides=mark_ambiguous)).assessments[0]
    assert assessment.status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    assert any(item.code == "ambiguous_action" for item in assessment.blockers)


@pytest.mark.parametrize(
    ("changes", "expected_code"),
    [
        ({"steps": None}, "missing_steps"),
        ({"expected": None}, "missing_expected_result"),
    ],
)
def test_missing_steps_and_expected_results_require_manual_review(tmp_path, changes, expected_code):
    case = _standardized_case(**changes)
    result = _assess(tmp_path, case, _context(case))
    assessment = result.assessments[0]
    assert assessment.status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    assert expected_code in {item.code for item in assessment.blockers}


def test_missing_preconditions_are_reported_but_not_marked_unsuitable(tmp_path):
    case = _standardized_case(preconditions=None)
    assessment = _assess(tmp_path, case, _context(case)).assessments[0]

    assert assessment.status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    assert assessment.status is not AutomationReadinessStatus.NOT_SUITABLE
    assert any(item.code == "preconditions_unconfirmed" for item in assessment.blockers)
    assert "does not make the case inherently unsuitable" in assessment.blockers[0].explanation


def test_explicitly_not_applicable_preconditions_do_not_block(tmp_path):
    case = _standardized_case(preconditions="N/A")
    assessment = _assess(tmp_path, case, _context(case)).assessments[0]
    assert case.status_for("preconditions") is StandardizedFieldStatus.NOT_APPLICABLE
    assert assessment.status is AutomationReadinessStatus.READY
    assert any(item.code == "preconditions_not_applicable" for item in assessment.findings)


def test_missing_test_data_is_configuration_blocker_and_unknown_needs_review(tmp_path):
    case = _standardized_case()
    missing = _assess(tmp_path / "missing", case, _context(
        case, test_data_required=True, test_data_available=False,
    )).assessments[0]
    assert missing.status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert "test_data_unavailable" in {item.code for item in missing.blockers}

    unknown = _assess(tmp_path / "unknown", case, _context(
        case, test_data_required=None, test_data_available=None,
    )).assessments[0]
    assert unknown.status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    assert "test_data_requirement_unknown" in {item.code for item in unknown.blockers}

    not_required = _assess(tmp_path / "not_required", case, _context(
        case, test_data_required=False, test_data_available=False,
    )).assessments[0]
    assert not_required.status is AutomationReadinessStatus.READY
    assert "test_data_not_required" in {item.code for item in not_required.findings}


def test_missing_approval_and_rejected_cases_are_not_assessed(tmp_path):
    pending_case = _standardized_case(row=2)
    rejected_case = _standardized_case(row=3)
    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    pending = service.add_standardized_case(pending_case)
    rejected = service.add_standardized_case(rejected_case)
    service.reject(rejected.review_item_id, "Source needs correction.", reviewer="qa-reviewer")

    result = assess_automation_readiness([pending_case, rejected_case], service)

    assert result.assessments == ()
    assert len(result.ineligible_cases) == 2
    assert {item.status for item in result.ineligible_cases} == {EligibilityStatus.NOT_APPROVED}
    assert {item.test_case_id for item in result.ineligible_cases} == {"TC-1"}
    assert service.store.get(pending.review_item_id).status is ReviewStatus.PENDING_REVIEW
    assert service.store.get(rejected.review_item_id).status is ReviewStatus.REJECTED


def test_duplicate_and_missing_case_ids_use_row_identity(tmp_path):
    first = _standardized_case(row=2, test_case_id="DUP")
    second = _standardized_case(row=3, test_case_id="DUP")
    no_id = _standardized_case(row=4, test_case_id=None)
    service, _items = _approved_queue(tmp_path, [first, second, no_id])
    contexts = {SourceIdentity(item.source_filename, item.worksheet_name, item.excel_row_number): _context(item)
                for item in (first, second, no_id)}

    result = assess_automation_readiness([first, second, no_id], service, contexts=contexts)

    assert len(result.assessments) == 3
    assert [item.source_reference.original_row_number for item in result.assessments] == [2, 3, 4]
    assert result.assessments[-1].source_reference.original_test_case_id is None
    assert len({item.source_reference.key for item in result.assessments}) == 3


def test_duplicate_standardized_source_identity_is_excluded(tmp_path):
    case = _standardized_case(row=2)
    duplicate = replace(case, title="Different version", original_scenario="Different version")
    service, _items = _approved_queue(tmp_path, [case])

    result = assess_automation_readiness([case, duplicate], service)

    assert result.assessments == ()
    assert len(result.ineligible_cases) == 2
    assert all(item.status is EligibilityStatus.DUPLICATE_SOURCE_IDENTITY for item in result.ineligible_cases)


def test_changed_standardized_case_does_not_match_approved_snapshot(tmp_path):
    case = _standardized_case()
    changed = replace(case, title="Changed after approval")
    service, _items = _approved_queue(tmp_path, [case])

    result = assess_automation_readiness([changed], service)

    assert result.assessments == ()
    assert result.ineligible_cases[0].status is EligibilityStatus.SNAPSHOT_MISMATCH


def test_changed_precondition_field_status_cannot_bypass_approved_snapshot(tmp_path):
    case = _standardized_case(preconditions=None)
    changed_statuses = tuple(
        (name, StandardizedFieldStatus.NOT_APPLICABLE if name == "preconditions" else status)
        for name, status in case.field_statuses
    )
    changed = replace(case, field_statuses=changed_statuses)
    service, _items = _approved_queue(tmp_path, [case])

    result = assess_automation_readiness([changed], service)

    assert result.assessments == ()
    assert result.ineligible_cases[0].status is EligibilityStatus.SNAPSHOT_MISMATCH


def test_assessment_preserves_source_and_review_records(tmp_path):
    case = _standardized_case()
    before_values = deepcopy(case.original_values)
    before_data = deepcopy(case.original_data)
    service, items = _approved_queue(tmp_path, [case])
    before_status = service.store.get(items[0].review_item_id).status
    before_events = service.events(items[0].review_item_id)

    assess_automation_readiness([case], service, contexts={
        SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number): _context(case),
    })

    assert case.original_values == before_values
    assert case.original_data == before_data
    assert service.store.get(items[0].review_item_id).status is before_status
    assert service.events(items[0].review_item_id) == before_events
