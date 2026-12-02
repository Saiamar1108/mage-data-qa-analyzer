"""Offline automation readiness assessment for centrally approved cases."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
import re
from urllib.parse import urlsplit

from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory, UnifiedReviewItem
from src.qa_analyst.models.standardized_case import (
    StandardizedFieldStatus,
    StandardizedTestCase,
)
from src.qa_analyst.automation.models import (
    AutomationReadinessAssessment,
    AutomationReadinessContext,
    AutomationReadinessResult,
    AutomationReadinessStatus,
    EligibilityStatus,
    IneligibleCase,
    ReadinessAction,
    ReadinessFinding,
    ReadinessFindingKind,
    SourceIdentity,
    StepReadinessEvidence,
)


_ACTION_REQUIRING_LOCATOR = frozenset({
    ReadinessAction.CLICK,
    ReadinessAction.FILL,
    ReadinessAction.CHECK,
    ReadinessAction.UNCHECK,
    ReadinessAction.SELECT,
    ReadinessAction.ASSERT_VISIBLE,
    ReadinessAction.ASSERT_TEXT,
    ReadinessAction.ASSERT_VALUE,
})
_STEP_PREFIX = re.compile(r"^\s*(?:(?:step\s*)?\d+\s*[.):\-]|[-*•])\s*", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


def source_identity(case: StandardizedTestCase) -> SourceIdentity:
    """Return the row-based identity used to join review and source records."""
    return SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)


def _normalized_step(value: str) -> str:
    return _WHITESPACE.sub(" ", _STEP_PREFIX.sub("", value).strip()).casefold()


def _steps(value: str | None) -> tuple[str, ...]:
    if value is None or not value.strip():
        return ()
    lines = tuple(line.strip() for line in value.splitlines() if line.strip())
    return lines or (value.strip(),)


def _has_value(value: str | None) -> bool:
    return value is not None and bool(value.strip())


def _valid_http_url(value: str | None) -> bool:
    if not _has_value(value):
        return False
    try:
        parsed = urlsplit(value.strip())
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.netloc)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() or ord(character) < 32 for character in value)
        )
    except ValueError:
        return False


def _snapshot_matches(item: UnifiedReviewItem, case: StandardizedTestCase) -> bool:
    """Ensure the supplied standardized record matches the immutable approved snapshot."""
    try:
        snapshot = item.content
    except (TypeError, ValueError):
        return False
    if not isinstance(snapshot, dict):
        return False
    fields = (
        "test_case_id", "module", "screen_name", "title", "preconditions",
        "test_steps", "expected_result", "priority", "source_filename",
        "worksheet_name", "excel_row_number",
    )
    expected_field_statuses = [[name, status.value] for name, status in case.field_statuses]
    return (
        all(snapshot.get(name) == getattr(case, name) for name in fields)
        and snapshot.get("field_statuses") == expected_field_statuses
        and snapshot.get("original_test_case_id") == case.original_test_case_id
        and snapshot.get("original_scenario") == case.original_scenario
        and snapshot.get("source_validation_status") == case.source_validation_status.value
        and snapshot.get("source_validation_issues") == list(case.source_validation_issues)
    )


def _ineligible(
    case: StandardizedTestCase,
    status: EligibilityStatus,
    explanation: str,
) -> IneligibleCase:
    return IneligibleCase(source_identity(case), case.test_case_id, status, explanation)


def _case_readiness(
    case: StandardizedTestCase,
    context: AutomationReadinessContext,
) -> AutomationReadinessAssessment:
    findings: list[ReadinessFinding] = []
    steps = _steps(case.test_steps)
    evidence_by_step: dict[int, StepReadinessEvidence] = {}
    duplicate_evidence_steps: set[int] = set()
    for evidence in context.step_evidence:
        if evidence.step_number in evidence_by_step:
            duplicate_evidence_steps.add(evidence.step_number)
        else:
            evidence_by_step[evidence.step_number] = evidence

    def add_blocker(code: str, explanation: str, *, field_name: str | None = None,
                    step_number: int | None = None, evidence: tuple[str, ...] = ()) -> None:
        findings.append(ReadinessFinding(
            code, ReadinessFindingKind.BLOCKER, explanation, field_name, step_number, evidence,
        ))

    def add_information(code: str, explanation: str, *, field_name: str | None = None,
                        evidence: tuple[str, ...] = ()) -> None:
        findings.append(ReadinessFinding(
            code, ReadinessFindingKind.INFORMATION, explanation, field_name, None, evidence,
        ))

    explicitly_not_suitable = bool(context.not_suitable_reason and context.not_suitable_reason.strip())
    if not context.configuration_available:
        add_blocker(
            "automation_configuration_missing",
            "No automation configuration was supplied; verified environment, application URL, pages, locators, and test-data references are unavailable.",
            field_name="configuration",
        )
    if explicitly_not_suitable:
        add_blocker(
            "explicitly_not_suitable",
            "An explicit suitability review marked this case as not suitable for UI automation.",
        )
    if not _has_value(case.title):
        add_blocker("missing_scenario", "A scenario title is missing, so the generated test cannot be named or reviewed reliably.",
                    field_name="title")

    if not steps:
        add_blocker("missing_steps", "Test steps are missing; no workflow will be inferred.", field_name="test_steps")

    if not _has_value(case.expected_result):
        add_blocker("missing_expected_result", "Expected results are missing; assertions cannot be grounded in the source case.",
                    field_name="expected_result")

    precondition_status = case.status_for("preconditions")
    if precondition_status is StandardizedFieldStatus.NOT_APPLICABLE:
        add_information("preconditions_not_applicable", "The source explicitly marks preconditions as not applicable.",
                        field_name="preconditions", evidence=("Not Applicable",))
    elif precondition_status in {StandardizedFieldStatus.MISSING, StandardizedFieldStatus.NOT_PROVIDED,
                                  StandardizedFieldStatus.AMBIGUOUS} or not _has_value(case.preconditions):
        add_blocker(
            "preconditions_unconfirmed",
            "Preconditions are missing, absent from the source, or ambiguous. Confirm whether setup is required; "
            "this does not make the case inherently unsuitable for automation.",
            field_name="preconditions",
        )

    url_valid = _valid_http_url(context.base_url)
    if not url_valid:
        add_blocker("base_url_missing_or_invalid", "A verified HTTP(S) application URL was not supplied; no URL is inferred.",
                    field_name="base_url")
    elif not context.base_url_verified:
        add_blocker("base_url_unverified", "The supplied application URL has not been marked as verified.",
                    field_name="base_url")

    if context.test_data_required is None:
        add_blocker("test_data_requirement_unknown", "It has not been confirmed whether this case requires test data.",
                    field_name="test_data")
    elif context.test_data_required and context.test_data_available is not True:
        add_blocker("test_data_unavailable", "The case requires test data, but its availability has not been confirmed.",
                    field_name="test_data")
    elif context.test_data_required and context.test_data_available is True:
        add_information("test_data_available", "Required test data availability was explicitly confirmed.",
                        field_name="test_data")
    elif context.test_data_required is False:
        add_information("test_data_not_required", "The supplied context explicitly states that test data is not required.",
                        field_name="test_data")

    mapped_steps = 0
    manual_steps = 0
    unresolved_steps = 0
    for index, source_step in enumerate(steps, start=1):
        evidence = evidence_by_step.get(index)
        if index in duplicate_evidence_steps:
            add_blocker("duplicate_step_evidence", "More than one readiness mapping was supplied for this source step.",
                        field_name="test_steps", step_number=index)
            unresolved_steps += 1
            continue
        if evidence is None:
            add_blocker("step_mapping_missing", "No reviewed action mapping was supplied for this step; its workflow will not be inferred.",
                        field_name="test_steps", step_number=index)
            unresolved_steps += 1
            continue
        if _normalized_step(evidence.source_step) != _normalized_step(source_step):
            add_blocker("step_evidence_mismatch", "The supplied mapping does not match this source step.",
                        field_name="test_steps", step_number=index)
            unresolved_steps += 1
            continue
        if evidence.ambiguous:
            add_blocker("ambiguous_action", "The source step has an ambiguous or unclassified action and requires manual review.",
                        field_name="test_steps", step_number=index)
            unresolved_steps += 1
            continue
        if evidence.manual_only:
            manual_steps += 1
            add_blocker("manual_step", "This source step is explicitly marked for manual execution.",
                        field_name="test_steps", step_number=index)
            continue
        if evidence.action is None:
            add_blocker("ambiguous_action", "The source step has no reviewed action classification and requires manual review.",
                        field_name="test_steps", step_number=index)
            unresolved_steps += 1
            continue
        if evidence.action in _ACTION_REQUIRING_LOCATOR:
            if not _has_value(evidence.locator_name):
                add_blocker("locator_missing", "This action requires a named verified locator, but none was supplied.",
                            field_name="locator", step_number=index)
                unresolved_steps += 1
                continue
            if evidence.locator_verified is not True:
                add_blocker("locator_unverified", "The supplied locator is not confirmed as verified.",
                            field_name="locator", step_number=index)
                unresolved_steps += 1
                continue
        mapped_steps += 1

    # Evidence attached to nonexistent source lines is never silently ignored.
    for number, evidence in sorted(evidence_by_step.items()):
        if number < 1 or number > len(steps):
            add_blocker("step_evidence_out_of_range", "Readiness evidence refers to a step that does not exist in the source case.",
                        field_name="test_steps", step_number=number)
            unresolved_steps += 1

    blocking_codes = {item.code for item in findings if item.kind is ReadinessFindingKind.BLOCKER}
    source_information_codes = {
        "missing_scenario", "missing_steps", "missing_expected_result", "preconditions_unconfirmed",
    }
    if explicitly_not_suitable:
        status = AutomationReadinessStatus.NOT_SUITABLE
    elif not context.configuration_available and not blocking_codes.intersection(source_information_codes):
        status = AutomationReadinessStatus.NEEDS_CONFIGURATION
    elif manual_steps and mapped_steps and not unresolved_steps and not blocking_codes.intersection({
        "missing_scenario", "missing_steps", "missing_expected_result", "preconditions_unconfirmed",
        "base_url_missing_or_invalid", "base_url_unverified", "test_data_requirement_unknown",
        "test_data_unavailable",
    }):
        status = AutomationReadinessStatus.PARTIALLY_READY
    elif manual_steps and not mapped_steps:
        status = AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    elif blocking_codes.intersection({"missing_scenario", "missing_steps", "missing_expected_result",
                                      "preconditions_unconfirmed", "ambiguous_action", "step_mapping_missing",
                                      "step_evidence_mismatch", "duplicate_step_evidence",
                                      "step_evidence_out_of_range", "test_data_requirement_unknown"}):
        status = AutomationReadinessStatus.NEEDS_MANUAL_REVIEW
    elif blocking_codes:
        status = AutomationReadinessStatus.NEEDS_CONFIGURATION
    else:
        status = AutomationReadinessStatus.READY

    reference = CaseReference(
        case.source_filename,
        case.worksheet_name,
        case.excel_row_number,
        str(case.original_test_case_id) if case.original_test_case_id is not None else None,
        str(case.original_scenario) if case.original_scenario is not None else None,
    )
    return AutomationReadinessAssessment(reference, status, tuple(findings), len(steps), mapped_steps, manual_steps)


def assess_automation_readiness(
    standardized_cases: Iterable[StandardizedTestCase],
    review_queue: ReviewQueueService,
    *,
    contexts: Mapping[SourceIdentity, AutomationReadinessContext] | None = None,
) -> AutomationReadinessResult:
    """Assess only approved standardized cases, joined by source row identity.

    Review records and standardized cases are read-only inputs. The method does
    not transition review state, call Gemini, or change source content.
    """
    cases = tuple(standardized_cases)
    all_review_items = review_queue.list_queue(category=ReviewCategory.STANDARDIZED_CASE)
    items_by_identity: dict[SourceIdentity, list[UnifiedReviewItem]] = defaultdict(list)
    invalid_items: list[UnifiedReviewItem] = []
    for item in all_review_items:
        if len(item.source_references) != 1:
            invalid_items.append(item)
            continue
        reference = item.source_references[0]
        identity = SourceIdentity(reference.source_filename, reference.worksheet_name, reference.original_row_number)
        if not identity.source_filename.strip() or not identity.worksheet_name.strip() or identity.excel_row_number < 1:
            invalid_items.append(item)
            continue
        items_by_identity[identity].append(item)

    cases_by_identity: dict[SourceIdentity, list[StandardizedTestCase]] = defaultdict(list)
    for case in cases:
        cases_by_identity[source_identity(case)].append(case)

    assessments: list[AutomationReadinessAssessment] = []
    ineligible: list[IneligibleCase] = []
    for item in invalid_items:
        reference = item.source_references[0] if item.source_references else None
        identity = SourceIdentity(
            reference.source_filename if reference else "",
            reference.worksheet_name if reference else "",
            reference.original_row_number if reference else 0,
        )
        ineligible.append(IneligibleCase(identity, reference.original_test_case_id if reference else None,
                                         EligibilityStatus.INVALID_REFERENCE,
                                         "The central review record does not contain exactly one valid source-row reference."))

    for identity, matching_cases in cases_by_identity.items():
        if len(matching_cases) != 1:
            for case in matching_cases:
                ineligible.append(_ineligible(
                    case, EligibilityStatus.DUPLICATE_SOURCE_IDENTITY,
                    "Multiple standardized records share the same filename, worksheet, and Excel row; the source identity is ambiguous.",
                ))
            continue
        case = matching_cases[0]
        review_items = items_by_identity.get(identity, [])
        if len(review_items) != 1:
            status = EligibilityStatus.SOURCE_MISSING if not review_items else EligibilityStatus.DUPLICATE_SOURCE_IDENTITY
            explanation = (
                "No central standardized-case review record exists for this source row."
                if not review_items else
                "Multiple central review records refer to this same source row; approval cannot be resolved safely."
            )
            ineligible.append(_ineligible(case, status, explanation))
            continue
        item = review_items[0]
        if item.status is not ReviewStatus.APPROVED:
            ineligible.append(_ineligible(
                case, EligibilityStatus.NOT_APPROVED,
                f"The central standardized-case status is {item.status.value}; only Approved cases are eligible.",
            ))
            continue
        if not _snapshot_matches(item, case):
            ineligible.append(_ineligible(
                case, EligibilityStatus.SNAPSHOT_MISMATCH,
                "The provided standardized record differs from the immutable centrally approved snapshot.",
            ))
            continue
        selected_context = (contexts or {}).get(identity, AutomationReadinessContext())
        assessments.append(_case_readiness(case, selected_context))

    # A valid approved queue item without a supplied standardized source record
    # is reported rather than silently dropped.
    supplied_identities = set(cases_by_identity)
    for identity, review_items in items_by_identity.items():
        if identity not in supplied_identities:
            for item in review_items:
                ineligible.append(IneligibleCase(
                    identity,
                    item.source_references[0].original_test_case_id,
                    EligibilityStatus.SOURCE_MISSING,
                    "The approved central review item has no matching standardized case in the assessment input.",
                ))

    assessments.sort(key=lambda item: item.source_reference.key)
    ineligible.sort(key=lambda item: (item.source_identity, item.status.value, item.test_case_id or ""))
    return AutomationReadinessResult(tuple(assessments), tuple(ineligible))
