"""Tests for deterministic row validation and preview summaries."""

from io import BytesIO

from openpyxl import Workbook

from src.qa_analyst.ingestion.data_validator import build_preview, validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file
from src.qa_analyst.models.imported_case import ValidationStatus


def workbook_bytes(sheets):
    workbook = Workbook()
    for index, (name, rows) in enumerate(sheets.items()):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        sheet.title = name
        for row in rows:
            sheet.append(row)
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def test_validation_preserves_normalized_values_original_data_and_source_location():
    source = workbook_bytes({
        "Users": [
            ["Test Case ID", "Test Scenarios", "Screen Name", "Priority", "Custom Field"],
            ["TC-1", "  Login works  ", " Users ", "P1", "preserve me"],
        ]
    })
    imported = validate_workbook(read_source_file(BytesIO(source), "input.xlsx"))

    case = imported.cases[0]
    assert case.test_case_id == "TC-1"
    assert case.test_scenario == "Login works"
    assert case.screen_name == "Users"
    assert case.source_filename == "input.xlsx"
    assert case.worksheet_name == "Users"
    assert case.source_row_number == 2
    assert case.original_data["Test Scenarios"] == "  Login works  "
    assert case.original_data["Custom Field"] == "preserve me"
    assert case.validation_status is ValidationStatus.VALID


def test_missing_scenario_and_optional_columns_are_reported_without_crashing():
    source = workbook_bytes({"Data": [["Screen", "Priority"], ["Users", "P1"]]})
    result = validate_workbook(read_source_file(BytesIO(source), "missing.xlsx"))

    assert len(result.cases) == 1
    assert result.cases[0].test_scenario is None
    assert result.cases[0].validation_status is ValidationStatus.INCOMPLETE
    assert any("Test scenario column" in message for message in result.cases[0].validation_issues)
    assert result.column_detections["Data"].mapping["screen_name"] == "Screen"
    assert result.preview().missing_value_summary["test_scenario"] == 1


def test_duplicate_ids_and_invalid_priorities_need_review():
    source = workbook_bytes({
        "Cases": [
            ["Test Case ID", "Scenario", "Screen", "Priority"],
            ["dup", "First", "Users", "P1"],
            ["DUP", "Second", "Users", "P1"],
            ["TC-3", "Third", "Roles", "whenever"],
        ]
    })
    result = validate_workbook(read_source_file(BytesIO(source), "ids.xlsx"))

    assert result.cases[0].validation_status is ValidationStatus.NEEDS_REVIEW
    assert result.cases[1].validation_status is ValidationStatus.NEEDS_REVIEW
    assert result.cases[2].validation_status is ValidationStatus.NEEDS_REVIEW
    assert sum(issue.code == "duplicate_test_case_id" for issue in result.issues) == 2


def test_manual_mapping_and_preview_counts():
    source = workbook_bytes({
        "Sheet A": [["Action", "Screen Name", "Priority"], ["Create user", "Users", "P"]],
        "Sheet B": [["Test Scenario", "Screen", "Priority"], ["Delete role", "Roles", "P2"]],
    })
    workbook = read_source_file(BytesIO(source), "manual.xlsx")
    result = validate_workbook(workbook, {"Sheet A": {
        "test_scenario": "Action"
    }})
    preview = build_preview(result)

    assert result.cases[0].test_scenario == "Create user"
    assert preview.total_worksheets == 2
    assert preview.total_records == 2
    assert preview.total_valid_records == 2
    assert preview.total_incomplete_records == 0
    assert preview.total_needs_review_records == 0
    assert preview.screen_names == ("Roles", "Users")
    assert preview.priority_distribution == {"P": 1, "P2": 1}
    assert preview.detected_column_mappings["Sheet A"]["test_scenario"] == "Action"


def test_empty_rows_are_counted_and_not_converted_to_records():
    source = workbook_bytes({"Rows": [
        ["Scenario", "Screen", "Priority"],
        ["One", "Users", "P1"],
        [None, None, None],
        ["Two", "Users", "P2"],
    ]})
    result = validate_workbook(read_source_file(BytesIO(source), "blank.xlsx"))
    preview = result.preview()
    assert len(result.cases) == 2
    assert preview.empty_row_count == 1
    assert [case.source_row_number for case in result.cases] == [2, 4]


def test_missing_expected_result_or_steps_when_present_marks_incomplete():
    source = workbook_bytes({
        "Details": [
            ["Scenario", "Screen", "Priority", "Test Steps", "Expected Result"],
            ["Login", "Users", "P1", None, "Dashboard is visible"],
        ]
    })
    result = validate_workbook(read_source_file(BytesIO(source), "details.xlsx"))
    case = result.cases[0]
    assert case.validation_status is ValidationStatus.INCOMPLETE
    assert "Test steps is missing." in case.validation_issues


def test_unexpected_text_field_type_needs_review_without_losing_original_value():
    source = workbook_bytes({
        "Data": [["Scenario", "Screen", "Priority"], [123, "Users", "P1"]]
    })
    result = validate_workbook(read_source_file(BytesIO(source), "types.xlsx"))
    case = result.cases[0]
    assert case.test_scenario == "123"
    assert case.original_data["Scenario"] == 123
    assert case.validation_status is ValidationStatus.NEEDS_REVIEW
    assert "Test scenario has an unexpected non-text value." in case.validation_issues


def test_mixed_valid_and_invalid_worksheets_keep_cases_and_report_sheet_error():
    source = workbook_bytes({
        "Valid": [["Scenario", "Screen", "Priority"], ["Login", "Users", "P1"]],
        "No header": [["A", "B"], ["x", "y"]],
    })
    result = validate_workbook(read_source_file(BytesIO(source), "mixed.xlsx"))
    preview = result.preview()
    assert preview.total_worksheets == 2
    assert preview.total_records == 1
    assert len(preview.worksheet_errors) == 1


def test_manual_mapping_for_an_unknown_worksheet_is_rejected():
    source = workbook_bytes({"Known": [["Scenario", "Screen", "Priority"], ["Login", "Users", "P1"]]})
    workbook = read_source_file(BytesIO(source), "known.xlsx")
    try:
        validate_workbook(workbook, {"Missing": {"test_scenario": "Scenario"}})
    except ValueError as exc:
        assert "unknown worksheets" in str(exc)
    else:
        raise AssertionError("Expected an unknown worksheet mapping to be rejected")
