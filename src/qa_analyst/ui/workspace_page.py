"""Single-page QA workflow composed from existing backend services."""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit

import streamlit as st

from src.qa_analyst.analysis.organisation_engine import OrganisationResult
from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    empty_automation_configuration,
    resolve_environment,
)
from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.automation.provenance import configuration_fingerprint
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.ui.analysis_controller import (
    active_source_fingerprint,
    DUPLICATE_DECISIONS,
    ORGANISATION_DECISIONS,
    ORGANISATION_RESULT,
    build_organisation_for_active_upload,
    current_analysis_from_state,
    organisation_summary,
    validated_cases_from_state,
)
from src.qa_analyst.ui.automation_studio_controller import assess_for_state
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.excel_upload_page import render_excel_upload
from src.qa_analyst.ui.review_controller import get_review_service
from src.qa_analyst.ui.review_page import render_review_page
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.codegen_controller import (
    CODEGEN_RECORDING,
    CodegenDraft,
    CodegenError,
    RecordingStatus,
    codegen_approval_is_current,
    discard_codegen_recording,
    is_local_codegen_target,
    refresh_codegen_recording,
    start_codegen_recording,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_ASSESSMENT_SIGNATURE,
    ORGANIZATION_ERROR,
    ORGANIZATION_SOURCE_FINGERPRINT,
    AUTOMATION_READINESS_RESULT,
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
    st.caption("Upload test cases, enter one website URL, and record a traceable Playwright Python draft.")

    st.header("1 · Upload Excel")
    render_excel_upload(show_title=False)
    cases = validated_cases_from_state(st.session_state)

    st.divider()
    st.header("2 · Organise Test Cases")
    st.markdown("**Organise & standardise the uploaded cases**")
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
    st.header("2 · Enter Website URL")
    if cases:
        _render_website_url()
    else:
        st.info("Validate an uploaded workbook before entering a website URL.")

    st.divider()
    st.header("3 · Generate Automation Code with Playwright Codegen")
    if organised:
        _render_codegen_workflow()
    else:
        st.info("Complete organisation and central review before generating code.")


def _render_organised_results(analysis: AnalysisResult) -> None:
    standardized = st.session_state.get("qa_standardized_cases") or ()
    incomplete = analysis.incomplete_case_report
    status_counts: dict[str, int] = {}
    for finding in analysis.coverage_report:
        label = finding.status.value
        status_counts[label] = status_counts.get(label, 0) + 1
    organisation = st.session_state.get(ORGANISATION_RESULT)
    if not isinstance(organisation, OrganisationResult):
        organisation = build_organisation_for_active_upload(st.session_state, analysis)
    summary = organisation_summary(
        analysis, validated_cases_from_state(st.session_state), organisation,
        st.session_state.get(ORGANISATION_DECISIONS) or {},
    )
    render_metrics((
        ("Total test cases", summary["total"]),
        ("Total screens", summary["screens"]),
        ("Scenario groups", summary["scenario_groups"]),
        ("Mandatory test cases", summary["mandatory"]),
    ))
    render_metrics((
        ("Exact duplicates", summary["exact_duplicates"]),
        ("Potential duplicates", summary["potential_duplicates"]),
        ("Semantic duplicates", summary["semantic_duplicates"]),
        ("Unique scenarios", summary["unique"]),
    ))
    st.caption(
        f"Priority 'P' = mandatory ({summary['mandatory']}); blank = optional ({summary['optional']}). "
        "Missing required fields — "
        + ", ".join(f"{label}: {count}" for label, count in summary["missing_by_field"].items())
        + f". {summary['related_pairs']} similar-but-different pairs (e.g. valid vs invalid) are listed separately. "
        "Groups, titles, merges and duplicate decisions are suggestions: original rows are never changed, merged or deleted."
        + (f" Gemini suggested groups for {organisation.ai_categorised} row(s); review them." if organisation.ai_categorised else "")
    )
    tabs = st.tabs((
        "By screen & group", "Duplicates", "Title suggestions", "Screen names",
        "Incomplete", "Original & Standardized", "Coverage", "Suggestions",
    ))
    with tabs[0]:
        for label, groups in summary["groups"]:
            count = sum(len(rows) for _, rows in groups)
            flagged = sum(1 for _, rows in groups for row in rows if row["Duplicate status"] != "Unique")
            with st.expander(
                f"{safe_display_text(label)} — {count} test case(s), {len(groups)} group(s), {flagged} with duplicate suggestions"
            ):
                group_tabs = st.tabs([f"{name} ({len(rows)})" for name, rows in groups])
                for group_tab, (_name, rows) in zip(group_tabs, groups):
                    with group_tab:
                        render_table(list(rows), empty_message="No test cases in this group.")
    with tabs[1]:
        st.caption(
            "Titles, steps and expected results are compared. Exact = same title (and same steps/results where present); "
            "near = slightly different wording; semantic = same objective with overlapping key terms; "
            "related but different = similar wording with a different objective (not a duplicate). Record a decision per pair; nothing is deleted or merged."
        )
        _render_decision_editor(summary["duplicates"], "duplicates", "Decision", options=DUPLICATE_DECISIONS)
    with tabs[2]:
        st.caption("Formatting-only proposals beside the original title. Approval records your choice; the source record is not overwritten.")
        _render_decision_editor(summary["title_suggestions"], "titles", "Approve")
    with tabs[3]:
        st.caption("Screen names that look like the same screen. Approving a merge only changes the grouping shown above.")
        _render_decision_editor(summary["screen_suggestions"], "screens", "Approve merge")
    with tabs[5]:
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
    with tabs[4]:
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
    with tabs[6]:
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
    with tabs[7]:
        _render_suggestions()


def _render_decision_editor(rows, bucket: str, column: str, *, options=None) -> None:
    """Editable approval column; decisions live in this session only."""
    if not rows:
        st.info("No suggestions of this type were found.")
        return
    import pandas as pd

    frame = pd.DataFrame(list(rows)).set_index("id")
    signature = hashlib.sha256("\0".join(frame.index).encode("utf-8")).hexdigest()[:12]
    config = {column: (
        st.column_config.SelectboxColumn(column, options=list(options), required=True)
        if options else st.column_config.CheckboxColumn(column)
    )}
    edited = st.data_editor(
        frame, key=f"qa_organisation_{bucket}_{signature}", hide_index=True,
        disabled=[name for name in frame.columns if name != column], column_config=config,
    )
    decisions = st.session_state.setdefault(ORGANISATION_DECISIONS, {})
    current = dict(decisions.get(bucket, {}))
    updated = {**current, **{str(index): value for index, value in edited[column].items()}}
    if updated != current:
        decisions[bucket] = updated
        st.session_state[ORGANISATION_DECISIONS] = decisions
        st.rerun()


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
    configuration = empty_automation_configuration()
    url = st.text_input(
        "Website URL", key=WEBSITE_URL_WIDGET,
        placeholder="https://example.test",
        help="Enter the URL once. It is retained in this Streamlit session and reused for the selected test case recording.",
    )
    if st.button("Continue", key="qa_website_continue", type="primary"):
        message = _validate_url_and_store(url, configuration, None)
        if message:
            st.error(message)
        else:
            context = st.session_state.get(WEBSITE_URL_CONTEXT) or {}
            if context.get("automation_allowed"):
                st.success("URL accepted by the selected environment host policy. Verified pages and locators are still required.")
            else:
                st.info("URL syntax is valid. External Codegen targets require explicit non-production authorization; generated recordings remain drafts for review.")
    context = _current_url_context(configuration, None)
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


def _render_codegen_workflow() -> None:
    """Record a non-production Playwright Codegen draft for one approved row."""
    cases = tuple(st.session_state.get("qa_standardized_cases") or ())
    if not cases:
        st.info("Organise the uploaded test cases before starting a recording.")
        return

    url = st.session_state.get(WEBSITE_URL_WIDGET, "")
    configuration = empty_automation_configuration()
    context = _current_url_context(configuration, None)
    draft = st.session_state.get(CODEGEN_RECORDING)
    current_fingerprint = active_source_fingerprint(st.session_state) or ""
    current_url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest() if url else ""
    if isinstance(draft, CodegenDraft) and (
        draft.source_fingerprint != current_fingerprint or draft.url_fingerprint != current_url_hash
    ):
        discard_codegen_recording(st.session_state)
        draft = None
        st.warning("The upload or URL changed. The previous recording was stopped and discarded.")

    if context is None:
        st.info("Enter a valid Website URL and select Continue before recording.")
        return

    service = get_review_service()
    eligibility = assess_automation_readiness(cases, service)
    approved_keys = {item.source_reference.key for item in eligibility.assessments}
    if isinstance(draft, CodegenDraft) and (
        draft.source_identity not in {
            SourceIdentity(*key) for key in approved_keys
        } or not codegen_approval_is_current(draft, service, configuration)
    ):
        discard_codegen_recording(st.session_state)
        draft = None
        st.warning("Central approval changed or its source snapshot is stale. The linked recording was discarded.")
    approved_cases = tuple(case for case in cases if (
        case.source_filename, case.worksheet_name, case.excel_row_number
    ) in approved_keys)
    draft_identity = draft.source_identity if isinstance(draft, CodegenDraft) else None
    rows = []
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        if identity == draft_identity and draft.status is RecordingStatus.DRAFT_READY:
            status = "Recorded draft — manual review required"
        elif identity in approved_keys:
            status = "Approved — needs recording"
        else:
            status = "Needs central approval"
        rows.append({
            "Status": status,
            "Source filename": case.source_filename,
            "Worksheet": case.worksheet_name,
            "Excel row": case.excel_row_number,
            "Test Case ID": case.original_test_case_id or "",
            "Scenario": case.title or case.original_scenario or "",
        })
    st.caption(f"Central approval: {len(approved_cases)} of {len(cases)} source rows are eligible for recording. Test Case IDs are display-only; row identity is authoritative.")
    render_table(rows, empty_message="No standardized cases are available for recording.")

    st.warning(
        "Playwright Codegen opens a headed browser and Inspector on the machine running Streamlit. "
        "Codegen records entered values into the draft. Use only non-sensitive test data; do not enter real passwords, tokens, or confidential data. "
        "This application does not execute the generated script."
    )
    try:
        local_target = is_local_codegen_target(url)
    except CodegenError as exc:
        st.error(str(exc))
        return
    authorized = False
    if not local_target:
        st.warning("External website recording is disabled by default. Production-marked hosts are always blocked.")
        authorized = st.checkbox(
            "I confirm this is an authorized non-production website and I will stay within its approved scope.",
            key=f"qa_codegen_authorized_{current_fingerprint}_{current_url_hash[:12]}",
        )
    safe_data = st.checkbox(
        "I will use non-sensitive test values during this recording.",
        key=f"qa_codegen_safe_data_{current_fingerprint}",
    )

    if approved_cases:
        case_by_identity = {
            SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number): case
            for case in approved_cases
        }
        identities = tuple(case_by_identity)
        chosen = st.selectbox(
            "Approved test case to record",
            identities,
            format_func=lambda identity: _case_option_label(case_by_identity[identity]),
            key=f"qa_codegen_case_{current_fingerprint}",
            disabled=isinstance(draft, CodegenDraft) and draft.status is RecordingStatus.RECORDING,
        )
    else:
        chosen = None
        st.info("Approve a standardized case through the central review controls above before linking a recording to it.")

    active = isinstance(draft, CodegenDraft) and draft.status is RecordingStatus.RECORDING
    can_start = bool(context and chosen and safe_data and (local_target or authorized) and not active)
    if st.button("Start Playwright Codegen", type="primary", key="qa_start_codegen", disabled=not can_start):
        try:
            draft = start_codegen_recording(
                st.session_state,
                url=url,
                source_identity=chosen,
                source_fingerprint=current_fingerprint,
                authorized_nonproduction=authorized,
                review_queue=service,
            )
        except CodegenError as exc:
            st.error(str(exc))
        else:
            if draft.status is RecordingStatus.RECORDING:
                st.success("Codegen started. Interact with the browser, then close the Inspector to finish recording.")
            elif draft.status is RecordingStatus.UNAVAILABLE:
                st.error(f"{draft.message} Install dependencies with `pip install -r requirements.txt` and Chromium with `python -m playwright install chromium`.")

    draft = st.session_state.get(CODEGEN_RECORDING)
    if isinstance(draft, CodegenDraft):
        if draft.status is RecordingStatus.RECORDING:
            st.info(draft.message)
            refresh_col, discard_col = st.columns(2)
            if refresh_col.button("Refresh captured code", key="qa_refresh_codegen"):
                refreshed = refresh_codegen_recording(st.session_state)
                if refreshed and refreshed.status is RecordingStatus.DRAFT_READY:
                    st.success("Recording finished and captured.")
                st.rerun()
            if discard_col.button("Stop and discard recording", key="qa_discard_codegen"):
                discard_codegen_recording(st.session_state)
                st.rerun()
            if draft.code:
                st.code(draft.code, language="python", line_numbers=True)
        elif draft.status is RecordingStatus.DRAFT_READY:
            _render_codegen_draft(draft)
        elif draft.status in {RecordingStatus.UNAVAILABLE, RecordingStatus.FAILED}:
            st.error(draft.message)

    pending_cases = tuple(case for case in cases if (
        case.source_filename, case.worksheet_name, case.excel_row_number
    ) not in approved_keys)
    if pending_cases:
        st.caption(f"{len(pending_cases)} case(s) still need central approval before they can be associated with a recording.")
    if approved_cases and not isinstance(draft, CodegenDraft):
        st.info("Approved cases are ready for recording. Cases without recordings remain marked as needing recording or manual completion.")


