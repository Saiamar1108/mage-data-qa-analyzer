"""Offline safety and traceability tests for the Phase 5.6 Excel exporter."""

from dataclasses import replace
from pathlib import Path

from openpyxl import load_workbook
import pytest

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.export import ExcelExportError, ExcelExportRequest
from src.qa_analyst.models.improvement import ImprovementItem, ImprovementSuggestion, ImprovementType
from src.qa_analyst.models.rewrite import RewriteField, RewriteItem, RewriteSuggestion
from src.qa_analyst.models.scenario_suggestion import (
    ScenarioSuggestion, ScenarioSuggestionItem, ScenarioSuggestionReview,
)
from src.qa_analyst.reporting import export_excel
from src.qa_analyst.reporting.workbook_writer import sanitize_worksheet_title
from tests.test_analysis_engine import make_case


def _make_service(tmp_path: Path) -> ReviewQueueService:
    return ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))


def _register_categories(service: ReviewQueueService, case):
    ref = case_reference(case)
    standardized = service.add_standardized_case(standardize_test_case(case))
    improvement = service.add_improvement(ImprovementItem(ImprovementSuggestion(
        "imp-1", ref, "test_steps", ImprovementType.CLARIFICATION_REQUIRED,
        None, None, "Steps are absent in the supplied row.",
    )))
    service.add_improvement(ImprovementItem(ImprovementSuggestion(
        "imp-pending", ref, "expected_result", ImprovementType.CLARIFICATION_REQUIRED,
        None, None, "Expected result was not supplied.",
    )))
    rewrite = service.add_rewrite(RewriteItem(RewriteSuggestion(
        "rewrite-1", ref, RewriteField.SCENARIO_TITLE, case.test_scenario,
        case.test_scenario, "Create a valid account", "Grammar only", (case.test_scenario,), 0.9,
    )))
    scenario = service.add_scenario(ScenarioSuggestionItem(
        ScenarioSuggestion("new-1", "Admin", "Users", "Boundary conditions",
                           "Review maximum supported name length", "Coverage candidate.", (ref,), 0.8),
        # ReviewQueueService persists a new item as Pending Review.
        ScenarioSuggestionReview("new-1"),
    ))
    service.approve(improvement.review_item_id, reviewer="qa", comment="Approved")
    service.approve(rewrite.review_item_id, reviewer="qa")
    service.approve(scenario.review_item_id, reviewer="qa")
    service.reject(standardized.review_item_id, "Formatting view needs a second review", reviewer="qa")
    return standardized, improvement, rewrite, scenario


def test_exports_all_categories_filters_approved_and_preserves_traceability(tmp_path):
    service = _make_service(tmp_path)
    case = make_case(7, "Create account with valid name")
    case = replace(case, original_data={**case.original_data, "Unknown Legacy Field": "keep me"})
    _standardized, improvement, rewrite, scenario = _register_categories(service, case)
    output = tmp_path / "review-report.xlsx"

    result = export_excel(ExcelExportRequest(output, (case,), service))

    workbook = load_workbook(output, data_only=False)
    assert workbook.sheetnames == [
        "Executive Summary", "Original Test Cases", "Analysis Findings", "Standardised Cases",
        "Approved Improvements", "Approved Rewrites", "Approved New Scenarios",
        "Review History", "Source Traceability",
    ]
    assert workbook["Original Test Cases"]["A2"].value == "synthetic.xlsx"
    raw_headers = [cell.value for cell in workbook["Original Test Cases"][1]]
    unknown_col = raw_headers.index("Original: Unknown Legacy Field") + 1
    assert workbook["Original Test Cases"].cell(2, unknown_col).value == "keep me"
    assert workbook["Standardised Cases"].max_row == 2
    assert workbook["Standardised Cases"]["Q2"].value == ReviewStatus.REJECTED.value
    for sheet in ("Approved Improvements", "Approved Rewrites", "Approved New Scenarios"):
        assert workbook[sheet].max_row == 2
        assert workbook[sheet]["A2"].value
    history = list(workbook["Review History"].iter_rows(min_row=2, values_only=True))
    assert any(row[4] == "status_changed" and row[6] == "Approved" for row in history)
    assert any(row[6] == "Rejected" for row in history)
    trace = list(workbook["Source Traceability"].iter_rows(min_row=2, values_only=True))
    assert len(trace) == 1
    assert trace[0][2] == 7 and trace[0][3] == case.test_case_id
    current_status = {item.review_item_id: item.status for item in service.list_queue()}
    assert current_status[_standardized.review_item_id] is ReviewStatus.REJECTED
    assert current_status[improvement.review_item_id] is ReviewStatus.APPROVED
    assert current_status[rewrite.review_item_id] is ReviewStatus.APPROVED
    assert current_status[scenario.review_item_id] is ReviewStatus.APPROVED
    assert dict(result.sheet_row_counts)["Approved New Scenarios"] == 1
    workbook.close()


