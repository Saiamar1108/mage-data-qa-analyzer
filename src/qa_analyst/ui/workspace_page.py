"""Single-page QA workflow composed from existing backend services."""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit

import streamlit as st

from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    empty_automation_configuration,
    resolve_environment,
)
from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.automation.provenance import configuration_fingerprint
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.ui.analysis_controller import (
    active_source_fingerprint,
    current_analysis_from_state,
    validated_cases_from_state,
)
from src.qa_analyst.ui.automation_studio_controller import (
    AutomationStudioError,
    assess_for_state,
    plan_for_state,
)
from src.qa_analyst.ui.automation_studio_page import (
    _collect_mappings,
    _render_case_mapping,
    render_automation_configuration_panel,
)
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.excel_upload_page import render_excel_upload
from src.qa_analyst.ui.review_controller import get_review_service
from src.qa_analyst.ui.review_page import render_review_page
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.script_export_controller import (
    ScriptExportUIError,
    generate_for_state,
    validate_for_state,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_CONFIGURATION,
    AUTOMATION_PLANNING_RESULT,
    ORGANIZATION_ERROR,
    ORGANIZATION_SOURCE_FINGERPRINT,
    SCRIPT_GENERATION_RESULT,
    SUGGESTION_ERRORS,
    WEBSITE_URL_CONTEXT,
    WEBSITE_URL_WIDGET,
    invalidate_automation_state,
    initialize_session_state,
)
from src.qa_analyst.ui.single_page_controller import organize_active_upload


def render_workspace_page() -> None:
    """Show upload, organisation, review and automation inline on one page."""
    initialize_session_state(st.session_state)
    st.title("AI QA Test Case Analyst")
    st.caption("Upload, organise, review and prepare traceable Playwright Python scripts in one workspace.")

    st.header("1 · Upload Excel")
    render_excel_upload(show_title=False)
    cases = validated_cases_from_state(st.session_state)

    st.divider()
    st.header("2 · Organise Test Cases")
    st.caption("Run rule-based analysis, standardisation and review suggestions. Original imported records remain unchanged.")
    with st.expander("Optional AI wording and scenario suggestions", expanded=False):
        st.warning(
            "If enabled, relevant test-case text is sent to Google Gemini for rewrite and missing-scenario suggestions. "
            "Do not submit confidential data without company approval. AI results remain separate and Pending Review."
        )
        use_ai = st.checkbox(
            "I approve sending relevant test-case text to the configured Gemini model for this request.",
            key="qa_unified_ai_opt_in",
        )
    if st.button("Organise Test Cases", type="primary", key="qa_organise_test_cases", disabled=not cases):
        with st.spinner("Analysing and organising test cases…"):
            messages = organize_active_upload(st.session_state, use_ai=use_ai)
        if st.session_state.get(ORGANIZATION_ERROR):
            st.error(st.session_state[ORGANIZATION_ERROR])
        elif messages:
            for message in messages:
                st.warning(message)
        else:
            st.success("Analysis and organisation completed. Review suggestions remain separate until approved.")

    fingerprint = active_source_fingerprint(st.session_state)
    analysis = current_analysis_from_state(st.session_state)
    organised = bool(
        analysis is not None
        and st.session_state.get(ORGANIZATION_SOURCE_FINGERPRINT) == fingerprint
    )
    if organised:
        _render_organised_results(analysis)
        st.subheader("Review and approve")
        render_review_page(get_review_service(), compact=True, allow_registration=False)

    st.divider()
    st.header("3 · Website URL")
    if not organised:
        st.info("Organise the validated test cases before configuring automation.")
    else:
        st.markdown("**Enter your website URL**")
        _render_website_url()

    st.divider()
    st.header("4 · Generate Playwright Code")
    if organised:
        _render_script_generation()
    else:
        st.info("Complete organisation and central review before generating code.")


