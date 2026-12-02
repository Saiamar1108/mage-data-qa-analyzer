"""Read-only Automation Studio UI over existing Phase 6 services."""

from __future__ import annotations

from collections import Counter

import streamlit as st

from src.qa_analyst.automation.models import (
    AutomationReadinessStatus,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
)
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.automation.configuration import empty_automation_configuration
from src.qa_analyst.automation.configuration_models import VerificationStatus
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint
from src.qa_analyst.ui.automation_studio_controller import (
    AutomationStudioError,
    assess_for_state,
    current_studio_results,
    load_configuration_bytes,
    plan_for_state,
    require_studio_inputs,
    source_key,
)
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.review_controller import get_review_service
from src.qa_analyst.ui.session_state import (
    AUTOMATION_ASSESSED_ENVIRONMENT,
    AUTOMATION_CONFIGURATION,
    AUTOMATION_CONFIGURATION_ERROR,
    AUTOMATION_ASSESSMENT_SIGNATURE,
    AUTOMATION_MAPPING_APPROVALS,
    AUTOMATION_MAPPINGS,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_READINESS_RESULT,
    AUTOMATION_SOURCE_FINGERPRINT,
)


_ALL = "All"
_ACTIONS = ("Unclassified", *(action.value for action in ReadinessAction))


def render_automation_studio_page() -> None:
    """Render readiness and action planning without executing browser actions."""
    st.title("Automation Studio")
    st.caption("Assess centrally approved standardized cases and prepare traceable, non-executable action plans.")
    try:
        _imported, cases, _fingerprint = require_studio_inputs(st.session_state)
    except AutomationStudioError as exc:
        st.info(str(exc))
        return

    st.write(f"**Source:** {safe_display_text(st.session_state['qa_active_upload']['filename'])} · {len(cases):,} standardized cases")
    config = render_automation_configuration_panel()
    service = get_review_service()
    approval_check = assess_automation_readiness(cases, service)
    approved = frozenset(SourceIdentity(*item.source_reference.key) for item in approval_check.assessments)
    _render_eligibility_notice(cases, approval_check)
    if approval_check.ineligible_cases:
        with st.expander("Why cases are excluded from automation", expanded=False):
            render_table([{
                "Eligibility": item.status.value,
                "Source filename": item.source_identity.source_filename,
                "Worksheet": item.source_identity.worksheet_name,
                "Excel row": item.source_identity.excel_row_number,
                "Reason": item.explanation,
            } for item in approval_check.ineligible_cases])

    configuration_available = bool(config.environments)
    if not configuration_available:
        st.info(
            "Automation configuration is optional. QA analysis, standardisation, review, and coverage work without it. "
            "You can still assess approved cases; cases needing a website URL, environment, verified page or locator, "
            "or test-data reference will be marked Needs Configuration."
        )
        environment_id = None
        _render_registry(config, None)
    else:
        environment_labels = {item.environment_id: item.name for item in config.environments}
        environment_id = st.selectbox(
            "Environment", tuple(environment_labels),
            format_func=lambda identifier: f"{environment_labels[identifier]} ({identifier})",
            key="qa_automation_environment",
        )
        environment = next(item for item in config.environments if item.environment_id == environment_id)
        st.caption(
            f"Browser: {environment.browser.value} · Base URL reference: {environment.base_url_environment_variable} · "
            f"Host policy entries: {len(environment.allowed_hosts)} · Browser execution: disabled"
        )
        _render_registry(config, environment_id)
    approved_cases = tuple(
        case for case in cases
        if SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number) in approved
    )
    if approved_cases:
        if configuration_available:
            st.subheader("Reviewed source-step mappings")
            st.caption("Map each source step explicitly. Unclassified steps remain blockers. Only verified page and locator references are selectable.")
            with st.form("qa_automation_readiness_form"):
                for case in approved_cases:
                    _render_case_mapping(case, config, environment_id)
                assess_clicked = st.form_submit_button("Assess Readiness", type="primary")
            mappings = _collect_mappings(approved_cases, config, environment_id) if assess_clicked else None
        else:
            assess_clicked = st.button("Assess Readiness Without Configuration", type="primary", key="qa_assess_without_config")
            mappings = {}
        if assess_clicked:
            try:
                result = assess_for_state(
                    st.session_state, service, environment_id=environment_id, mappings=mappings,
                )
                st.success(f"Readiness assessment completed for {len(result.assessments)} centrally approved source rows.")
            except AutomationStudioError as exc:
                st.error(str(exc))
    else:
        st.info("No standardized cases in the active upload currently have central Approved status.")

    if active_source_fingerprint(st.session_state) != st.session_state.get(AUTOMATION_SOURCE_FINGERPRINT):
        st.session_state[AUTOMATION_READINESS_RESULT] = None
        st.session_state[AUTOMATION_PLANNING_RESULT] = None
        st.session_state[AUTOMATION_ASSESSED_ENVIRONMENT] = None
    cached = current_studio_results(st.session_state, environment_id=environment_id)
    readiness = cached[0] if cached else None
    if readiness is not None:
        current_eligibility = assess_automation_readiness(cases, service)
        _render_readiness(readiness, current_eligibility)
        if configuration_available and st.button("Plan Actions for Ready Cases", type="primary", key="qa_automation_plan_actions"):
            try:
                plan = plan_for_state(
                    st.session_state, service, environment_id=environment_id,
                )
                st.success(f"Action planning completed: {len(plan.plans)} plan(s) created; {len(plan.exclusions)} case(s) excluded.")
            except AutomationStudioError as exc:
                st.error(str(exc))
        if not configuration_available:
            st.info("Action planning requires a valid environment, verified page and locator configuration. No URLs, locators, or test data have been inferred.")
        latest = current_studio_results(st.session_state, environment_id=environment_id)
        if latest and latest[1] is not None:
            _render_plans(latest[1], cases, service)
    st.warning("Automation Studio only creates plans. It does not generate or execute scripts, launch browsers, or call Gemini.")


