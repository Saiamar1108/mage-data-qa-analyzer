"""Offline tests for formatting-only case standardization and provenance."""

from copy import deepcopy

from src.qa_analyst.generation.standardizer import (
    StandardizationConfig,
    standardize_test_case,
    standardize_test_cases,
)
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus
from src.qa_analyst.models.standardized_case import StandardizedFieldStatus


def make_case(row: int, original_data: dict, *, fallback_id=None, scenario=None) -> ImportedTestCase:
    return ImportedTestCase(
        test_case_id=fallback_id,
        test_scenario=scenario,
        screen_name=None,
        module=None,
        priority=None,
        test_steps=None,
        expected_result=None,
        source_filename="synthetic_cases.xlsx",
        worksheet_name="Legacy Cases",
        source_row_number=row,
        validation_status=ValidationStatus.NEEDS_REVIEW,
        validation_issues=("Synthetic source issue.",),
        original_data=original_data,
    )


def complete_source(case_id="TC-1"):
    return {
        "Test Case ID": case_id,
        "Module": " Administration ",
        "Screen Name": " User Login ",
        "Test Scenario": "  Verify   login succeeds  ",
        "Preconditions": " User exists ",
        "Test Steps": "1. Open login\r\n\r\n2. Submit credentials",
        "Expected Result": "Dashboard is visible",
        "Priority": " P1 ",
        "Legacy Owner": "QA Team",
        "Custom Flag": 17,
    }


def test_complete_case_is_standardized_without_losing_original_fields_or_traceability():
    source = complete_source()
    before = deepcopy(source)
    standardized = standardize_test_case(make_case(12, source))

    assert standardized.test_case_id == "TC-1"
    assert standardized.module == "Administration"
    assert standardized.screen_name == "User Login"
    assert standardized.title == "Verify login succeeds"
    assert standardized.preconditions == "User exists"
    assert standardized.test_steps == "1. Open login\n\n2. Submit credentials"
    assert standardized.expected_result == "Dashboard is visible"
    assert standardized.priority == "P1"
    assert standardized.original_test_case_id == "TC-1"
    assert standardized.original_scenario == source["Test Scenario"]
    assert standardized.original_data == before
    assert standardized.original_data is not source
    assert standardized.traceability == ("synthetic_cases.xlsx", "Legacy Cases", 12)
    assert standardized.review_status == "Pending Review"
    assert standardized.source_validation_status is ValidationStatus.NEEDS_REVIEW
    assert standardized.source_validation_issues == ("Synthetic source issue.",)
    assert standardized.status_for("test_scenario") is StandardizedFieldStatus.PRESENT


def test_changes_are_field_specific_and_explain_formatting_only_edits():
    case = make_case(2, complete_source())
    standardized = standardize_test_case(case)

    assert set(standardized.modified_fields) == {
        "module", "screen_name", "test_scenario", "preconditions", "test_steps", "priority"
    }
    reasons = {change.field_name: change.reason for change in standardized.changes}
    assert "wording, capitalization, and punctuation were preserved" in reasons["test_scenario"]
    assert "without adding or removing instructions" in reasons["test_steps"]
    assert standardized.original_values["test_steps"] == complete_source()["Test Steps"]


def test_empty_source_cells_are_missing_but_absent_columns_are_not_provided():
    case = make_case(4, {
        "Test Case ID": "",
        "Module": "Accounts",
        "Screen Name": "Profile",
        "Test Scenario": "   ",
        "Preconditions": None,
        "Test Steps": None,
        "Expected Result": "Saved",
        "Priority": "",
    })
    standardized = standardize_test_case(case)

    assert standardized.test_case_id is None
    assert standardized.title is None
    assert set(standardized.missing_fields) == {"test_case_id", "test_scenario", "preconditions", "test_steps", "priority"}
    assert standardized.not_provided_fields == ()
    assert standardized.status_for("test_steps") is StandardizedFieldStatus.MISSING

    without_optional_columns = standardize_test_case(make_case(5, {
        "Test Scenario": "Open profile",
        "Screen Name": "Profile",
    }))
    assert "test_steps" in without_optional_columns.not_provided_fields
    assert "expected_result" in without_optional_columns.not_provided_fields
    assert "test_steps" not in without_optional_columns.missing_fields