def _case_option_label(case) -> str:
    """Format a source-row-specific case label without using its ID as identity."""
    return (
        f"{safe_display_text(case.source_filename)} · {safe_display_text(case.worksheet_name)} · "
        f"row {case.excel_row_number} · {safe_display_text(case.title or case.original_scenario or '(No scenario)')}"
    )


def _render_codegen_draft(draft: CodegenDraft) -> None:
    identity = draft.source_identity
    st.subheader("Recorded Playwright Python draft")
    st.caption(
        f"Linked source: {safe_display_text(identity.source_filename)} · "
        f"{safe_display_text(identity.worksheet_name)} · row {identity.excel_row_number}. "
        "The recording is not centrally approved and is not the Phase 6 provenance-validated script format."
    )
    st.code(draft.code, language="python", line_numbers=True)
    validation = draft.validation
    if validation is None or not validation.is_valid:
        st.error("This draft did not pass the restricted Codegen static checks and cannot be downloaded.")
        if validation:
            for issue in validation.issues:
                st.warning(issue)
        return
    st.success("Restricted Codegen static checks passed. The script remains an unapproved draft and has not been executed.")
    identity_digest = hashlib.sha256(
        f"{identity.source_filename}\0{identity.worksheet_name}\0{identity.excel_row_number}".encode("utf-8")
    ).hexdigest()[:10]
    trace = " · ".join((identity.source_filename, identity.worksheet_name, f"row {identity.excel_row_number}"))
    trace = " ".join(trace.replace("\r", " ").replace("\n", " ").split())
    content = f"# Playwright Codegen draft — not approved or automatically executed.\n# Source: {trace}\n\n{draft.code}"
    st.download_button(
        "Download recorded draft",
        data=content.encode("utf-8"),
        file_name=f"test_case_row_{identity.excel_row_number}_{identity_digest}_codegen_draft.py",
        mime="text/x-python",
        key=f"qa_codegen_download_{draft.recording_id}",
    )


def _reference_label(reference) -> str:
    return f"{reference.source_filename} · {reference.worksheet_name} · row {reference.original_row_number}"


def _refresh_readiness_if_changed(mappings, mapping_signature_value, service, environment_id, context, *, force=False):
    """Retain the existing signature-aware assessment helper for automation callers."""
    if not mapping_signature_value:
        return
    if (not force and st.session_state.get(AUTOMATION_ASSESSMENT_SIGNATURE) == mapping_signature_value
            and st.session_state.get(AUTOMATION_READINESS_RESULT) is not None):
        return
    result = assess_for_state(
        st.session_state, service, environment_id=environment_id,
        mappings=mappings, environ=context["environ"],
    )
    st.session_state["qa_unified_readiness"] = result
    st.session_state[AUTOMATION_ASSESSMENT_SIGNATURE] = mapping_signature_value