def render_automation_configuration_panel(*, show_heading: bool = True, expanded: bool = True):
    """Render the optional configuration editor shared with Advanced Settings."""
    if show_heading:
        st.subheader("Automation configuration")
    with st.expander("Optional verified automation registry", expanded=expanded):
        uploaded = st.file_uploader(
            "Automation configuration JSON", type=["json"], key="qa_automation_config_uploader",
            help="Configuration stays in this session. Selector values, routes, URLs and data reference values are never displayed.",
        )
        if st.button("Load and Validate Configuration", key="qa_load_automation_config"):
            if uploaded is None:
                st.session_state[AUTOMATION_CONFIGURATION] = empty_automation_configuration()
                st.session_state[AUTOMATION_CONFIGURATION_ERROR] = None
                _clear_studio_results()
                st.info("No file selected. The empty registry is active.")
            else:
                try:
                    st.session_state[AUTOMATION_CONFIGURATION] = load_configuration_bytes(uploaded.getvalue())
                    st.session_state[AUTOMATION_CONFIGURATION_ERROR] = None
                    _clear_studio_results()
                    st.success("Configuration loaded and validated.")
                except AutomationStudioError as exc:
                    st.session_state[AUTOMATION_CONFIGURATION_ERROR] = str(exc)
                    st.session_state[AUTOMATION_CONFIGURATION] = empty_automation_configuration()
                    _clear_studio_results()
        error = st.session_state.get(AUTOMATION_CONFIGURATION_ERROR)
        if error:
            st.error(error)
        config = st.session_state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
        report = len(config.environments), len(config.pages), sum(
            item.verification_status is VerificationStatus.VERIFIED for item in config.locators
        )
        render_metrics((
            ("Environments", report[0]),
            ("Pages", report[1]),
            ("Verified locators", report[2]),
            ("Approved data references", sum(
                item.approved and item.approval is not None for item in config.test_data_references
            )),
        ))
        if not any(report):
            st.info("The verified locator registry starts empty. No Mage Data URL, selector or workflow is preconfigured.")
        else:
            _render_registry(config, None)
    return st.session_state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()


# Keep the former private name available for existing local tests/callers.
_configuration_panel = render_automation_configuration_panel


def _render_registry(config, environment_id: str | None) -> None:
    environments = [item for item in config.environments if environment_id is None or item.environment_id == environment_id]
    pages = [item for item in config.pages if environment_id is None or item.environment_id == environment_id]
    page_ids = {page.page_id for page in pages}
    locators = [item for item in config.locators
                if item.page_id in page_ids and (environment_id is None or item.environment_id == environment_id)]
    data_references = [item for item in config.test_data_references
                       if environment_id is None or item.environment_id == environment_id]
    with st.expander("Configured pages and locator references", expanded=False):
        render_table([{
            "Page ID": page.page_id,
            "Screen": page.screen_name,
            "Environment": page.environment_id,
            "Verification": page.verification_status.value,
        } for page in pages], empty_message="No pages are configured for this environment.")
        render_table([{
            "Locator ID": locator.locator_id,
            "Page ID": locator.page_id,
            "Environment": locator.environment_id,
            "Strategy": locator.strategy.value,
            "Verification": locator.verification_status.value,
        } for locator in locators], empty_message="No locator references are configured. Selector values are intentionally hidden.")
        render_table([{
            "Data reference ID": item.reference_id,
            "Environment": item.environment_id,
            "Type": item.reference_type.value,
            "Approval": "Approved" if item.approved and item.approval is not None else "Not approved",
        } for item in data_references], empty_message="No reusable test-data references are configured.")
        st.caption(f"Configured environments in this scope: {len(environments)}. Base URLs, routes, selector values and data reference values are hidden.")


