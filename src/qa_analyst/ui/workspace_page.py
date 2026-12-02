"""Single-page, step-by-step workspace over existing Streamlit workflow pages."""

from __future__ import annotations

import streamlit as st

from src.qa_analyst.ui.analysis_controller import current_analysis_from_state
from src.qa_analyst.ui.analysis_dashboard_page import render_analysis_dashboard
from src.qa_analyst.ui.automation_studio_page import render_automation_studio_page
from src.qa_analyst.ui.coverage_analysis_page import render_coverage_analysis_page
from src.qa_analyst.ui.excel_upload_page import render_excel_upload
from src.qa_analyst.ui.review_page import render_review_page
from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    AUTOMATION_CONFIGURATION,
    AUTOMATION_PLANNING_RESULT,
    REVIEW_QUEUE_ITEMS,
    STANDARDIZED_CASES,
    UPLOAD_VALIDATION,
    WORKSPACE_STAGE,
    WORKSPACE_AUTOMATION_VIEW,
    initialize_session_state,
    SCRIPT_VALIDATION_REPORT,
)
from src.qa_analyst.ui.standardisation_page import render_standardisation_page


_STAGES = (
    "Upload Test Cases",
    "Analyse Test Cases",
    "Organise & Improve",
    "Review & Approve",
    "Generate Playwright Scripts",
)
_STAGE_RENDERERS = {
    "Upload Test Cases": render_excel_upload,
    "Organise & Improve": render_standardisation_page,
    "Review & Approve": render_review_page,
}
_ANALYSIS_VIEW = "qa_workspace_analysis_view"


def render_workspace_page() -> None:
    """Render one workflow stage at a time without rerunning hidden stages."""
    initialize_session_state(st.session_state)
    st.subheader("AI QA Workspace")
    st.caption("Work through the five stages. Results stay in this browser session and downstream services recheck approval and provenance.")

    _render_progress()
    selected = st.radio(
        "Workflow stage",
        _STAGES,
        key=WORKSPACE_STAGE,
        horizontal=True,
        label_visibility="collapsed",
    )
    st.divider()

    if selected == "Analyse Test Cases":
        analysis_view = st.radio(
            "Analysis view",
            ("Overview & Findings", "Coverage Analysis"),
            key=_ANALYSIS_VIEW,
            horizontal=True,
        )
        if analysis_view == "Coverage Analysis":
            render_coverage_analysis_page()
        else:
            render_analysis_dashboard()
    elif selected == "Generate Playwright Scripts":
        _render_automation_stage()
    else:
        _STAGE_RENDERERS[selected]()


def _render_progress() -> None:
    validation = st.session_state.get(UPLOAD_VALIDATION)
    upload_ready = bool(
        st.session_state.get(ACTIVE_UPLOAD)
        and validation is not None
        and getattr(validation, "error_message", None) is None
        and getattr(validation, "validation", None) is not None
    )
    analysis_ready = current_analysis_from_state(st.session_state) is not None
    standardized_ready = st.session_state.get(STANDARDIZED_CASES) is not None
    review_ready = bool(st.session_state.get(REVIEW_QUEUE_ITEMS))
    automation_ready = bool(
        st.session_state.get(AUTOMATION_PLANNING_RESULT)
        or st.session_state.get(SCRIPT_VALIDATION_REPORT)
    )
    completed = sum((upload_ready, analysis_ready, standardized_ready, review_ready, automation_ready))
    st.progress(completed / len(_STAGES), text=f"Workflow progress · {completed} of {len(_STAGES)} stages have results")

    if not upload_ready:
        st.info("Next: upload and validate a test-case file. Later stages will explain any missing prerequisites.")
    elif not analysis_ready:
        st.info("Next: run analysis on the validated upload. Analysis runs only when you select Run Analysis.")
    elif not standardized_ready:
        st.info("Next: standardize cases or generate reviewable suggestions in Organise & Improve.")
    elif not review_ready:
        st.info("Next: add suggestions to the central queue and review them. Automation requires current central approval.")
    else:
        st.caption("Review queue records are available. Automation configuration is optional; cases needing it remain blocked safely.")


def _render_automation_stage() -> None:
    selection = st.radio(
        "Automation workflow",
        ("Readiness & Action Planning", "Script Validation & Export"),
        key=WORKSPACE_AUTOMATION_VIEW,
        horizontal=True,
    )
    if not st.session_state.get(AUTOMATION_CONFIGURATION):
        st.info("Automation configuration is optional. Readiness and the rest of QA workflow remain available; website-dependent cases need configuration.")
    if selection == "Readiness & Action Planning":
        render_automation_studio_page()
    else:
        render_script_validation_export_page()