def test_explicit_not_applicable_values_are_distinct_from_missing():
    standardized = standardize_test_case(make_case(6, {
        "Test Scenario": "View static content",
        "Screen Name": "About",
        "Preconditions": "Not Applicable",
        "Test Steps": "N/A",
        "Expected Result": "N/A",
    }))

    assert standardized.preconditions is None
    assert standardized.test_steps is None
    assert set(standardized.not_applicable_fields) == {"preconditions", "test_steps", "expected_result"}
    assert not set(standardized.not_applicable_fields) & set(standardized.missing_fields)
    assert {change.field_name for change in standardized.changes} >= {"preconditions", "test_steps"}


def test_custom_not_applicable_markers_are_configurable():
    standardized = standardize_test_case(
        make_case(7, {"Test Scenario": "Read help", "Expected Result": "—"}),
        StandardizationConfig(not_applicable_markers=("—",)),
    )

    assert standardized.expected_result is None
    assert standardized.status_for("expected_result") is StandardizedFieldStatus.NOT_APPLICABLE


def test_missing_ids_are_not_generated_or_rewritten():
    standardized = standardize_test_case(make_case(8, {"Test Scenario": "View settings"}))

    assert standardized.test_case_id is None
    assert standardized.original_test_case_id is None
    assert standardized.status_for("test_case_id") is StandardizedFieldStatus.NOT_PROVIDED


def test_duplicate_ids_remain_distinct_and_traceable_rows():
    source_one = {**complete_source("DUP-1"), "Test Scenario": "Open settings"}
    source_two = {**complete_source("DUP-1"), "Test Scenario": "Close settings"}
    results = standardize_test_cases([make_case(10, source_one), make_case(11, source_two)])

    assert len(results) == 2
    assert [case.test_case_id for case in results] == ["DUP-1", "DUP-1"]
    assert [case.excel_row_number for case in results] == [10, 11]
    assert [case.title for case in results] == ["Open settings", "Close settings"]


def test_unknown_columns_and_original_data_are_preserved():
    source = {**complete_source(), "Release Note": "Keep this unchanged", "Unmapped Metric": 42}
    source_before = deepcopy(source)
    standardized = standardize_test_case(make_case(14, source))

    assert standardized.unknown_columns == {
        "Legacy Owner": "QA Team",
        "Custom Flag": 17,
        "Release Note": "Keep this unchanged",
        "Unmapped Metric": 42,
    }
    assert standardized.original_data == source_before
    assert source == source_before


def test_ambiguous_source_columns_are_reported_without_guessing():
    standardized = standardize_test_case(make_case(15, {
        "Test Scenario": "First wording",
        "Title": "Second wording",
        "Screen Name": "Settings",
    }))

    assert standardized.title is None
    assert "test_scenario" in standardized.ambiguous_fields
    assert standardized.original_data["Test Scenario"] == "First wording"
    assert standardized.original_data["Title"] == "Second wording"


def test_combined_scenario_title_header_is_supported():
    standardized = standardize_test_case(make_case(17, {
        "Test Scenario / Title": "  Save   profile  ",
        "Screen Name": "Profile",
    }))

    assert standardized.title == "Save profile"
    assert standardized.status_for("test_scenario") is StandardizedFieldStatus.PRESENT


def test_empty_input_and_unknown_field_status_are_safe():
    assert standardize_test_cases([]) == ()
    standardized = standardize_test_case(make_case(16, {"Test Scenario": "View status"}))
    assert standardized.status_for("unknown") is StandardizedFieldStatus.NOT_PROVIDED
