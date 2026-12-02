"""Deterministic action planning from approved, automation-ready test cases."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    verified_locator,
)
from src.qa_analyst.automation.configuration_models import (
    ActionDataParameter,
    AutomationConfiguration,
    TestDataReferenceType,
)
from src.qa_analyst.automation.models import (
    AutomationReadinessStatus,
    EligibilityStatus,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
)
from src.qa_analyst.automation.planning_models import (
    ActionPlanExclusion,
    ActionPlanningResult,
    AutomationActionPlan,
    PlannedAction,
)
from src.qa_analyst.automation.provenance import (
    approved_standardized_items_by_identity,
    capture_approval_binding,
)
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.automation.readiness_adapter import (
    build_readiness_context,
)
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.standardized_case import StandardizedTestCase


_LOCATOR_ACTIONS = frozenset({
    ReadinessAction.CLICK,
    ReadinessAction.FILL,
    ReadinessAction.CHECK,
    ReadinessAction.UNCHECK,
    ReadinessAction.SELECT,
    ReadinessAction.ASSERT_VISIBLE,
    ReadinessAction.ASSERT_TEXT,
    ReadinessAction.ASSERT_VALUE,
})
_ACTION_PARAMETERS = {
    ReadinessAction.FILL: ActionDataParameter.INPUT_VALUE,
    ReadinessAction.SELECT: ActionDataParameter.SELECT_LABEL,
    ReadinessAction.ASSERT_TEXT: ActionDataParameter.EXPECTED_TEXT,
    ReadinessAction.ASSERT_VALUE: ActionDataParameter.EXPECTED_VALUE,
}


def plan_automation_actions(
    standardized_cases: Sequence[StandardizedTestCase],
    review_queue: ReviewQueueService,
    configuration: AutomationConfiguration,
    *,
    environment_id: str,
    page_id_by_source: Mapping[SourceIdentity, str],
    step_evidence_by_source: Mapping[SourceIdentity, Sequence[StepReadinessEvidence]],
    test_data_required_by_source: Mapping[SourceIdentity, bool | None] | None = None,
    test_data_reference_ids_by_source: Mapping[SourceIdentity, Sequence[str]] | None = None,
    environ: Mapping[str, str] | None = None,
) -> ActionPlanningResult:
    """Plan actions only for centrally approved cases assessed Ready.

    The plan preserves each standardized source step and action mapping. Locator
    IDs and routes are copied only from the verified configuration registry;
    selector values and resolved base URLs are never embedded. No action is
    executed and no data values or workflows are inferred.
    """
    cases = tuple(standardized_cases)
    preflight = assess_automation_readiness(cases, review_queue)
    exclusions = [
        ActionPlanExclusion(
            item.source_identity,
            f"eligibility_{item.status.value.casefold().replace(' ', '_')}",
            item.explanation,
            eligibility_status=item.status,
        )
        for item in preflight.ineligible_cases
    ]
    exclusion_keys = {(item.source_identity, item.code) for item in exclusions}
    eligible_ids = {SourceIdentity(*item.source_reference.key) for item in preflight.assessments}

    contexts = {}
    cases_by_identity: dict[SourceIdentity, StandardizedTestCase] = {}
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        if identity not in eligible_ids:
            continue
        page_id = page_id_by_source.get(identity)
        if not page_id:
            exclusions.append(ActionPlanExclusion(
                identity,
                "page_mapping_missing",
                "No verified page mapping was supplied for this source row.",
            ))
            continue
        try:
            source_evidence = tuple(step_evidence_by_source.get(identity, ()))
            bound_references = tuple(
                binding for binding in configuration.action_data_references
                if binding.source_filename == identity.source_filename
                and binding.worksheet_name == identity.worksheet_name
                and binding.excel_row_number == identity.excel_row_number
                and binding.environment_id == environment_id
            )
            required = (test_data_required_by_source or {}).get(identity)
            if bound_references:
                required = True
            supplied_reference_ids = tuple((test_data_reference_ids_by_source or {}).get(identity, ()))
            supplied_reference_ids += tuple(item.test_data_reference_id for item in bound_references)
            context = build_readiness_context(
                case,
                configuration,
                environment_id=environment_id,
                page_id=page_id,
                step_evidence=source_evidence,
                test_data_required=required,
                test_data_reference_ids=supplied_reference_ids,
                environ=environ,
            )
        except AutomationConfigurationError as error:
            issue = error.issues[0]
            exclusions.append(ActionPlanExclusion(identity, issue.code, issue.message))
            continue
        contexts[identity] = context
        cases_by_identity[identity] = case

    readiness = assess_automation_readiness(cases, review_queue, contexts=contexts)
    for item in readiness.ineligible_cases:
        exclusion = ActionPlanExclusion(
            item.source_identity,
            f"eligibility_{item.status.value.casefold().replace(' ', '_')}",
            item.explanation,
            eligibility_status=item.status,
        )
        key = (exclusion.source_identity, exclusion.code)
        if key not in exclusion_keys:
            exclusions.append(exclusion)
            exclusion_keys.add(key)

    plans: list[AutomationActionPlan] = []
    approval_items = approved_standardized_items_by_identity(review_queue)
    for assessment in readiness.assessments:
        identity = SourceIdentity(*assessment.source_reference.key)
        case = cases_by_identity.get(identity)
        if case is None:
            continue
        if assessment.status is not AutomationReadinessStatus.READY:
            exclusions.append(ActionPlanExclusion(
                identity,
                "readiness_not_ready",
                "Only centrally approved cases classified Ready for Automation can receive an action plan.",
                readiness_status=assessment.status,
            ))
            continue

        page_id = page_id_by_source[identity]
        page = next(
            item for item in configuration.pages
            if item.page_id == page_id and item.environment_id == environment_id
        )
        context = contexts[identity]
        binding = capture_approval_binding(
            review_queue, identity, configuration, review_item=approval_items.get(identity),
        )
        if binding is None:
            exclusions.append(ActionPlanExclusion(
                identity,
                "approval_changed_during_planning",
                "A current central approval could not be confirmed for this source row.",
                readiness_status=assessment.status,
            ))
            continue
        actions: list[PlannedAction] = []
        plan_issue: ActionPlanExclusion | None = None
        for evidence in sorted(context.step_evidence, key=lambda item: item.step_number):
            locator_id = evidence.locator_name
            route_reference = None
            if evidence.action is ReadinessAction.NAVIGATE:
                route_reference = page.route_reference
                if route_reference is None:
                    plan_issue = ActionPlanExclusion(
                        identity,
                        "navigation_route_missing",
                        "The verified page has no configured route reference for this navigation step.",
                        readiness_status=assessment.status,
                    )
                    break
            elif evidence.action in _LOCATOR_ACTIONS:
                locator = verified_locator(
                    configuration,
                    locator_id or "",
                    page_id=page_id,
                    environment_id=environment_id,
                )
                if locator is None or evidence.locator_verified is not True:
                    plan_issue = ActionPlanExclusion(
                        identity,
                        "verified_locator_required",
                        "Every locator-backed action requires a verified locator in the selected page and environment.",
                        readiness_status=assessment.status,
                    )
                    break
            data_binding_id = None
            if evidence.action in _ACTION_PARAMETERS:
                parameter = _ACTION_PARAMETERS[evidence.action]
                row_bindings = [item for item in configuration.action_data_references
                              if (item.source_filename, item.worksheet_name, item.excel_row_number)
                              == (identity.source_filename, identity.worksheet_name, identity.excel_row_number)
                              and item.environment_id == environment_id
                              and item.step_number == evidence.step_number
                              and item.action is evidence.action and item.parameter is parameter]
                candidates = [item for item in row_bindings
                              if item.approved_snapshot_hash == binding.approved_snapshot_hash]
                if not candidates and row_bindings:
                    plan_issue = ActionPlanExclusion(
                        identity, "action_data_reference_stale",
                        "The action value reference is bound to a different approved source snapshot.",
                        readiness_status=assessment.status,
                    )
                    break
                if not candidates:
                    # Preserve the non-executable Phase 6.3 plan contract. Script
                    # generation and export fail closed until a binding is supplied.
                    data_binding_id = None
                elif len(candidates) != 1:
                    plan_issue = ActionPlanExclusion(
                        identity,
                        "action_data_reference_ambiguous",
                        "A unique approved value reference must match this source row, approved snapshot, step, action, and parameter.",
                        readiness_status=assessment.status,
                    )
                    break
                else:
                    candidate = candidates[0]
                    test_data_reference = next((item for item in configuration.test_data_references
                                                 if item.reference_id == candidate.test_data_reference_id), None)
                    if (not candidate.approved or candidate.approval is None
                            or test_data_reference is None or not test_data_reference.approved
                            or test_data_reference.approval is None):
                        plan_issue = ActionPlanExclusion(
                            identity, "action_data_reference_unapproved",
                            "The action binding and referenced test data must both have valid approval metadata.",
                            readiness_status=assessment.status,
                        )
                        break
                    if test_data_reference.reference_type is not TestDataReferenceType.ENVIRONMENT_VARIABLE:
                        plan_issue = ActionPlanExclusion(
                            identity, "action_data_resolver_unsupported",
                            "Only approved environment-variable references have a secure runtime resolver in this phase.",
                            readiness_status=assessment.status,
                        )
                        break
                    data_binding_id = candidate.binding_id
            else:
                if evidence.action not in {ReadinessAction.NAVIGATE, ReadinessAction.CLICK,
                                           ReadinessAction.CHECK, ReadinessAction.UNCHECK,
                                           ReadinessAction.ASSERT_VISIBLE}:
                    plan_issue = ActionPlanExclusion(
                        identity,
                        "unsupported_action",
                        "The source step does not map to a supported structured action.",
                        readiness_status=assessment.status,
                    )
                    break

            actions.append(PlannedAction(
                step_number=evidence.step_number,
                source_step=evidence.source_step,
                action=evidence.action,
                page_id=page_id,
                locator_id=locator_id if evidence.action in _LOCATOR_ACTIONS else None,
                route_reference=route_reference,
                data_reference_binding_id=data_binding_id,
            ))

        if plan_issue is not None:
            exclusions.append(plan_issue)
            continue
        plans.append(AutomationActionPlan(
            source_reference=assessment.source_reference,
            source_identity=identity,
            environment_id=environment_id,
            page_id=page_id,
            module=case.module,
            screen_name=case.screen_name,
            title=case.title,
            actions=tuple(actions),
            execution_enabled=False,
            review_item_id=binding.review_item_id,
            approved_snapshot_hash=binding.approved_snapshot_hash,
            approval_event_id=binding.approval_event_id,
            configuration_fingerprint=binding.configuration_fingerprint,
        ))

    plans.sort(key=lambda plan: plan.source_identity)
    exclusions.sort(key=lambda item: (item.source_identity, item.code))
    return ActionPlanningResult(tuple(plans), tuple(exclusions))