def test_duplicate_case_ids_remain_distinct_by_source_row_and_formula_is_literal(tmp_path):
    service = _make_service(tmp_path)
    first = make_case(3, "=HYPERLINK(\"https://invalid\",\"click\")")
    first_original = dict(first.original_data)
    second = replace(make_case(4, "Create another user"), test_case_id=first.test_case_id)
    output = tmp_path / "safe.xlsx"
    result = export_excel(ExcelExportRequest(output, (first, second), service))

    workbook = load_workbook(output, data_only=False)
    sheet = workbook["Original Test Cases"]
    assert sheet.max_row == 3
    scenarios = [sheet.cell(row, 7).value for row in (2, 3)]
    assert set(scenarios) == {first.test_scenario, second.test_scenario}
    formula_row = 2 if sheet["G2"].value == first.test_scenario else 3
    assert sheet[f"G{formula_row}"].data_type == "s"
    assert not sheet[f"G{formula_row}"].data_type == "f"
    trace = list(workbook["Source Traceability"].iter_rows(min_row=2, values_only=True))
    assert {row[2] for row in trace} == {3, 4}
    assert any("formula-like text" in warning for warning in result.warnings)
    assert first.original_data == first_original
    workbook.close()


def test_original_case_values_are_unchanged_and_worksheet_titles_are_safe():
    case = make_case(2, "Create a user")
    before = dict(case.original_data)
    assert sanitize_worksheet_title("  :bad/name*?  ") == "_bad_name__"
    assert sanitize_worksheet_title("Cases", ("cases",)) == "Cases (2)"
    assert case.original_data == before


def test_empty_optional_data_exports_header_only_sheets_and_reopens(tmp_path):
    service = _make_service(tmp_path)
    output = tmp_path / "empty.xlsx"
    export_excel(ExcelExportRequest(output, (), service))
    workbook = load_workbook(output, read_only=False)
    assert all(sheet.max_row >= 1 for sheet in workbook.worksheets)
    assert workbook["Approved Improvements"].max_row == 1
    assert workbook["Approved Rewrites"].max_row == 1
    assert workbook["Approved New Scenarios"].max_row == 1
    assert workbook["Original Test Cases"]["A1"].value == "Source Filename"
    assert workbook["Executive Summary"]["B6"].value == "No"
    workbook.close()


def test_analysis_findings_are_flattened_with_source_row_references(tmp_path):
    from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases

    case = make_case(9, "Refresh user form", "Users", "Admin")
    service = _make_service(tmp_path)
    analysis = analyze_test_cases((case,))
    output = tmp_path / "analysis.xlsx"
    export_excel(ExcelExportRequest(output, (case,), service, analysis=analysis))
    workbook = load_workbook(output, read_only=True)
    rows = list(workbook["Analysis Findings"].iter_rows(min_row=2, values_only=True))
    assert rows
    assert any(row[3] == 9 and row[4] == case.test_case_id for row in rows)
    workbook.close()


def test_refuses_source_filename_and_existing_output_unless_explicitly_overwritten(tmp_path):
    case = make_case(2, "Create a user")
    service = _make_service(tmp_path)
    with pytest.raises(ExcelExportError, match="matches a source workbook"):
        export_excel(ExcelExportRequest(tmp_path / "synthetic.xlsx", (case,), service))
    existing = tmp_path / "report.xlsx"
    existing.write_bytes(b"keep existing")
    with pytest.raises(ExcelExportError, match="already exists"):
        export_excel(ExcelExportRequest(existing, (case,), service))
    assert existing.read_bytes() == b"keep existing"
    result = export_excel(ExcelExportRequest(existing, (case,), service, overwrite=True))
    assert result.output_path == existing
    load_workbook(existing).close()


def test_large_case_export_streams_rows_and_applies_reviewable_layout(tmp_path):
    service = _make_service(tmp_path)
    cases = tuple(make_case(row, f"Check user action {row}") for row in range(2, 3002))
    output = tmp_path / "large.xlsx"
    result = export_excel(ExcelExportRequest(output, cases, service))
    workbook = load_workbook(output, read_only=False)
    sheet = workbook["Original Test Cases"]
    assert sheet.max_row == 3001
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref.startswith("A1:")
    assert sheet["A1"].fill.fgColor.rgb.endswith("1F4E78")
    assert dict(result.sheet_row_counts)["Original Test Cases"] == 3000
    workbook.close()
