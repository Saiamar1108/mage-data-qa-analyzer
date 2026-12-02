"""Approval and configuration provenance checks for automation artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import sqlite3
from typing import Any

from src.qa_analyst.ai.review_store import ReviewStateError, ReviewStatus
from src.qa_analyst.automation.configuration_models import (
    ActionDataParameter,
    AutomationConfiguration,
    TestDataReferenceType,
)
from src.qa_analyst.automation.models import ReadinessAction, SourceIdentity
from src.qa_analyst.automation.planning_models import AutomationActionPlan
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory, UnifiedReviewItem


@dataclass(frozen=True)
class ApprovalBinding:
    """Immutable references captured from the current approved queue record."""

    review_item_id: str
    approved_snapshot_hash: str
    approval_event_id: int
    configuration_fingerprint: str


@dataclass(frozen=True)
class ProvenanceIssue:
    """Sanitized failure reason; never contains user-provided values."""

    code: str
    message: str


def configuration_fingerprint(configuration: AutomationConfiguration) -> str:
    """Hash the complete validated registry without exposing its contents."""
    payload = json.dumps(asdict(configuration), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _item_for_identity(
    review_queue: ReviewQueueService,
    identity: SourceIdentity,
) -> UnifiedReviewItem | None:
    matches = [
        item for item in review_queue.list_queue(category=ReviewCategory.STANDARDIZED_CASE)
        if len(item.source_references) == 1
        and item.source_references[0].key == (
            identity.source_filename, identity.worksheet_name, identity.excel_row_number,
        )
    ]
    return matches[0] if len(matches) == 1 else None


def approved_standardized_items_by_identity(
    review_queue: ReviewQueueService,
) -> dict[SourceIdentity, UnifiedReviewItem]:
    """Index standardized queue rows once, omitting ambiguous row identities."""
    grouped: dict[SourceIdentity, list[UnifiedReviewItem]] = {}
    for item in review_queue.list_queue(category=ReviewCategory.STANDARDIZED_CASE):
        if len(item.source_references) != 1:
            continue
        source = item.source_references[0]
        identity = SourceIdentity(source.source_filename, source.worksheet_name, source.original_row_number)
        grouped.setdefault(identity, []).append(item)
    return {identity: items[0] for identity, items in grouped.items() if len(items) == 1}


def _latest_approval_event_id(review_queue: ReviewQueueService, review_item_id: str) -> int | None:
    transitions = [
        event for event in review_queue.events(review_item_id)
        if event.event_type == "status_changed" and event.to_status is ReviewStatus.APPROVED
    ]
    return transitions[-1].event_id if transitions else None


def capture_approval_binding(
    review_queue: ReviewQueueService,
    identity: SourceIdentity,
    configuration: AutomationConfiguration,
    *,
    review_item: UnifiedReviewItem | None = None,
) -> ApprovalBinding | None:
    """Capture a binding only when a current, row-matched approval exists."""
    item = review_item or _item_for_identity(review_queue, identity)
    if item is not None and (len(item.source_references) != 1 or item.source_references[0].key != (
        identity.source_filename, identity.worksheet_name, identity.excel_row_number,
    )):
        return None
    if item is None or item.status is not ReviewStatus.APPROVED:
        return None
    event_id = _latest_approval_event_id(review_queue, item.review_item_id)
    if event_id is None:
        return None
    # Re-read to ensure that a revocation observed between list and event reads
    # cannot be captured as an approved binding.
    try:
        current = review_queue.store.get(item.review_item_id)
        current_event_id = _latest_approval_event_id(review_queue, item.review_item_id)
    except (ReviewStateError, OSError, sqlite3.Error):
        return None
    if (current.finding_type != ReviewCategory.STANDARDIZED_CASE.value
            or current.status is not ReviewStatus.APPROVED
            or current.content_hash != item.content_hash
            or current.source_references != tuple({
                "source_filename": ref.source_filename,
                "worksheet_name": ref.worksheet_name,
                "original_row_number": ref.original_row_number,
                "original_test_case_id": ref.original_test_case_id,
                "original_scenario": ref.original_scenario,
            } for ref in item.source_references)
            or current_event_id != event_id):
        return None
    return ApprovalBinding(
        current.finding_id,
        current.content_hash,
        event_id,
        configuration_fingerprint(configuration),
    )


def _validate_plan_provenance(
    plan: AutomationActionPlan,
    review_queue: ReviewQueueService,
    configuration: AutomationConfiguration,
) -> tuple[ProvenanceIssue, ...]:
    """Recheck current review state, immutable source snapshot and registry."""
    issues: list[ProvenanceIssue] = []
    if plan.source_identity != SourceIdentity(*plan.source_reference.key):
        issues.append(ProvenanceIssue(
            "source_identity_mismatch", "Plan source identity does not match its source reference.",
        ))
        return tuple(issues)
    if not plan.review_item_id or not plan.approved_snapshot_hash or not plan.approval_event_id:
        return (ProvenanceIssue(
            "approval_provenance_missing", "Plan is not bound to a central approval record and source snapshot.",
        ),)
    if plan.configuration_fingerprint != configuration_fingerprint(configuration):
        issues.append(ProvenanceIssue(
            "configuration_provenance_changed", "Automation configuration differs from the configuration used during planning.",
        ))

    try:
        item = review_queue.store.get(plan.review_item_id)
    except (ReviewStateError, OSError, sqlite3.Error):
        issues.append(ProvenanceIssue("approval_record_missing", "Bound central approval record is unavailable."))
        return tuple(issues)
    if item.finding_type != ReviewCategory.STANDARDIZED_CASE.value:
        return (ProvenanceIssue("approval_category_mismatch", "Bound record is not a standardized-case approval."),)
    if item.status is not ReviewStatus.APPROVED:
        issues.append(ProvenanceIssue("approval_not_current", "Bound case is no longer centrally Approved."))
    if item.content_hash != plan.approved_snapshot_hash:
        issues.append(ProvenanceIssue("approved_snapshot_stale", "Approved source snapshot no longer matches the plan."))
    if len(item.source_references) != 1 or (
        item.source_references[0].get("source_filename"),
        item.source_references[0].get("worksheet_name"),
        item.source_references[0].get("original_row_number"),
    ) != (
        plan.source_identity.source_filename, plan.source_identity.worksheet_name,
        plan.source_identity.excel_row_number,
    ):
        issues.append(ProvenanceIssue("approval_source_mismatch", "Bound approval record refers to a different source row."))
        return tuple(issues)
    approved_reference = item.source_references[0]
    if (
        approved_reference.get("original_test_case_id") != plan.source_reference.original_test_case_id
        or approved_reference.get("original_scenario") != plan.source_reference.original_scenario
    ):
        issues.append(ProvenanceIssue(
            "approval_reference_mismatch", "Plan source metadata differs from the central approval record.",
        ))

    try:
        current_approval_event = _latest_approval_event_id(review_queue, plan.review_item_id)
    except (ReviewStateError, OSError, sqlite3.Error):
        issues.append(ProvenanceIssue(
            "approval_history_unavailable", "Central approval history could not be verified.",
        ))
        current_approval_event = None
    if item.status is ReviewStatus.APPROVED and current_approval_event != plan.approval_event_id:
        issues.append(ProvenanceIssue("approval_event_stale", "The approval decision changed after this plan was created."))

    snapshot = item.content
    expected_fields: tuple[tuple[str, Any], ...] = (
        ("source_filename", plan.source_identity.source_filename),
        ("worksheet_name", plan.source_identity.worksheet_name),
        ("excel_row_number", plan.source_identity.excel_row_number),
        ("module", plan.module),
        ("screen_name", plan.screen_name),
        ("title", plan.title),
    )
    if any(snapshot.get(name) != value for name, value in expected_fields):
        issues.append(ProvenanceIssue(
            "approved_snapshot_mismatch", "Plan metadata differs from the centrally approved standardized snapshot.",
        ))
    snapshot_case_id = snapshot.get("original_test_case_id")
    snapshot_scenario = snapshot.get("original_scenario")
    if (
        (str(snapshot_case_id) if snapshot_case_id is not None else None)
        != plan.source_reference.original_test_case_id
        or (str(snapshot_scenario) if snapshot_scenario is not None else None)
        != plan.source_reference.original_scenario
    ):
        issues.append(ProvenanceIssue(
            "approved_reference_mismatch", "Plan source metadata differs from the approved standardized snapshot.",
        ))
    raw_steps = snapshot.get("test_steps")
    source_steps = tuple(
        line.strip() for line in raw_steps.splitlines() if line.strip()
    ) if isinstance(raw_steps, str) else ()
    for action in plan.actions:
        step_number = action.step_number
        if (not isinstance(step_number, int) or isinstance(step_number, bool)
                or step_number < 1 or step_number > len(source_steps)):
            issues.append(ProvenanceIssue(
                "approved_step_number_invalid",
                "A planned action refers to a missing or invalid approved source step number.",
            ))
            continue
        if (not isinstance(action.source_step, str) or not action.source_step.strip()
                or action.source_step != source_steps[step_number - 1]):
            issues.append(ProvenanceIssue(
                "approved_step_mismatch",
                "A planned action does not exactly match its approved source step.",
            ))
    data_actions = {
        ReadinessAction.FILL: ActionDataParameter.INPUT_VALUE,
        ReadinessAction.SELECT: ActionDataParameter.SELECT_LABEL,
        ReadinessAction.ASSERT_TEXT: ActionDataParameter.EXPECTED_TEXT,
        ReadinessAction.ASSERT_VALUE: ActionDataParameter.EXPECTED_VALUE,
    }
    for action in plan.actions:
        parameter = data_actions.get(action.action)
        if parameter is None:
            if action.data_reference_binding_id is not None:
                issues.append(ProvenanceIssue(
                    "unexpected_action_data_reference", "A non-value action carries an unexpected value reference.",
                ))
            continue
        matches = [item for item in configuration.action_data_references
                   if item.binding_id == action.data_reference_binding_id]
        if len(matches) != 1:
            issues.append(ProvenanceIssue(
                "action_data_reference_missing", "The action value binding is missing or ambiguous in the current registry.",
            ))
            continue
        action_binding = matches[0]
        if (not action_binding.approved or action_binding.approval is None
                or (action_binding.source_filename, action_binding.worksheet_name, action_binding.excel_row_number)
                != (plan.source_identity.source_filename, plan.source_identity.worksheet_name,
                    plan.source_identity.excel_row_number)
                or action_binding.approved_snapshot_hash != plan.approved_snapshot_hash
                or action_binding.environment_id != plan.environment_id
                or action_binding.step_number != action.step_number
                or action_binding.action is not action.action
                or action_binding.parameter is not parameter):
            issues.append(ProvenanceIssue(
                "action_data_binding_mismatch", "Action value binding does not match the approved row, snapshot, action, and parameter.",
            ))
            continue
        value_references = [item for item in configuration.test_data_references
                            if item.reference_id == action_binding.test_data_reference_id]
        if (len(value_references) != 1 or not value_references[0].approved
                or value_references[0].approval is None
                or value_references[0].environment_id != plan.environment_id
                or value_references[0].reference_type is not TestDataReferenceType.ENVIRONMENT_VARIABLE):
            issues.append(ProvenanceIssue(
                "action_data_value_unavailable", "The approved environment-scoped runtime value reference is unavailable.",
            ))
    # Re-read after consulting the event history. This detects a revocation
    # racing with the first status read; callers also check again after rendering
    # and immediately before filesystem publication.
    try:
        latest = review_queue.store.get(plan.review_item_id)
        latest_approval_event_id = _latest_approval_event_id(review_queue, plan.review_item_id)
    except (ReviewStateError, OSError, sqlite3.Error):
        issues.append(ProvenanceIssue(
            "approval_record_changed", "Bound central approval record changed during provenance validation.",
        ))
        return tuple(issues)
    if latest.finding_type != ReviewCategory.STANDARDIZED_CASE.value:
        issues.append(ProvenanceIssue(
            "approval_category_mismatch", "Bound record is not a standardized-case approval.",
        ))
    elif latest.status is not ReviewStatus.APPROVED:
        issues.append(ProvenanceIssue(
            "approval_not_current", "Bound case is no longer centrally Approved.",
        ))
    elif latest.content_hash != plan.approved_snapshot_hash:
        issues.append(ProvenanceIssue(
            "approved_snapshot_stale", "Approved source snapshot changed during provenance validation.",
        ))
    elif latest_approval_event_id != plan.approval_event_id:
        issues.append(ProvenanceIssue(
            "approval_event_stale", "The approval decision changed during provenance validation.",
        ))
    return tuple(issues)


def validate_plan_provenance(
    plan: AutomationActionPlan,
    review_queue: ReviewQueueService,
    configuration: AutomationConfiguration,
) -> tuple[ProvenanceIssue, ...]:
    """Return sanitized failures even if provenance storage is malformed/unavailable."""
    try:
        return _validate_plan_provenance(plan, review_queue, configuration)
    except (AttributeError, TypeError, ValueError, KeyError, OSError, sqlite3.Error):
        return (ProvenanceIssue(
            "provenance_unavailable", "Approval and configuration provenance could not be verified.",
        ),)