def _render_organised_results(analysis: AnalysisResult) -> None:
    standardized = st.session_state.get("qa_standardized_cases") or ()
    incomplete = analysis.incomplete_case_report
    duplicate_groups = analysis.duplicate_report
    status_counts: dict[str, int] = {}
    for finding in analysis.coverage_report:
        label = finding.status.value
        status_counts[label] = status_counts.get(label, 0) + 1
    render_metrics((
        ("Test cases", analysis.total_test_cases),
        ("Incomplete", len(incomplete)),
        ("Duplicate matches", len(duplicate_groups)),
        ("Modules / screens", f"{len(analysis.module_statistics)} / {len(analysis.screen_analyses)}"),
    ))
    tabs = st.tabs(("Original & Standardized", "Incomplete", "Duplicates", "Coverage", "Suggestions"))
    with tabs[0]:
        st.caption("Original values are retained alongside a formatting-only standardized representation.")
        render_table([{
            "Source filename": item.source_filename,
            "Worksheet": item.worksheet_name,
            "Excel row": item.excel_row_number,
            "Test Case ID": item.original_test_case_id or "",
            "Original scenario": item.original_scenario or "",
            "Standardized title": item.title or "",
            "Preconditions": item.preconditions or "",
            "Test steps": item.test_steps or "",
            "Expected result": item.expected_result or "",
            "Modified fields": ", ".join(item.modified_fields),
            "Missing fields": ", ".join(item.missing_fields),
        } for item in standardized], empty_message="Standardisation has not produced any records.")
    with tabs[1]:
        render_table([{
            "Source filename": item.test_case_reference.source_filename,
            "Worksheet": item.test_case_reference.worksheet_name,
            "Excel row": item.test_case_reference.original_row_number,
            "Test Case ID": item.test_case_reference.original_test_case_id or "",
            "Scenario": item.scenario or "",
            "Issue": item.issue,
            "Severity": item.severity.value,
            "Reason": item.reason,
        } for item in incomplete], empty_message="No incomplete-case findings were reported.")
    with tabs[2]:
        render_table([{
            "First source": _reference_label(item.first_test_case_reference),
            "Second source": _reference_label(item.second_test_case_reference),
            "Similarity": f"{item.similarity_score:.1%}",
            "Match": item.match_category.value,
            "Explanation": item.explanation,
            "Recommendation": item.review_recommendation,
        } for item in duplicate_groups], empty_message="No potential duplicate matches were reported.")
    with tabs[3]:
        render_metrics(tuple((key, status_counts.get(key, 0)) for key in (
            "Covered", "Possibly Covered", "Not Evident", "Not Applicable", "Needs Review",
        )))
        render_table([{
            "Module": item.module_name or "",
            "Screen": item.screen_name or "",
            "Category": item.coverage_category,
            "Status": item.status.value,
            "Related source rows": "; ".join(_reference_label(ref) for ref in item.matching_test_case_references),
            "Explanation": item.explanation,
            "Manual review": item.manual_verification_required,
        } for item in analysis.coverage_report], empty_message="No coverage findings were reported.")
    with tabs[4]:
        _render_suggestions()


def _render_suggestions() -> None:
    improvement = st.session_state.get("qa_improvement_result")
    rewrite = st.session_state.get("qa_rewrite_result")
    scenarios = st.session_state.get("qa_scenario_result")
    rows = []
    if improvement:
        for item in improvement.suggestions:
            suggestion = item.suggestion
            rows.append({
                "Type": "Improvement", "Source": _reference_label(suggestion.source_reference),
                "Field": suggestion.field_name, "Original": suggestion.original_value or "",
                "Suggestion": suggestion.suggested_value or "", "Reason": suggestion.explanation,
                "Status": "Pending Review",
            })
    if rewrite:
        for item in rewrite.suggestions:
            suggestion = item.suggestion
            rows.append({
                "Type": "AI Rewrite", "Source": _reference_label(suggestion.source_reference),
                "Field": suggestion.field.value, "Original": suggestion.original_value,
                "Suggestion": suggestion.rewritten_value, "Reason": suggestion.explanation,
                "Status": "Pending Review",
            })
    if scenarios:
        for item in scenarios.suggestions:
            suggestion = item.suggestion
            source = "; ".join(_reference_label(ref) for ref in suggestion.evidence)
            rows.append({
                "Type": "Missing scenario", "Source": source,
                "Field": suggestion.coverage_category, "Original": "",
                "Suggestion": suggestion.scenario, "Reason": suggestion.explanation,
                "Status": "Pending Review",
            })
    render_table(rows, empty_message="No improvement or AI suggestions were generated. AI operations require explicit opt-in.")
    for operation, message in st.session_state.get(SUGGESTION_ERRORS, {}).items():
        if operation in {"rewrite", "scenarios", "workspace"} and message:
            st.warning(safe_display_text(message))


def _render_website_url() -> None:
    configuration = st.session_state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    with st.expander("Optional automation configuration", expanded=False):
        render_automation_configuration_panel(show_heading=False, expanded=False)
    configuration = st.session_state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    environment_id = None
    if configuration.environments:
        options = {item.environment_id: item.name for item in configuration.environments}
        environment_id = st.selectbox(
            "Environment", tuple(options),
            format_func=lambda value: f"{options[value]} ({value})",
            key="qa_unified_environment",
        )
    url = st.text_input(
        "Website URL", key=WEBSITE_URL_WIDGET,
        placeholder="https://example.test",
        help="The URL is checked against a configured exact host policy when a verified registry is supplied.",
    )
    if st.button("Continue", key="qa_website_continue", type="primary"):
        message = _validate_url_and_store(url, configuration, environment_id)
        if message:
            st.error(message)
        else:
            context = st.session_state.get(WEBSITE_URL_CONTEXT) or {}
            if context.get("automation_allowed"):
                st.success("URL accepted by the selected environment host policy. Verified pages and locators are still required.")
            else:
                st.info("URL syntax is valid. No verified environment/locator registry is configured, so automation cases remain Needs Configuration.")
    context = _current_url_context(configuration, environment_id)
    if context is None and url:
        st.caption("Select Continue to validate this URL; it will not be treated as an approved automation target before then.")