def _render_eligibility_notice(cases, approval_check) -> None:
    approved = frozenset(SourceIdentity(*item.source_reference.key) for item in approval_check.assessments)
    approved_count = sum(SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number) in approved for case in cases)
    st.caption(f"Central review: {approved_count} of {len(cases)} source rows are currently Approved standardized cases.")
    if approved_count < len(cases):
        st.warning(f"{len(cases) - approved_count} case(s) are excluded unless the current central review record is Approved. Local selection is not approval.")


def _render_case_mapping(case, config, environment_id: str) -> None:
    identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
    fingerprint = active_source_fingerprint(st.session_state)
    key = source_key(identity, fingerprint)
    with st.expander(f"{safe_display_text(case.title or '(No title)')} · {safe_display_text(case.source_filename)} · {safe_display_text(case.worksheet_name)} · row {case.excel_row_number}", expanded=False):
        st.caption(f"Test Case ID: {safe_display_text(case.test_case_id or '(missing)')} · Module: {safe_display_text(case.module or '(unspecified)')} · Screen: {safe_display_text(case.screen_name or '(unspecified)')}")
        pages = [page for page in config.pages if page.environment_id == environment_id
                 and page.verification_status is VerificationStatus.VERIFIED
                 and _norm(page.screen_name) == _norm(case.screen_name)]
        page_options = ["(Select a verified page)", *(page.page_id for page in pages)]
        st.selectbox("Verified page", page_options, key=f"qa_auto_page_{key}")
        for number, step in enumerate(_source_steps(case.test_steps), start=1):
            columns = st.columns((3, 2, 3))
            columns[0].text_input(f"Source step {number}", value=safe_display_text(step), disabled=True, key=f"qa_auto_step_{key}_{number}")
            columns[1].selectbox("Action", _ACTIONS, key=f"qa_auto_action_{key}_{number}")
            locator_options = ["(No locator)"]
            selected_page = st.session_state.get(f"qa_auto_page_{key}")
            locator_options += [item.locator_id for item in config.locators
                                if item.page_id == selected_page and item.environment_id == environment_id
                                and item.verification_status is VerificationStatus.VERIFIED]
            columns[2].selectbox("Verified locator reference", locator_options, key=f"qa_auto_locator_{key}_{number}")
        st.selectbox("Test-data requirement", ("Not confirmed", "Not required", "Required"), key=f"qa_auto_data_{key}")
        approved_data_refs = [item.reference_id for item in config.test_data_references
                              if item.environment_id == environment_id and item.approved and item.approval is not None]
        st.multiselect("Approved test-data reference IDs", approved_data_refs,
                       key=f"qa_auto_data_refs_{key}", disabled=not approved_data_refs)


def _collect_mappings(cases, config, environment_id):
    mappings = {}
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        key = source_key(identity, active_source_fingerprint(st.session_state))
        page_id = st.session_state.get(f"qa_auto_page_{key}")
        if not page_id or page_id == "(Select a verified page)":
            continue
        evidence = []
        for number, step in enumerate(_source_steps(case.test_steps), start=1):
            action_value = st.session_state.get(f"qa_auto_action_{key}_{number}", "Unclassified")
            action = None if action_value == "Unclassified" else ReadinessAction(action_value)
            locator = st.session_state.get(f"qa_auto_locator_{key}_{number}", "(No locator)")
            evidence.append(StepReadinessEvidence(
                step_number=number,
                source_step=step,
                action=action,
                locator_name=locator if locator != "(No locator)" else None,
            ))
        data_selection = st.session_state.get(f"qa_auto_data_{key}", "Not confirmed")
        required = None if data_selection == "Not confirmed" else data_selection == "Required"
        mappings[identity] = {
            "page_id": page_id,
            "steps": tuple(evidence),
            "test_data_required": required,
            "test_data_reference_ids": tuple(st.session_state.get(f"qa_auto_data_refs_{key}", ())),
        }
    return mappings


