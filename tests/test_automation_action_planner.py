"""Offline tests for deterministic Phase 6.3 action planning."""

from copy import deepcopy
from dataclasses import replace

from src.qa_analyst.automation import (
    ActionPlanningResult,
    AllowedHost,
    AutomationConfiguration,
    BrowserType,
    EnvironmentProfile,
    LocatorDefinition,
    LocatorStrategy,
    PageDefinition,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
    VerificationMetadata,
    VerificationStatus,
    plan_automation_actions,
)
from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.automation.models import EligibilityStatus, AutomationReadinessStatus
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_case
from tests.test_analysis_engine import make_case


VERIFIED = VerificationMetadata("synthetic-reviewer", "2026-12-02T10:00:00Z")
BASE_URL = "https://saucedemo.synthetic.test"


def _case(row: int = 2, *, test_case_id: str | None = "SYN-1", steps: str | None = None):
    steps = steps or (
        "1. Open the SauceDemo synthetic login page\n"
        "2. Enter the synthetic username\n"
        "3. Click the synthetic login button"
    )
    imported = make_case(
        row,
        "Sign in to the synthetic SauceDemo site with a valid account",
        screen="Login",
        module="SauceDemo Synthetic",
        steps=steps,
        expected="The synthetic products screen is displayed",
        include_steps_column=True,
        include_expected_column=True,
    )
    imported = replace(
        imported,
        test_case_id=test_case_id,
        original_data={
            **imported.original_data,
            "Test Case ID": test_case_id,
            "Preconditions": "No additional setup is required for this synthetic case",
        },
    )
    return standardize_test_case(imported)


def _configuration(*, route: str | None = "/synthetic-login", locator_status=VerificationStatus.VERIFIED):
    profile = EnvironmentProfile(
        "saucedemo-synthetic",
        "Synthetic SauceDemo Test",
        "SYNTHETIC_SAUCEDEMO_BASE_URL",
        (AllowedHost("saucedemo.synthetic.test"),),
        browser=BrowserType.CHROMIUM,
    )
    page = PageDefinition(
        "synthetic-login-page", "Login", profile.environment_id, route,
        VerificationStatus.VERIFIED, VERIFIED,
    )
    locators = (
        LocatorDefinition(
            "synthetic-username-field", page.page_id, profile.environment_id,
            LocatorStrategy.CSS, "[data-testid='synthetic-username']",
            locator_status, VERIFIED if locator_status is VerificationStatus.VERIFIED else None,
        ),
        LocatorDefinition(
            "synthetic-login-button", page.page_id, profile.environment_id,
            LocatorStrategy.ROLE, "button", locator_status,
            VERIFIED if locator_status is VerificationStatus.VERIFIED else None,
            accessible_name="Synthetic Log in",
        ),
    )
    return AutomationConfiguration(1, (profile,), (page,), locators)


def _identity(case):
    return SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)


def _evidence(case, *, username_locator="synthetic-username-field", button_locator="synthetic-login-button"):
    lines = tuple(line for line in (case.test_steps or "").splitlines() if line.strip())
    return (
        StepReadinessEvidence(1, lines[0], ReadinessAction.NAVIGATE),
        StepReadinessEvidence(2, lines[1], ReadinessAction.FILL, locator_name=username_locator),
        StepReadinessEvidence(3, lines[2], ReadinessAction.CLICK, locator_name=button_locator),
    )


def _approved_queue(tmp_path, cases):
    queue = ReviewQueueService(ReviewStore(tmp_path / "review.sqlite"))
    items = [queue.add_standardized_case(case) for case in cases]
    for item in items:
        queue.approve(item.review_item_id, reviewer="synthetic-reviewer")
    return queue, items


def _plan(tmp_path, cases, queue, config=None, *, page_mapping=None, evidence_mapping=None):
    identities = [_identity(case) for case in cases]
    return plan_automation_actions(
        cases,
        queue,
        config or _configuration(),
        environment_id="saucedemo-synthetic",
        page_id_by_source=page_mapping if page_mapping is not None else {
            identity: "synthetic-login-page" for identity in identities
        },
        step_evidence_by_source=evidence_mapping if evidence_mapping is not None else {
            identity: _evidence(case) for identity, case in zip(identities, cases)
        },
        test_data_required_by_source={identity: False for identity in identities},
        environ={"SYNTHETIC_SAUCEDEMO_BASE_URL": BASE_URL},
    )


