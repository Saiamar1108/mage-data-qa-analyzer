"""Generate restricted, deterministic Python scripts from approved action plans."""

from __future__ import annotations

from collections import Counter
import hashlib
import re

from src.qa_analyst.automation.configuration import (
    _normalize_host,
    validate_automation_configuration,
    verified_locator,
)
from src.qa_analyst.automation.configuration_models import (
    ActionDataParameter,
    AutomationConfiguration,
    LocatorDefinition,
    LocatorStrategy,
    TestDataReferenceType,
    VerificationStatus,
)
from src.qa_analyst.automation.models import ReadinessAction, SourceIdentity
from src.qa_analyst.automation.planning_models import ActionPlanningResult, AutomationActionPlan
from src.qa_analyst.automation.provenance import validate_plan_provenance
from src.qa_analyst.automation.runtime_guard import (
    ALLOWED_URL_HELPER_SOURCE,
    NAVIGATION_GUARD_HELPER_SOURCE,
    PERFORM_VALUE_ACTION_HELPER_SOURCE,
    REQUIRED_TEST_DATA_HELPER_SOURCE,
    VALIDATED_DESTINATION_HELPER_SOURCE,
)
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.automation.script_models import (
    GeneratedPlaywrightScript,
    ScriptGenerationExclusion,
    ScriptGenerationResult,
    ScriptValidationIssue,
)
from src.qa_analyst.automation.script_validator import validate_playwright_script


_SCRIPTABLE_ACTIONS = frozenset({
    ReadinessAction.NAVIGATE,
    ReadinessAction.CLICK,
    ReadinessAction.CHECK,
    ReadinessAction.UNCHECK,
    ReadinessAction.ASSERT_VISIBLE,
    ReadinessAction.FILL,
    ReadinessAction.SELECT,
    ReadinessAction.ASSERT_TEXT,
    ReadinessAction.ASSERT_VALUE,
})
_DATA_ACTION_PARAMETERS = {
    ReadinessAction.FILL: ActionDataParameter.INPUT_VALUE,
    ReadinessAction.SELECT: ActionDataParameter.SELECT_LABEL,
    ReadinessAction.ASSERT_TEXT: ActionDataParameter.EXPECTED_TEXT,
    ReadinessAction.ASSERT_VALUE: ActionDataParameter.EXPECTED_VALUE,
}
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PRODUCTION_MARKER = re.compile(r"(?i)(?:^|[^a-z0-9])(?:prod|production)(?:$|[^a-z0-9])")


class _PlanValidationError(ValueError):
    def __init__(self, code: str, explanation: str):
        self.code = code
        super().__init__(explanation)


def _locator_expression(locator: LocatorDefinition) -> str:
    value = repr(locator.value)
    if locator.strategy is LocatorStrategy.CSS:
        return f"page.locator({value})"
    if locator.strategy is LocatorStrategy.ROLE:
        return f"page.get_by_role({value}, name={locator.accessible_name!r})"
    method_by_strategy = {
        LocatorStrategy.LABEL: "get_by_label",
        LocatorStrategy.PLACEHOLDER: "get_by_placeholder",
        LocatorStrategy.TEXT: "get_by_text",
        LocatorStrategy.TEST_ID: "get_by_test_id",
    }
    method = method_by_strategy.get(locator.strategy)
    if method is None:
        raise _PlanValidationError("locator_strategy_unsupported", "The verified locator uses an unsupported generation strategy.")
    return f"page.{method}({value})"


def _script_name(plan: AutomationActionPlan) -> tuple[str, str]:
    identity_text = "\0".join((
        plan.source_identity.source_filename,
        plan.source_identity.worksheet_name,
        str(plan.source_identity.excel_row_number),
    ))
    digest = hashlib.sha256(identity_text.encode("utf-8")).hexdigest()[:8]
    return f"test_case_{plan.source_identity.excel_row_number}_{digest}", digest