def _validate_url_and_store(url: str, configuration, environment_id: str | None, *, state=None) -> str | None:
    state = st.session_state if state is None else state
    previous = state.get(WEBSITE_URL_CONTEXT)
    if isinstance(previous, dict) and (
        previous.get("url_hash") != hashlib.sha256(url.encode("utf-8")).hexdigest()
        or previous.get("configuration_fingerprint") != configuration_fingerprint(configuration)
        or previous.get("environment_id") != environment_id
    ):
        _invalidate_for_url_change(state)
    if not _valid_url_syntax(url):
        _invalidate_for_url_change(state)
        return "Enter a valid HTTP(S) URL without credentials, query parameters, or a fragment."
    config_fingerprint = configuration_fingerprint(configuration)
    context = {
        "url_hash": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "configuration_fingerprint": config_fingerprint,
        "environment_id": environment_id,
        "automation_allowed": False,
        "environ": {},
    }
    if configuration.environments:
        profile = next((item for item in configuration.environments if item.environment_id == environment_id), None)
        if profile is None:
            return "Select a configured environment before continuing."
        try:
            resolve_environment(
                configuration, environment_id,
                environ={profile.base_url_environment_variable: url},
            )
        except AutomationConfigurationError:
            _invalidate_for_url_change(state)
            return "This URL is not permitted by the selected environment's host policy."
        context["automation_allowed"] = True
        context["environ"] = {profile.base_url_environment_variable: url}
    state[WEBSITE_URL_CONTEXT] = context
    return None


def _valid_url_syntax(value: str) -> bool:
    try:
        parsed = urlsplit(value.strip())
        _ = parsed.port
        return bool(
            value and not any(char.isspace() or ord(char) < 32 for char in value)
            and parsed.scheme in {"http", "https"} and parsed.hostname
            and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment
        )
    except (ValueError, AttributeError):
        return False


def _current_url_context(configuration, environment_id: str | None, *, state=None):
    state = st.session_state if state is None else state
    context = state.get(WEBSITE_URL_CONTEXT)
    value = state.get(WEBSITE_URL_WIDGET, "")
    if not isinstance(context, dict) or not value:
        return None
    if context.get("url_hash") != hashlib.sha256(value.encode("utf-8")).hexdigest():
        _invalidate_for_url_change(state)
        return None
    if context.get("configuration_fingerprint") != configuration_fingerprint(configuration):
        _invalidate_for_url_change(state)
        return None
    if context.get("environment_id") != environment_id:
        _invalidate_for_url_change(state)
        return None
    return context


def _invalidate_for_url_change(state) -> None:
    """Discard plans and scripts when their accepted target context is stale."""
    invalidate_automation_state(state)
    state["qa_unified_readiness"] = None
    state[WEBSITE_URL_CONTEXT] = None