def test_ready_approved_synthetic_case_produces_ordered_non_executable_plan(tmp_path):
    case = _case()
    source_before = (deepcopy(case.original_data), deepcopy(case.original_values))
    queue, items = _approved_queue(tmp_path, [case])
    review_events_before = queue.events(items[0].review_item_id)

    result = _plan(tmp_path, [case], queue)

    assert isinstance(result, ActionPlanningResult)
    assert len(result.plans) == 1
    plan = result.plans[0]
    assert plan.source_identity == _identity(case)
    assert plan.source_reference.key == case.traceability
    assert plan.review_item_id == items[0].review_item_id
    assert plan.approved_snapshot_hash == items[0].content_hash
    assert plan.approval_event_id == queue.events(items[0].review_item_id)[-1].event_id
    assert len(plan.configuration_fingerprint) == 64
    assert plan.environment_id == "saucedemo-synthetic"
    assert [item.action for item in plan.actions] == [
        ReadinessAction.NAVIGATE, ReadinessAction.FILL, ReadinessAction.CLICK,
    ]
    assert [item.step_number for item in plan.actions] == [1, 2, 3]
    assert plan.actions[0].route_reference == "/synthetic-login"
    assert [item.locator_id for item in plan.actions] == [
        None, "synthetic-username-field", "synthetic-login-button",
    ]
    assert plan.execution_enabled is False
    assert "data-testid" not in repr(plan)
    assert BASE_URL not in repr(plan)
    assert source_before == (case.original_data, case.original_values)
    assert queue.store.get(items[0].review_item_id).status is ReviewStatus.APPROVED
    assert queue.events(items[0].review_item_id) == review_events_before


def test_pending_and_rejected_cases_are_never_planned(tmp_path):
    pending, rejected = _case(2, test_case_id="DUP"), _case(3, test_case_id="DUP")
    queue = ReviewQueueService(ReviewStore(tmp_path / "review.sqlite"))
    pending_item = queue.add_standardized_case(pending)
    rejected_item = queue.add_standardized_case(rejected)
    queue.reject(rejected_item.review_item_id, "Synthetic rejection", reviewer="synthetic-reviewer")

    result = _plan(tmp_path, [pending, rejected], queue, page_mapping={}, evidence_mapping={})

    assert result.plans == ()
    assert len(result.exclusions) == 2
    assert all(item.eligibility_status is EligibilityStatus.NOT_APPROVED for item in result.exclusions)
    assert queue.store.get(pending_item.review_item_id).status is ReviewStatus.PENDING_REVIEW
    assert queue.store.get(rejected_item.review_item_id).status is ReviewStatus.REJECTED


def test_ready_classification_is_required_and_incomplete_case_is_excluded(tmp_path):
    case = replace(_case(), test_steps=None)
    queue, _ = _approved_queue(tmp_path, [case])

    result = _plan(
        tmp_path, [case], queue,
        evidence_mapping={_identity(case): ()},
    )

    assert result.plans == ()
    assert result.exclusions[0].readiness_status is AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    assert result.exclusions[0].code == "readiness_not_ready"


def test_missing_or_unverified_locator_blocks_whole_plan(tmp_path):
    case = _case()
    queue, _ = _approved_queue(tmp_path, [case])
    evidence = _evidence(case, username_locator="unregistered-locator")

    result = _plan(
        tmp_path, [case], queue, evidence_mapping={_identity(case): evidence},
    )

    assert result.plans == ()
    assert result.exclusions[0].readiness_status is AutomationReadinessStatus.NEEDS_CONFIGURATION

    unverified_result = _plan(
        tmp_path, [case], queue,
        config=_configuration(locator_status=VerificationStatus.UNVERIFIED),
    )
    assert unverified_result.plans == ()
    assert unverified_result.exclusions[0].readiness_status is AutomationReadinessStatus.NEEDS_CONFIGURATION


def test_navigation_requires_a_configured_route_and_never_infers_one(tmp_path):
    case = _case()
    queue, _ = _approved_queue(tmp_path, [case])

    result = _plan(tmp_path, [case], queue, config=_configuration(route=None))

    assert result.plans == ()
    assert result.exclusions[0].code == "navigation_route_missing"
    assert "route" in result.exclusions[0].explanation.casefold()


def test_missing_page_mapping_is_reported_for_approved_case(tmp_path):
    case = _case()
    queue, _ = _approved_queue(tmp_path, [case])

    result = _plan(tmp_path, [case], queue, page_mapping={})

    assert result.plans == ()
    assert result.exclusions[0].code == "page_mapping_missing"


def test_duplicate_and_missing_case_ids_remain_distinct_by_source_row(tmp_path):
    first = _case(2, test_case_id="DUP")
    second = _case(3, test_case_id="DUP")
    no_id = _case(4, test_case_id=None)
    queue, _ = _approved_queue(tmp_path, [first, second, no_id])

    result = _plan(tmp_path, [first, second, no_id], queue)

    assert len(result.plans) == 3
    assert [plan.source_identity.excel_row_number for plan in result.plans] == [2, 3, 4]
    assert len({plan.source_identity for plan in result.plans}) == 3
    assert result.plans[-1].source_reference.original_test_case_id is None


def test_duplicate_source_row_identity_is_excluded(tmp_path):
    case = _case()
    duplicate = replace(case)
    queue, _ = _approved_queue(tmp_path, [case])

    result = _plan(tmp_path, [case, duplicate], queue)

    assert result.plans == ()
    assert len(result.exclusions) == 2
    assert all(item.eligibility_status is EligibilityStatus.DUPLICATE_SOURCE_IDENTITY
               for item in result.exclusions)


def test_all_action_sources_are_preserved_and_no_actions_are_inferred(tmp_path):
    case = _case()
    queue, _ = _approved_queue(tmp_path, [case])

    plan = _plan(tmp_path, [case], queue).plans[0]

    assert [item.source_step for item in plan.actions] == list(case.test_steps.splitlines())
    assert len(plan.actions) == len(case.test_steps.splitlines())