def _render_plan(plan: AutomationActionPlan, config: AutomationConfiguration) -> tuple[str, str]:
    if plan.execution_enabled:
        raise _PlanValidationError("execution_must_be_disabled", "Plans marked for execution are not accepted.")
    if plan.source_identity != SourceIdentity(*plan.source_reference.key):
        raise _PlanValidationError("source_identity_mismatch", "Plan source identity does not match its traceability record.")
    if plan.source_identity.excel_row_number < 1:
        raise _PlanValidationError("invalid_source_row", "Plan has an invalid source row number.")
    if not plan.actions:
        raise _PlanValidationError("empty_action_plan", "Action plan contains no source-backed actions.")
    if any(not isinstance(action, ReadinessAction) or action not in _SCRIPTABLE_ACTIONS
           for action in (item.action for item in plan.actions)):
        raise _PlanValidationError(
            "unsupported_action",
            "Action is not supported by the validated Playwright subset.",
        )

    profile = next((item for item in config.environments if item.environment_id == plan.environment_id), None)
    if profile is None:
        raise _PlanValidationError("environment_missing", "Plan environment is not configured.")
    if profile.execution.execution_enabled or profile.execution.allow_production:
        raise _PlanValidationError("execution_must_be_disabled", "Browser execution and production targeting must remain disabled.")
    if (_PRODUCTION_MARKER.search(profile.environment_id) or _PRODUCTION_MARKER.search(profile.name)
            or any(_PRODUCTION_MARKER.search(item.hostname) for item in profile.allowed_hosts)):
        raise _PlanValidationError("production_target_forbidden", "Production-marked environments and hosts are not eligible for script generation.")
    if not _IDENTIFIER.fullmatch(profile.base_url_environment_variable):
        raise _PlanValidationError("base_url_reference_invalid", "Plan environment does not have a valid base URL variable reference.")

    page = next((item for item in config.pages if item.page_id == plan.page_id), None)
    if (page is None or page.environment_id != plan.environment_id
            or page.verification_status is not VerificationStatus.VERIFIED
            or page.verification is None or plan.page_id != page.page_id):
        raise _PlanValidationError("verified_page_required", "Plan must reference a verified page in its configured environment.")
    if page.screen_name.casefold().strip() != (plan.screen_name or "").casefold().strip():
        raise _PlanValidationError("screen_mismatch", "Plan screen does not match the verified page definition.")

    actions = list(plan.actions)
    if [item.step_number for item in actions] != list(range(1, len(actions) + 1)):
        raise _PlanValidationError("invalid_step_order", "Plan steps must be unique and sequential from one.")

    data_values: dict[str, str] = {}
    for action in actions:
        parameter = _DATA_ACTION_PARAMETERS.get(action.action)
        if parameter is None:
            if action.data_reference_binding_id is not None:
                raise _PlanValidationError("unexpected_action_data_reference", "A non-value action carries a value reference.")
            continue
        binding = next((item for item in config.action_data_references
                        if item.binding_id == action.data_reference_binding_id), None)
        if (binding is None or not binding.approved or binding.approval is None
                or binding.parameter is not parameter or binding.action is not action.action
                or binding.step_number != action.step_number
                or (binding.source_filename, binding.worksheet_name, binding.excel_row_number)
                != (plan.source_identity.source_filename, plan.source_identity.worksheet_name,
                    plan.source_identity.excel_row_number)
                or binding.approved_snapshot_hash != plan.approved_snapshot_hash
                or binding.environment_id != plan.environment_id):
            raise _PlanValidationError("action_data_binding_mismatch", "Action value binding does not match the approved source row and action.")
        value_reference = next((item for item in config.test_data_references
                                if item.reference_id == binding.test_data_reference_id), None)
        if (value_reference is None or not value_reference.approved or value_reference.approval is None
                or value_reference.environment_id != plan.environment_id
                or value_reference.reference_type is not TestDataReferenceType.ENVIRONMENT_VARIABLE):
            raise _PlanValidationError("action_data_value_unavailable", "The approved runtime value reference is unavailable.")
        data_values[binding.binding_id] = value_reference.reference

    statements: list[str] = ['page.context.route("**/*", _guard_navigation)']
    for action in actions:
        if action.page_id != page.page_id or not action.source_step.strip():
            raise _PlanValidationError("action_source_invalid", "Every planned action must retain its source step and verified page.")
        if action.action is ReadinessAction.NAVIGATE:
            if not page.route_reference or action.route_reference != page.route_reference or action.locator_id is not None:
                raise _PlanValidationError("configured_route_required", "Navigation must use the verified page's configured route.")
            statements.append(
                f"_destination = _validated_destination(os.environ[{profile.base_url_environment_variable!r}], {page.route_reference!r})"
            )
            statements.append("page.goto(_destination)")
            continue

        if action.route_reference is not None or not action.locator_id:
            raise _PlanValidationError("verified_locator_required", "Locator actions must reference a verified locator and no route.")
        locator = verified_locator(config, action.locator_id, page_id=page.page_id,
                                   environment_id=plan.environment_id)
        if locator is None:
            raise _PlanValidationError("verified_locator_required", "Every generated locator must be verified for this page and environment.")
        expression = _locator_expression(locator)
        if action.action is ReadinessAction.CLICK:
            statements.append(f"{expression}.click()")
        elif action.action is ReadinessAction.CHECK:
            statements.append(f"{expression}.check()")
        elif action.action is ReadinessAction.UNCHECK:
            statements.append(f"{expression}.uncheck()")
        elif action.action is ReadinessAction.ASSERT_VISIBLE:
            statements.append(f"expect({expression}).to_be_visible()")
        elif action.action is ReadinessAction.FILL:
            statements.append(f"_perform_value_action({expression}, 'fill', TEST_DATA_VALUES[{action.data_reference_binding_id!r}])")
        elif action.action is ReadinessAction.SELECT:
            statements.append(f"_perform_value_action({expression}, 'select', TEST_DATA_VALUES[{action.data_reference_binding_id!r}])")
        elif action.action is ReadinessAction.ASSERT_TEXT:
            statements.append(f"_perform_value_action({expression}, 'assert_text', TEST_DATA_VALUES[{action.data_reference_binding_id!r}])")
        elif action.action is ReadinessAction.ASSERT_VALUE:
            statements.append(f"_perform_value_action({expression}, 'assert_value', TEST_DATA_VALUES[{action.data_reference_binding_id!r}])")

    test_name, digest = _script_name(plan)
    trace = {
        "source_filename": plan.source_identity.source_filename,
        "worksheet_name": plan.source_identity.worksheet_name,
        "excel_row_number": plan.source_identity.excel_row_number,
        "test_case_id": plan.source_reference.original_test_case_id,
    }
    allowed_hosts = tuple(
        (_normalize_host(item.hostname), item.port)
        for item in profile.allowed_hosts
    )
    source = (
        "import os\n"
        "from urllib.parse import urlsplit\n"
        "from playwright.sync_api import Page, Route, expect\n\n"
        f"ALLOWED_HOSTS = {allowed_hosts!r}\n"
        "ALLOW_PRODUCTION = False\n\n"
        f"SOURCE_TRACEABILITY = {trace!r}\n\n"
        + ALLOWED_URL_HELPER_SOURCE + "\n"
        + VALIDATED_DESTINATION_HELPER_SOURCE + "\n"
        + NAVIGATION_GUARD_HELPER_SOURCE + "\n"
        + REQUIRED_TEST_DATA_HELPER_SOURCE + "\n"
        + PERFORM_VALUE_ACTION_HELPER_SOURCE + "\n"
        + "TEST_DATA_VALUES = {" + ", ".join(
            f"{binding_id!r}: _required_test_data({variable_name!r})"
            for binding_id, variable_name in sorted(data_values.items())
        ) + "}\n\n"
        + f"def {test_name}(page: Page) -> None:\n"
        + "\n".join(f"    {statement}" for statement in statements)
        + "\n"
    )
    return source, digest


