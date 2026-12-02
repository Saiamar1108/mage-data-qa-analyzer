"""Static script inspection and safe export UI over Phase 6 services."""

from __future__ import annotations

import streamlit as st

from src.qa_analyst.automation.export_models import ScriptExportOrganization
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint
from src.qa_analyst.ui.automation_studio_controller import AutomationStudioError
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.review_controller import get_review_service
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.script_export_controller import (
    ScriptExportUIError,
    current_script_state,
    export_for_state,
    generate_for_state,
    require_script_inputs,
    validate_for_state,
)
from src.qa_analyst.ui.session_state import (
    SCRIPT_EXPORT_HISTORY,
    SCRIPT_GENERATION_RESULT,
    SCRIPT_LAST_EXPORT,
    SCRIPT_SOURCE_FINGERPRINT,
    SCRIPT_VALIDATION_REPORT,
)


def render_script_validation_export_page() -> None:
    """Show generated code for inspection, AST/provenance status, and safe export."""
    st.title("Script Validation & Export")
    st.caption("Generate, statically validate, inspect, and safely export approved Playwright scripts.")
    try:
        _imported, _cases, fingerprint, _planning, _configuration, environment_id = require_script_inputs(st.session_state)
    except (AutomationStudioError, ScriptExportUIError) as exc:
        st.info(str(exc))
        return

    if active_source_fingerprint(st.session_state) != fingerprint:
        st.session_state[SCRIPT_GENERATION_RESULT] = None
        st.session_state[SCRIPT_VALIDATION_REPORT] = None
        st.session_state[SCRIPT_SOURCE_FINGERPRINT] = None
        st.info("The upload changed. Re-run analysis, standardization, Automation Studio assessment and planning before continuing.")
        return

    st.write(f"**Source:** {safe_display_text(st.session_state['qa_active_upload']['filename'])} · **Environment:** {environment_id}")
    st.warning("Scripts are generated and statically validated for review. They are never executed here; no browser is launched.")
    service = get_review_service()

    generation, validations = current_script_state(st.session_state) or (None, None)
    if st.button("Generate Playwright Scripts", type="primary", key="qa_generate_playwright_scripts"):
        try:
            generation = generate_for_state(st.session_state, service)
            validations = None
            if generation.scripts:
                st.success(f"Generated {len(generation.scripts)} script(s); the backend AST validator accepted each generated source.")
            else:
                st.info("No scripts were generated. Review eligibility and validation exclusions below.")
        except ScriptExportUIError as exc:
            st.error(str(exc))

    if generation is None:
        st.info("Script generation has not been requested for the current action plan.")
        _render_export_history(st.session_state.get(SCRIPT_EXPORT_HISTORY, ()))
        return

    if generation.scripts:
        st.subheader("Generated scripts")
        render_metrics((
            ("Generated", len(generation.scripts)),
            ("Excluded plans", len(generation.exclusions)),
            ("Static validation", "Passed by generator"),
            ("Environment", environment_id),
        ))

    if generation.exclusions:
        st.subheader("Generation exclusions")
        render_table([{
            "Source filename": item.source_identity.source_filename,
            "Worksheet": item.source_identity.worksheet_name,
            "Excel row": item.source_identity.excel_row_number,
            "Issue": item.code,
            "Explanation": item.explanation,
        } for item in generation.exclusions])

    st.subheader("Static validation and provenance")
    try:
        # Recheck live approval/configuration provenance on every rerun before
        # showing code or enabling export; the exporter checks once more at write.
        validations = validate_for_state(st.session_state, service) if generation.scripts else ()
    except ScriptExportUIError as exc:
        validations = ()
        st.error(str(exc))
    if validations is None:
        st.info("Static validation and current approval/configuration provenance are rechecked before code display and export.")
    else:
        _render_validation_report(validations)
        if validations and all(record.is_valid for record in validations):
            _render_export_controls(service)
        elif validations:
            st.warning("One or more scripts are stale or invalid. Their code is hidden and export is disabled.")
    visible_records = tuple(record for record in (validations or ()) if record.is_valid)
    if generation.scripts and visible_records:
        _render_generated_code(visible_records)

    _render_export_history(st.session_state.get(SCRIPT_EXPORT_HISTORY, ()))