def _render_readiness(result, current_eligibility) -> None:
    st.subheader("Automation readiness")
    eligible_keys = {item.source_reference.key for item in current_eligibility.assessments}
    assessments = tuple(item for item in result.assessments if item.source_reference.key in eligible_keys)
    counts = Counter(item.status for item in assessments)
    render_metrics(tuple((status.value, counts[status]) for status in AutomationReadinessStatus))
    choices = [_ALL, *(status.value for status in AutomationReadinessStatus)]
    chosen = st.selectbox("Filter readiness", choices, key="qa_automation_readiness_filter")
    assessments = assessments if chosen == _ALL else tuple(item for item in assessments if item.status.value == chosen)
    rows = [{
        "Status": item.status.value,
        "Source filename": item.source_reference.source_filename,
        "Worksheet": item.source_reference.worksheet_name,
        "Excel row": item.source_reference.original_row_number,
        "Test Case ID": item.source_reference.original_test_case_id or "",
        "Scenario": item.source_reference.original_scenario or "",
        "Blockers": len(item.blockers),
        "Mapped steps": item.mapped_step_count,
    } for item in assessments]
    render_table(rows, empty_message="No readiness assessments match this filter.")
    for item in assessments:
        label = f"{safe_display_text(item.source_reference.source_filename)} · {safe_display_text(item.source_reference.worksheet_name)} · row {item.source_reference.original_row_number} · {item.status.value}"
        with st.expander(label):
            render_table([{
                "Type": finding.kind.value,
                "Issue": finding.code,
                "Explanation": finding.explanation,
                "Step": finding.step_number or "",
                "Evidence": "; ".join(finding.evidence),
            } for finding in item.findings], empty_message="No blockers or evidence details were reported.")
    if current_eligibility.ineligible_cases:
        st.subheader("Excluded by central approval or source validation")
        render_table([{
            "Eligibility": item.status.value,
            "Source filename": item.source_identity.source_filename,
            "Worksheet": item.source_identity.worksheet_name,
            "Excel row": item.source_identity.excel_row_number,
            "Explanation": item.explanation,
        } for item in current_eligibility.ineligible_cases])


def _render_plans(result, cases, service) -> None:
    # Re-read current central approval and compare exact source snapshots before
    # showing cached plans, so a revoked/stale approval disappears on rerun.
    current = assess_automation_readiness(cases, service)
    current_keys = {item.source_reference.key for item in current.assessments}
    plans = tuple(
        plan for plan in result.plans
        if (plan.source_identity.source_filename, plan.source_identity.worksheet_name,
            plan.source_identity.excel_row_number) in current_keys
    )
    st.subheader("Structured action plans")
    if len(plans) != len(result.plans):
        st.warning("One or more cached plans are hidden because their current central approval or source snapshot changed. Reassess before planning again.")
    if not plans:
        st.info("No current plan is available. Only centrally approved, Ready for Automation cases can be planned.")
    for plan in plans:
        title = f"{safe_display_text(plan.title or '(No title)')} · {safe_display_text(plan.source_identity.source_filename)} · {safe_display_text(plan.source_identity.worksheet_name)} · row {plan.source_identity.excel_row_number}"
        with st.expander(title):
            render_table([{
                "Step": action.step_number,
                "Source step": action.source_step,
                "Action": action.action.value,
                "Page reference": action.page_id,
                "Locator reference": action.locator_id or "",
                "Traceable data binding": action.data_reference_binding_id or "",
                "Data binding status": (
                    "Missing; later script generation remains blocked"
                    if action.action in {ReadinessAction.FILL, ReadinessAction.SELECT,
                                         ReadinessAction.ASSERT_TEXT, ReadinessAction.ASSERT_VALUE}
                    and not action.data_reference_binding_id
                    else "Approved binding attached"
                    if action.data_reference_binding_id else "Not required by this action"
                ),
            } for action in plan.actions], empty_message="No actions were planned.")
            st.caption(f"Environment: {plan.environment_id} · Execution enabled: {plan.execution_enabled}")
    if result.exclusions:
        st.subheader("Planning exclusions")
        render_table([{
            "Source filename": item.source_identity.source_filename,
            "Worksheet": item.source_identity.worksheet_name,
            "Excel row": item.source_identity.excel_row_number,
            "Readiness": item.readiness_status.value if item.readiness_status else "",
            "Reason": item.explanation,
        } for item in result.exclusions])


def _source_steps(value: str | None) -> tuple[str, ...]:
    if not value or not value.strip():
        return ()
    lines = tuple(line.strip() for line in value.splitlines() if line.strip())
    return lines or (value.strip(),)


def _norm(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _clear_studio_results() -> None:
    st.session_state[AUTOMATION_READINESS_RESULT] = None
    st.session_state[AUTOMATION_PLANNING_RESULT] = None
    st.session_state[AUTOMATION_SOURCE_FINGERPRINT] = None
    st.session_state[AUTOMATION_MAPPINGS] = {}
    st.session_state[AUTOMATION_MAPPING_APPROVALS] = {}
    st.session_state[AUTOMATION_ASSESSED_ENVIRONMENT] = None
    st.session_state[AUTOMATION_ASSESSMENT_SIGNATURE] = None