def generate_playwright_scripts(
    planning: ActionPlanningResult,
    configuration: AutomationConfiguration,
    *,
    review_queue: ReviewQueueService | None = None,
) -> ScriptGenerationResult:
    """Render scripts only after rechecking their live approval provenance.

    Navigation, common locator actions and four value-bearing actions are
    scriptable only when a source-row and approved-snapshot-bound registry
    reference resolves through an approved environment-variable pointer.
    The optional keyword keeps the call shape recognizable to older callers,
    but absence of a live review queue fails closed and produces no scripts.
    """
    plans = planning.plans
    config_report = validate_automation_configuration(configuration)
    scripts: list[GeneratedPlaywrightScript] = []
    exclusions: list[ScriptGenerationExclusion] = []
    identity_counts = Counter(plan.source_identity for plan in plans)
    duplicate_identities = {identity for identity, count in identity_counts.items() if count > 1}
    if not config_report.is_valid:
        for plan in plans:
            exclusions.append(ScriptGenerationExclusion(
                plan.source_identity,
                "configuration_invalid",
                "Automation configuration is invalid; no script was generated.",
            ))
        return ScriptGenerationResult((), tuple(exclusions))

    if review_queue is None:
        for plan in plans:
            exclusions.append(ScriptGenerationExclusion(
                plan.source_identity,
                "approval_context_required",
                "A live central review queue is required to verify approval provenance.",
            ))
        return ScriptGenerationResult((), tuple(exclusions))

    for plan in plans:
        if plan.source_identity in duplicate_identities:
            exclusions.append(ScriptGenerationExclusion(
                plan.source_identity,
                "duplicate_plan_identity",
                "Multiple plans share the same source-row identity; script filenames would collide.",
            ))
            continue
        if any(not isinstance(action.action, ReadinessAction) or action.action not in _SCRIPTABLE_ACTIONS
               for action in plan.actions):
            exclusions.append(ScriptGenerationExclusion(
                plan.source_identity,
                "unsupported_action",
                "Action is not supported by the validated Playwright subset.",
            ))
            continue
        provenance_issues = validate_plan_provenance(plan, review_queue, configuration)
        if provenance_issues:
            exclusions.extend(ScriptGenerationExclusion(
                plan.source_identity, issue.code, issue.message,
            ) for issue in provenance_issues)
            continue
        try:
            source, digest = _render_plan(plan, configuration)
        except (AttributeError, TypeError, ValueError, KeyError) as error:
            code = error.code if isinstance(error, _PlanValidationError) else "plan_invalid"
            explanation = str(error) if isinstance(error, _PlanValidationError) else "Action plan is invalid or incomplete."
            exclusions.append(ScriptGenerationExclusion(plan.source_identity, code, explanation))
            continue

        # Recheck immediately after rendering so a concurrent review transition
        # cannot silently leave a newly revoked plan accepted by this call.
        provenance_issues = validate_plan_provenance(plan, review_queue, configuration)
        if provenance_issues:
            exclusions.extend(ScriptGenerationExclusion(
                plan.source_identity, issue.code, issue.message,
            ) for issue in provenance_issues)
            continue

        validation = validate_playwright_script(source)
        if not validation.is_valid:
            exclusions.append(ScriptGenerationExclusion(
                plan.source_identity,
                "generated_script_validation_failed",
                "Generated source did not pass the restricted Python AST validator.",
            ))
            continue
        filename = f"test_case_{plan.source_identity.excel_row_number}_{digest}.py"
        scripts.append(GeneratedPlaywrightScript(
            plan=plan,
            source_identity=plan.source_identity,
            filename=filename,
            content=source,
            sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
        ))
    scripts.sort(key=lambda item: item.source_identity)
    exclusions.sort(key=lambda item: (item.source_identity, item.code))
    return ScriptGenerationResult(tuple(scripts), tuple(exclusions))


