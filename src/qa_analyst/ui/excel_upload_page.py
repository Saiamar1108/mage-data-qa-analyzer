"""Streamlit page for explicit Excel/CSV upload validation."""

from __future__ import annotations

import json
from io import BytesIO

import streamlit as st

from src.qa_analyst.ingestion.column_detector import CANONICAL_LABELS
from src.qa_analyst.ingestion.data_validator import DataValidationResult
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    UPLOAD_VALIDATION,
    UPLOAD_WIDGET,
    clear_upload_state,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import UploadValidationOutcome, validate_uploaded_file


def render_excel_upload(*, show_title: bool = True) -> None:
    """Render upload controls and display only results from explicit validation."""
    if show_title:
        st.title("Excel Upload & Validation")
    st.caption("Upload a test case workbook to inspect its structure and source traceability.")

    with st.form("excel_upload_form", clear_on_submit=False):
        uploaded = st.file_uploader(
            "Choose an Excel or CSV file",
            type=["xlsx", "xls", "csv"],
            key=UPLOAD_WIDGET,
            help="Supported formats: .xlsx, .xls, and .csv",
        )
        submitted = st.form_submit_button("Validate uploaded file", type="primary")

    clear_col, _ = st.columns([1, 5])
    with clear_col:
        st.button("Clear upload", on_click=clear_upload_state, use_container_width=True)

    if submitted:
        if uploaded is None:
            st.warning("Choose a file before starting validation.")
            return
        with st.spinner("Reading and validating the uploaded file…"):
            content = uploaded.getvalue()
            outcome = validate_uploaded_file(uploaded, uploaded.name)
        store_active_upload(
            st.session_state,
            filename=uploaded.name,
            content=content,
            validation=outcome,
        )

    active_upload = st.session_state.get(ACTIVE_UPLOAD)
    outcome = st.session_state.get(UPLOAD_VALIDATION)
    if active_upload is None or not isinstance(outcome, UploadValidationOutcome):
        st.info("No file has been validated in this session yet.")
        return

    _render_outcome(active_upload, outcome)


def _render_outcome(active_upload: dict, outcome: UploadValidationOutcome) -> None:
    st.subheader("Uploaded file")
    st.write(f"**Filename:** {safe_display_text(active_upload['filename'])}")
    st.write(f"**File size:** {_format_size(active_upload['size_bytes'])}")

    if outcome.error_message:
        render_status("Failed")
        st.error(outcome.error_message)
        return

    result = outcome.validation
    preview = outcome.preview
    if result is None or preview is None:
        render_status("Failed")
        st.error("Validation did not produce a result. Clear the upload and try again.")
        return

    if preview.total_records == 0:
        status = "No Records"
    elif (result.issues or preview.total_incomplete_records or preview.total_needs_review_records):
        status = "Needs Review"
    else:
        status = "Validated"
    render_status(status)

    for warning in outcome.warnings:
        st.warning(safe_display_text(warning))

    render_metrics((
        ("Worksheets", preview.total_worksheets),
        ("Imported test cases", preview.total_records),
        ("Valid rows", preview.total_valid_records),
        ("Rows needing review", preview.total_incomplete_records + preview.total_needs_review_records),
    ))

    with st.expander("Worksheets", expanded=True):
        render_table(
            [{"Worksheet": name} for name in outcome.worksheet_names],
            empty_message="No worksheets were found.",
            height=None,
        )

    issues = _validation_issue_rows(result)
    with st.expander(f"Validation issues ({len(issues)})", expanded=bool(issues)):
        render_table(issues, empty_message="No validation issues were reported.")

    _render_mapping_resolution(active_upload, outcome)

    with st.expander("Imported test case preview", expanded=True):
        st.caption("Showing up to 100 imported rows. Source filename, worksheet, Excel row and original row values are retained.")
        render_table(
            _preview_rows(result),
            empty_message="The file was readable, but no test case rows were imported.",
        )


def _render_mapping_resolution(active_upload: dict, outcome: UploadValidationOutcome) -> None:
    """Let the operator choose one source column for each ambiguous field."""
    result = outcome.validation
    ambiguous = [
        (sheet, canonical, candidates)
        for sheet, detection in result.column_detections.items()
        for canonical, candidates in detection.suggestions.items()
    ]
    if not ambiguous:
        return
    st.markdown("**Resolve ambiguous columns**")
    st.caption("Several source columns match the same standard field. Choose the column to use; nothing is guessed.")
    with st.form("column_mapping_form"):
        choices: dict[tuple[str, str], str] = {}
        for sheet, canonical, candidates in ambiguous:
            choices[(sheet, canonical)] = st.selectbox(
                f"{safe_display_text(sheet)} – {CANONICAL_LABELS[canonical]}",
                options=list(candidates),
                key=f"column_mapping::{sheet}::{canonical}",
            )
        apply = st.form_submit_button("Apply column mapping")
    if not apply:
        return
    mappings = {sheet: dict(fields) for sheet, fields in outcome.manual_mappings.items()}
    for (sheet, canonical), column in choices.items():
        mappings.setdefault(sheet, {})[canonical] = column
    content = active_upload["content"]
    revalidated = validate_uploaded_file(BytesIO(content), active_upload["filename"], mappings)
    store_active_upload(
        st.session_state,
        filename=active_upload["filename"],
        content=content,
        validation=revalidated,
    )
    st.rerun()


def _validation_issue_rows(result: DataValidationResult) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for issue in result.issues:
        if issue.code == "worksheet_error":
            message = "This worksheet could not be read. Check its format."
        elif issue.code == "ambiguous_column_mapping":
            message = "Multiple source columns match a standard field; a mapping choice is needed."
        elif issue.code == "duplicate_test_case_id":
            message = "This test case ID occurs more than once; each source row remains separate."
        else:
            message = "A workbook validation issue was detected."
        rows.append({
            "Worksheet": issue.worksheet_name or "",
            "Excel row": issue.source_row_number or "",
            "Issue": issue.code,
            "Details": message,
        })

    for case in result.cases:
        for message in case.validation_issues:
            rows.append({
                "Worksheet": case.worksheet_name,
                "Excel row": case.source_row_number,
                "Issue": "row_validation",
                "Details": _safe_row_issue_message(message),
            })
    return rows


def _safe_row_issue_message(message: str) -> str:
    """Hide values interpolated by validation messages while preserving meaning."""
    normalized = message.casefold()
    if "test case id" in normalized and "duplicated" in normalized:
        return "Test case ID is duplicated in this workbook; source rows remain distinct."
    if normalized.startswith("priority value "):
        return "Priority value is not a recognized priority label."
    return message


def _preview_rows(result: DataValidationResult) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for case in result.cases[:100]:
        rows.append({
            "Source filename": case.source_filename,
            "Worksheet": case.worksheet_name,
            "Excel row": case.source_row_number,
            "Test Case ID": case.test_case_id or "",
            "Scenario": case.test_scenario or "",
            "Module": case.module or "",
            "Screen": case.screen_name or "",
            "Priority": case.priority or "",
            "Test Steps": case.test_steps or "",
            "Expected Result": case.expected_result or "",
            "Validation": case.validation_status.value,
            "Original row values": json.dumps(case.original_data, ensure_ascii=False, default=str),
        })
    return rows


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"
