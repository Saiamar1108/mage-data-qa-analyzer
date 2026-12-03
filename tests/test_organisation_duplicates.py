"""Priority 'P' recognition, merged-cell screens, duplicate precision and summary."""

from io import BytesIO

import openpyxl
import pytest

from src.qa_analyst.analysis.duplicate_detector import detect_potential_duplicates
from src.qa_analyst.analysis.results import DuplicateMatchCategory
from src.qa_analyst.analysis.rules import DuplicateRules
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.ingestion.data_validator import validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file
from src.qa_analyst.analysis.organisation_engine import priority_class
from src.qa_analyst.ui.analysis_controller import WORKSPACE_ANALYSIS_CONFIG, organisation_summary


def _workbook(rows, merges=()) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Framework"
    sheet.append(["Test Scenarios", "Screen Name", "Priority"])
    for row in rows:
        sheet.append(list(row))
    for merged in merges:
        sheet.merge_cells(merged)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _cases(rows, merges=()):
    workbook = read_source_file(BytesIO(_workbook(rows, merges)), "Framework.xlsx")
    return workbook, validate_workbook(workbook).cases


@pytest.mark.parametrize("value", ["P", "p", "  P  ", "P "])
def test_priority_p_is_recognised_and_never_missing(value):
    _, cases = _cases([("Login with valid details", "user", value)])
    case = cases[0]
    assert case.priority.casefold() == "p"
    assert not any("priority" in issue.casefold() for issue in case.validation_issues)
    analysis = analyze_test_cases(cases, WORKSPACE_ANALYSIS_CONFIG)
    assert not any(item.issue_code == "missing_priority" for item in analysis.incomplete_case_report)
    assert case.original_data["Priority"] == value


def test_blank_priority_means_optional_and_is_never_a_missing_priority_error():
    _, cases = _cases([
        ("Login with valid details", "user", "P"),
        ("Create a user account", "user", None),
        ("Delete a user account", "user", "   "),
    ])
    assert [case.priority for case in cases] == ["P", None, None]
    assert not any("priority" in issue.casefold() for case in cases for issue in case.validation_issues)
    assert [case.validation_status.value for case in cases] == ["Valid", "Valid", "Valid"]
    analysis = analyze_test_cases(cases, WORKSPACE_ANALYSIS_CONFIG)
    assert not any(item.issue_code == "missing_priority" for item in analysis.incomplete_case_report)
    assert [priority_class(case.priority) for case in cases] == ["Mandatory", "Optional", "Optional"]
    assert cases[1].original_data["Priority"] is None
    assert cases[2].original_data["Priority"] is None  # importer stores whitespace-only cells as empty


def test_merged_screen_cells_apply_to_covered_rows_but_spacer_rows_stay_empty():
    workbook, cases = _cases(
        [
            ("Add license", "License", "P"),
            ("Add an invalid license key", None, None),
            ("Remove an expired license", None, None),
            ("Spacer scenario", "Role", None),
            (None, None, None),
            ("Assign a role", "Role", "P"),
        ],
        merges=("B2:B4", "A5:A6", "B5:B6"),
    )
    assert [(case.source_row_number, case.screen_name) for case in cases] == [
        (2, "License"), (3, "License"), (4, "License"), (5, "Role"), (7, "Role"),
    ]
    assert workbook.worksheets[0].merged_cell_fills == ((3, "Screen Name"), (4, "Screen Name"))
    assert workbook.worksheets[0].empty_row_numbers == (6,)
    assert cases[1].priority is None
    assert any("merged" in warning for warning in workbook.warnings)


def test_exact_duplicates_are_found_within_and_across_screens():
    _, cases = _cases([
        ("Login to Mage UI - valid details", "user", "P"),
        ("login to mage UI  valid details!", "user", None),
        ("Login to Mage UI - valid details", "Role", None),
    ])
    result = detect_potential_duplicates(cases, DuplicateRules(compare_across_screens=True))
    assert [item.match_category for item in result.findings] == [DuplicateMatchCategory.EXACT_DUPLICATE] * 2
    assert {item.second_test_case_reference.original_row_number for item in result.findings} == {3, 4}
    explanations = " ".join(item.explanation for item in result.findings)
    assert "same screen" in explanations and "different screens" in explanations


def test_near_duplicates_with_slightly_different_wording_are_reported_with_reasons():
    _, cases = _cases([
        ("Verify Wizard Translator screen should open", "Translator", None),
        ("Wizard Translator screen opens", "Translator", None),
        ("Create new users with required fields", "user", None),
        ("Add new user with the required fields", "Role", None),
    ])
    findings = detect_potential_duplicates(cases, DuplicateRules(compare_across_screens=True)).findings
    pairs = {(item.first_test_case_reference.original_row_number,
              item.second_test_case_reference.original_row_number): item for item in findings}
    assert set(pairs) == {(2, 3), (4, 5)}
    assert all(item.match_category is not DuplicateMatchCategory.EXACT_DUPLICATE for item in findings)
    assert "across different screens" in pairs[(4, 5)].explanation
    assert "similar" in pairs[(2, 3)].explanation


@pytest.mark.parametrize("first, second", [
    ("Testing login to Mage UI - Valid details", "Testing login to Mage UI - Invalid details"),
    ("User creation with roles assigned", "User creation without roles assigned"),
    ("Enable the masking policy toggle", "Disable the masking policy toggle"),
    ("Create Repository with combination Manual + Main + Same + Case",
     "Create Repository with combination File + Main + Same + Case"),
    ("iScramble product license with available modules", "iMask product license with available modules"),
    ("Upload 500 records into the table", "Upload 1000 records into the table"),
])
def test_different_scenarios_are_not_marked_as_duplicates(first, second):
    _, cases = _cases([(first, "Screen", None), (second, "Screen", None)])
    assert detect_potential_duplicates(cases, DuplicateRules(compare_across_screens=True)).findings == ()


def test_organisation_summary_groups_by_screen_and_counts_results():
    _, cases = _cases([
        ("Login to Mage UI", "user", "P"),
        ("Login to Mage UI", "User", None),
        ("Create a repository", "Repository", "P"),
        ("Delete the license key", None, "P"),
    ])
    analysis = analyze_test_cases(cases, WORKSPACE_ANALYSIS_CONFIG)
    summary = organisation_summary(analysis, cases)
    assert summary["total"] == 4
    assert summary["screens"] == 2 and summary["has_blank_screen"]
    assert (summary["exact_duplicates"], summary["potential_duplicates"], summary["unique"]) == (1, 0, 2)
    assert (summary["mandatory"], summary["optional"]) == (3, 1)
    assert summary["missing_by_field"] == {"Test Scenarios": 0, "Screen Name": 1}
    assert summary["missing_required_rows"] == 1
    labels = [label for label, _ in summary["groups"]]
    assert labels == ["Repository", "user", "(No screen name)"]
    user_rows = [row for _, rows in dict(summary["groups"])["user"] for row in rows]
    assert [(row["Excel row"], row["Duplicate status"]) for row in user_rows] == [(2, "Exact duplicate"), (3, "Exact duplicate")]
    assert cases[1].original_data["Screen Name"] == "User"