def _render_script_generation() -> None:
    cases = tuple(st.session_state.get("qa_standardized_cases") or ())
    if not cases:
        st.info("Standardized test cases are required before automation can be assessed.")
        return
    configuration = st.session_state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    environment_id = st.session_state.get("qa_unified_environment")
    context = _current_url_context(configuration, environment_id)
    service = get_review_service()
    eligibility = assess_automation_readiness(cases, service)
    approved_keys = {item.source_reference.key for item in eligibility.assessments}
    approved_cases = tuple(case for case in cases if (
        case.source_filename, case.worksheet_name, case.excel_row_number
    ) in approved_keys)

    st.caption(f"Central approval: {len(approved_cases)} of {len(cases)} standardized source rows are currently approved.")
    if eligibility.ineligible_cases:
        with st.expander("Cases excluded from automation", expanded=False):
            render_table([{
                "Status": item.status.value,
                "Source filename": item.source_identity.source_filename,
                "Worksheet": item.source_identity.worksheet_name,
                "Excel row": item.source_identity.excel_row_number,
                "Reason": item.explanation,
            } for item in eligibility.ineligible_cases])

    if context and context.get("automation_allowed") and configuration.environments and approved_cases:
        st.caption("Map source steps only to existing verified pages and locator references. No selectors or workflows are inferred.")
        for case in approved_cases:
            _render_case_mapping(case, configuration, environment_id)

    if st.button("Generate Playwright Code", type="primary", key="qa_generate_playwright_code"):
        if not context:
            st.warning("Enter a website URL and select Continue before requesting automation readiness.")
            return
        if not context.get("automation_allowed"):
            _show_needs_configuration(cases, service)
            return
        if not approved_cases:
            st.warning("No centrally approved standardized cases are eligible for automation planning.")
            return
        mappings = _collect_mappings(approved_cases, configuration, environment_id)
        try:
            assessment = assess_for_state(
                st.session_state, service, environment_id=environment_id,
                mappings=mappings, environ=context["environ"],
            )
            st.session_state["qa_unified_readiness"] = assessment
            planning = plan_for_state(
                st.session_state, service, environment_id=environment_id,
                environ=context["environ"],
            )
            st.session_state[AUTOMATION_PLANNING_RESULT] = planning
            generated = generate_for_state(st.session_state, service)
            records = validate_for_state(st.session_state, service)
            st.success(f"Generated {len(generated.scripts)} script(s); static validation and current provenance checks completed. Scripts were not executed.")
            if generated.exclusions:
                st.warning(f"{len(generated.exclusions)} plan(s) were excluded by script generation safety checks.")
        except (AutomationStudioError, ScriptExportUIError, ValueError, OSError):
            st.error("Automation generation stopped because configuration, approval, source, or provenance checks failed. Review the current blockers and try again.")

    readiness = st.session_state.get("qa_unified_readiness")
    if readiness is not None:
        _render_readiness(readiness)
    planning = st.session_state.get(AUTOMATION_PLANNING_RESULT)
    if planning is not None and planning.exclusions:
        st.subheader("Cases needing configuration or review")
        render_table([{
            "Source filename": item.source_identity.source_filename,
            "Worksheet": item.source_identity.worksheet_name,
            "Excel row": item.source_identity.excel_row_number,
            "Readiness": item.readiness_status.value if item.readiness_status else "Needs Review",
            "Reason": item.explanation,
        } for item in planning.exclusions])
    _render_validated_scripts(service)


def _show_needs_configuration(cases, service: ReviewQueueService) -> None:
    try:
        result = assess_for_state(
            st.session_state, service, environment_id=None, mappings={},
        )
        st.session_state["qa_unified_readiness"] = result
        _render_readiness(result)
    except AutomationStudioError:
        st.info("These cases remain Needs Configuration until a verified environment, page, locator and required data references are supplied.")


def _render_readiness(result) -> None:
    st.subheader("Automation readiness")
    render_table([{
        "Status": item.status.value,
        "Source filename": item.source_reference.source_filename,
        "Worksheet": item.source_reference.worksheet_name,
        "Excel row": item.source_reference.original_row_number,
        "Scenario": item.source_reference.original_scenario or "",
        "Blockers": len(item.blockers),
        "Mapped steps": item.mapped_step_count,
    } for item in result.assessments], empty_message="No approved cases have readiness results.")
    for item in result.assessments:
        with st.expander(
            f"{safe_display_text(item.source_reference.source_filename)} · "
            f"{safe_display_text(item.source_reference.worksheet_name)} · "
            f"row {item.source_reference.original_row_number} · {item.status.value}"
        ):
            render_table([{
                "Issue": finding.code,
                "Explanation": finding.explanation,
                "Step": finding.step_number or "",
                "Evidence": "; ".join(finding.evidence),
            } for finding in item.findings], empty_message="No findings were reported.")


def _render_validated_scripts(service: ReviewQueueService) -> None:
    generated = st.session_state.get(SCRIPT_GENERATION_RESULT)
    if generated is None:
        return
    try:
        records = validate_for_state(st.session_state, service)
    except (ScriptExportUIError, ValueError, OSError):
        st.warning("Generated code is hidden because current approval or provenance could not be revalidated.")
        return
    if not records:
        st.info("No scripts passed generation checks.")
        return
    st.caption("Code is generated and statically validated. It has not been executed and no browser has been launched.")
    for record in records:
        identity = record.script.source_identity
        trace = f"{identity.source_filename} · {identity.worksheet_name} · row {identity.excel_row_number}"
        with st.expander(f"{record.script.filename} · {trace}", expanded=record.is_valid):
            if record.is_valid:
                st.success("AST validation and live approval/configuration provenance passed.")
                st.code(record.script.content, language="python")
                st.download_button(
                    "Download validated script", data=record.script.content.encode("utf-8"),
                    file_name=record.script.filename, mime="text/x-python",
                    key=f"qa_download_{record.script.sha256[:16]}",
                )
            else:
                st.error("This script did not pass validation and cannot be downloaded.")
                render_table([{
                    "Code": issue.code, "Issue": issue.message,
                    "Line": issue.line_number or "",
                } for issue in (*record.validation.issues, *record.provenance_issues)])


def _reference_label(reference) -> str:
    return f"{reference.source_filename} · {reference.worksheet_name} · row {reference.original_row_number}"