def validate_generated_script_provenance(
    script: GeneratedPlaywrightScript,
    review_queue: ReviewQueueService | None,
    configuration: AutomationConfiguration | None,
)-> tuple[ScriptValidationIssue, ...]:
    """Revalidate approval, registry and canonical rendered content for export."""
    if review_queue is None or configuration is None:
        return (ScriptValidationIssue(
            "approval_context_required",
            "Current review and verified configuration context are required for export.",
        ),)
    config_report = validate_automation_configuration(configuration)
    if not config_report.is_valid:
        return tuple(ScriptValidationIssue(issue.code, issue.message) for issue in config_report.issues)
    try:
        issues = [
            ScriptValidationIssue(item.code, item.message)
            for item in validate_plan_provenance(script.plan, review_queue, configuration)
        ]
    except (AttributeError, TypeError, ValueError, KeyError, OSError):
        return (ScriptValidationIssue(
            "provenance_unavailable", "Approval and configuration provenance could not be verified.",
        ),)
    if script.source_identity != script.plan.source_identity:
        issues.append(ScriptValidationIssue(
            "source_identity_mismatch", "Script metadata does not match its approved action plan.",
        ))
    if issues:
        return tuple(issues)
    try:
        canonical_source, _ = _render_plan(script.plan, configuration)
    except (AttributeError, TypeError, ValueError, KeyError):
        return (ScriptValidationIssue(
            "plan_configuration_invalid", "Action plan no longer matches verified configuration.",
        ),)
    if canonical_source != script.content:
        issues.append(ScriptValidationIssue(
            "script_plan_mismatch", "Script content does not match its approved plan and verified configuration.",
        ))
    return tuple(issues)
