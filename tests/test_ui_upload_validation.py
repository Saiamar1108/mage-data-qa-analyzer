"""Offline tests for the upload adapter and session-scoped state."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    UPLOAD_VALIDATION,
    UPLOAD_WIDGET,
    UPLOADED_FILENAME,
    clear_upload_state,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.excel_upload_page import _validation_issue_rows
from src.qa_analyst.ui.upload_validation import validate_uploaded_file


def _xlsx_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Authentication"
    sheet.append((
        "Test Case ID", "Test Scenario", "Screen Name", "Priority",
        "Test Steps", "Expected Result", "Unmapped Note",
    ))
    sheet.append((
        "TC-1", "Valid login", "Login", "P1",
        "Open login page\nSubmit valid credentials", "Dashboard appears", "Original cell retained",
    ))
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _xls_bytes() -> bytes:
    xlwt = pytest.importorskip("xlwt")
    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("Legacy Login")
    rows = (
        ("Test Scenario", "Screen Name", "Priority", "Test Steps", "Expected Result"),
        ("Legacy login", "Login", "P1", "Open login page", "Dashboard appears"),
    )
    for row_index, row in enumerate(rows):
        for col_index, value in enumerate(row):
            sheet.write(row_index, col_index, value)
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize(
    ("filename", "content", "expected_worksheet"),
    [
        ("cases.xlsx", _xlsx_bytes, "Authentication"),
        ("legacy.xls", _xls_bytes, "Legacy Login"),
        (
            "cases.csv",
            lambda: b"Test Scenario,Screen Name,Priority,Test Steps,Expected Result\n"
            b"CSV login,Login,P1,Open login page,Dashboard appears\n",
            "CSV",
        ),
    ],
)
def test_supported_upload_formats_preserve_filename_row_and_source_cells(
    filename, content, expected_worksheet,
):
    data = content()
    stream = BytesIO(data)

    outcome = validate_uploaded_file(stream, filename)

    assert outcome.is_readable
    assert outcome.filename == filename
    assert outcome.file_size_bytes == len(data)
    assert outcome.worksheet_names == (expected_worksheet,)
    assert outcome.preview.total_records == 1
    case = outcome.validation.cases[0]
    assert case.source_filename == filename
    assert case.worksheet_name == expected_worksheet
    assert case.source_row_number == 2
    if filename == "cases.xlsx":
        assert case.original_data["Unmapped Note"] == "Original cell retained"


def test_invalid_workbook_returns_safe_clear_error_without_echoing_source(tmp_path):
    sentinel = "synthetic-sensitive-parser-sentinel"

    outcome = validate_uploaded_file(BytesIO(sentinel.encode()), "invalid.xlsx")

    assert not outcome.is_readable
    assert outcome.error_code == "invalid_file"
    assert "valid, unencrypted" in outcome.error_message
    assert sentinel not in outcome.error_message


def test_empty_file_has_specific_error():
    outcome = validate_uploaded_file(BytesIO(b""), "empty.csv")

    assert outcome.error_code == "empty_file"
    assert outcome.file_size_bytes == 0
    assert outcome.error_message == "The uploaded file is empty."


def test_unsupported_extension_is_rejected_before_parsing():
    outcome = validate_uploaded_file(BytesIO(b"some content"), "cases.pdf")

    assert outcome.error_code == "unsupported_extension"
    assert ".xlsx, .xls, or .csv" in outcome.error_message


def test_validation_diagnostics_do_not_echo_duplicate_ids_or_priority_values():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(("Test Case ID", "Test Scenario", "Screen Name", "Priority"))
    sheet.append(("sentinel-secret-id", "Login", "Login", "priority-secret-sentinel"))
    sheet.append(("sentinel-secret-id", "Logout", "Login", "P1"))
    stream = BytesIO()
    workbook.save(stream)

    outcome = validate_uploaded_file(BytesIO(stream.getvalue()), "duplicate.xlsx")
    issues = _validation_issue_rows(outcome.validation)
    displayed = repr(issues)

    assert "sentinel-secret-id" not in displayed
    assert "priority-secret-sentinel" not in displayed
    assert "Test case ID is duplicated" in displayed


def test_active_upload_and_validation_are_session_scoped_and_clearable():
    state = {}
    initialize_session_state(state)
    result = object()
    source = b"synthetic workbook bytes"

    store_active_upload(
        state, filename="cases.xlsx", content=source, validation=result,
    )
    state[UPLOAD_WIDGET] = "widget selection"

    assert state[ACTIVE_UPLOAD] == {
        "filename": "cases.xlsx",
        "size_bytes": len(source),
        "content": source,
    }
    assert state[UPLOADED_FILENAME] == "cases.xlsx"
    assert state[UPLOAD_VALIDATION] is result

    clear_upload_state(state)

    assert state[ACTIVE_UPLOAD] is None
    assert state[UPLOAD_VALIDATION] is None
    assert state[UPLOADED_FILENAME] is None
    assert UPLOAD_WIDGET not in state


def test_active_upload_rejects_non_binary_content():
    with pytest.raises(TypeError, match="must be bytes"):
        store_active_upload({}, filename="cases.xlsx", content="not bytes", validation=None)