def _render_validation_report(records) -> None:
    rows = []
    for record in records:
        script = record.script
        issues = (*record.validation.issues, *record.provenance_issues)
        rows.append({
            "Script": script.filename,
            "Source filename": script.source_identity.source_filename,
            "Worksheet": script.source_identity.worksheet_name,
            "Excel row": script.source_identity.excel_row_number,
            "AST validation": "Valid" if record.validation.is_valid else "Invalid",
            "Approval/config provenance": "Valid" if not record.provenance_issues else "Invalid",
            "Issues": "; ".join(f"{item.code}: {item.message}" for item in issues),
        })
    render_table(rows, empty_message="No generated scripts are available for validation.")


def _render_export_controls(service) -> None:
    st.subheader("Export validated scripts")
    st.caption("The existing exporter repeats digest, AST, approval, snapshot, configuration, path, collision, and overwrite checks immediately before writing.")
    output_directory = st.text_input(
        "Export directory", value="output/playwright_scripts", key="qa_script_export_directory",
    )
    organization = st.selectbox(
        "Organize scripts by", (ScriptExportOrganization.MODULE, ScriptExportOrganization.TEST_CASE),
        format_func=lambda value: "Module" if value is ScriptExportOrganization.MODULE else "Source test case",
        key="qa_script_export_organization",
    )
    if st.button("Export Validated Scripts", type="primary", key="qa_export_validated_scripts"):
        try:
            result = export_for_state(
                st.session_state,
                service,
                output_directory=output_directory,
                organization=organization,
            )
            st.session_state[SCRIPT_LAST_EXPORT] = result
            exported = len(result.exported_entries)
            if exported:
                st.success(f"Exported {exported} script(s). Existing files were not overwritten.")
            else:
                st.warning("No files were exported. Review validation and export status below.")
        except ScriptExportUIError as exc:
            st.error(str(exc))
    last_export = st.session_state.get(SCRIPT_LAST_EXPORT)
    if last_export is not None:
        _render_export_result(last_export)


def _render_export_result(result) -> None:
    st.markdown(f"**Export result:** {len(result.exported_entries)} file(s) written · **Organization:** {result.organization.value}")
    render_table([{
        "Source filename": entry.source_identity.source_filename,
        "Worksheet": entry.source_identity.worksheet_name,
        "Excel row": entry.source_identity.excel_row_number,
        "File": entry.filename,
        "Validation": "Valid" if entry.is_valid else "Invalid",
        "Export": "Written" if entry.exported else "Not written",
        "Relative path": str(entry.relative_path) if entry.relative_path else "",
        "Details": "; ".join(issue.message for issue in entry.validation_issues)
                    or (entry.export_issue.message if entry.export_issue else ""),
    } for entry in result.entries], empty_message="No export entries were returned.")
    if result.issues:
        st.warning("; ".join(issue.message for issue in result.issues))


def _render_export_history(history) -> None:
    st.subheader("Export history for this session")
    if not history:
        st.info("No script export has been requested in this session.")
        return
    rows = []
    for index, result in enumerate(history, start=1):
        rows.append({
            "Request": index,
            "Directory": safe_display_text(str(result.output_directory)),
            "Organization": result.organization.value,
            "Scripts exported": len(result.exported_entries),
            "Entries": len(result.entries),
        })
    render_table(rows)


def _render_generated_code(records) -> None:
    st.subheader("Python code inspection")
    for record in records:
        script = record.script
        identity = script.source_identity
        with st.expander(
            f"{script.filename} · {identity.source_filename} · {identity.worksheet_name} · row {identity.excel_row_number}",
            expanded=False,
        ):
            st.caption(f"Test Case ID: {script.plan.source_reference.original_test_case_id or '(missing)'} · SHA-256: {script.sha256}")
            st.code(script.content, language="python", line_numbers=True)
