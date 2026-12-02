"""Synthetic Phase 5.7 audit from workbook ingestion through reviewed export."""

from copy import deepcopy
import json

from openpyxl import Workbook, load_workbook

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.generation.improvement_engine import improve_incomplete_cases
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.rewrite_engine import rewrite_test_cases
from src.qa_analyst.generation.scenario_generator import generate_missing_scenarios
from src.qa_analyst.generation.standardizer import standardize_test_cases
from src.qa_analyst.ingestion.data_validator import validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file
from src.qa_analyst.models.export import ExcelExportRequest
from src.qa_analyst.models.improvement import ImprovementType
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.reporting import export_excel


class OfflinePipelineProvider:
    """Structured response double; it never invokes the Gemini SDK or network."""

    model = "offline-pipeline-test-double"

    def __init__(self) -> None:
        self.calls: list[tuple[str, type]] = []

    def generate_structured(self, prompt: str, response_schema: type) -> str:
        self.calls.append((prompt, response_schema))
        payload = json.loads(prompt.split("\n\n", 1)[1])

        if response_schema.__name__ == "AIAnalysisResponse" and "vague_scenarios" in payload:
            case = payload["vague_scenarios"][0]
            return json.dumps({"findings": [{
                "finding_type": "scenario_improvement",
                "explanation": "The source wording can be made grammatical without adding details.",
                "confidence": 0.9,
                "source_references": [case["reference"]],
                "screen_name": payload["screen"],
                "module_name": payload["module"],
                "improved_scenario": "Verify the functionality",
                "review_status": "Pending Review",
            }]})

        if response_schema.__name__ == "AIAnalysisResponse" and "existing_test_cases" in payload:
            category = next(item["category"] for item in payload["candidate_coverage"]
                            if "boundary" in item["category"].casefold())
            evidence = next(item for item in payload["existing_test_cases"]
                            if "account" in (item["scenario"] or "").casefold())
            return json.dumps({"findings": [{
                "finding_type": "missing_scenario",
                "explanation": "Potential test coverage candidate from supplied rows.",
                "confidence": 0.8,
                "source_references": [evidence["reference"]],
                "screen_name": payload["screen"],
                "module_name": payload["module"],
                "suggested_scenario": "Check boundary condition for account name",
                "coverage_category": category,
                "review_status": "Pending Review",
            }]})

        if response_schema.__name__ == "AIRewriteResponse":
            rewrites = []
            for request in payload["requests"]:
                field = request["field"]
                rewrite = {
                    "preconditions": "The account exists",
                    "test_steps": "1. Open the account form",
                    "expected_result": "The account form displays",
                }[field]
                rewrites.append({
                    "source_reference": request["source_reference"],
                    "field": field,
                    "rewritten_value": rewrite,
                    "evidence_quotes": [request["raw_source_text"]],
                    "confidence": 0.88,
                })
            return json.dumps({"rewrites": rewrites})
        raise AssertionError(f"Unexpected provider schema: {response_schema.__name__}")


def _create_synthetic_workbook(path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Legacy Cases"
    sheet.append([
        "Test Case ID", "Module", "Screen Name", "Test Scenario", "Priority",
        "Preconditions", "Test Steps", "Expected Result", "Legacy Note",
    ])
    sheet.append(["DUP-7", "Accounts", "Account Form", "Verify functionality", "High",
                  "account exists", "1. open account form", "account form displays", "original row two"])
    sheet.append(["DUP-7", "Accounts", "Account Form", "Create account with valid name", "High",
                  "account exists", None, "account form displays", "original row three"])
    sheet.append(["TC-8", "Accounts", "Account Form", "Create account with invalid name", "High",
                  "account exists", "1. open account form", "account form displays", "original row four"])
    workbook.save(path)


def test_synthetic_workbook_flows_through_generation_review_and_approved_export(tmp_path):
    source_path = tmp_path / "synthetic_pipeline.xlsx"
    output_path = tmp_path / "pipeline_review_report.xlsx"
    _create_synthetic_workbook(source_path)
    original_workbook_bytes = source_path.read_bytes()

    imported_result = validate_workbook(read_source_file(source_path))
    imported_cases = imported_result.cases
    original_case_data = tuple(deepcopy(case.original_data) for case in imported_cases)
    assert len(imported_cases) == 3
    assert [case.source_row_number for case in imported_cases] == [2, 3, 4]
    assert all(case.source_filename == source_path.name for case in imported_cases)
    assert [case.test_case_id for case in imported_cases[:2]] == ["DUP-7", "DUP-7"]
    assert any(issue.code == "duplicate_test_case_id" for issue in imported_result.issues)

    analysis = analyze_test_cases(imported_cases)
    analysis_reference_keys = {
        finding.test_case_reference.key for finding in analysis.incomplete_case_report
    }
    assert analysis_reference_keys
    assert analysis_reference_keys <= {
        (case.source_filename, case.worksheet_name, case.source_row_number) for case in imported_cases
    }
    standardized = standardize_test_cases(imported_cases)
    provider = OfflinePipelineProvider()
    improvements = improve_incomplete_cases(
        imported_cases, analysis, standardized_cases=standardized,
        provider=provider, external_processing_approved=True,
    )
    rewrites = rewrite_test_cases(
        imported_cases, analysis, standardized_cases=standardized,
        provider=provider, external_processing_approved=True,
    )
    scenarios = generate_missing_scenarios(analysis, provider)

    assert improvements.suggestions and rewrites.suggestions and scenarios.suggestions
    assert scenarios.errors == ()
    assert all(item.review.status is ReviewStatus.PENDING_REVIEW for item in rewrites.suggestions)
    assert all(item.review.status is ReviewStatus.PENDING_REVIEW for item in scenarios.suggestions)
    assert {schema.__name__ for _, schema in provider.calls} == {"AIAnalysisResponse", "AIRewriteResponse"}

    source_keys = {(case.source_filename, case.worksheet_name, case.source_row_number) for case in imported_cases}
    assert {case.traceability for case in standardized} == source_keys
    assert all(item.suggestion.source_reference.key in source_keys for item in improvements.suggestions)
    assert all(item.suggestion.source_reference.key in source_keys for item in rewrites.suggestions)
    assert all(ref.key in source_keys for item in scenarios.suggestions for ref in item.suggestion.evidence)

    service = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    registered = service.register_all(
        standardized_cases=standardized,
        improvements=improvements.suggestions,
        rewrites=rewrites.suggestions,
        scenarios=scenarios.suggestions,
        source_cases=imported_cases,
    )
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in registered)
    assert all(ref.key in source_keys for item in registered for ref in item.source_references)
    by_category = {}
    for item in registered:
        by_category.setdefault(item.category, []).append(item)

    improvement_approved = next(item for item in by_category[ReviewCategory.IMPROVEMENT]
                                if item.content.get("improvement_type") == ImprovementType.WORDING.value)
    improvement_rejected = next(item for item in by_category[ReviewCategory.IMPROVEMENT]
                                if item.content.get("field_name") == "test_steps")
    service.approve(improvement_approved.review_item_id, reviewer="qa-approver", comment="Source checked")
    service.reject(improvement_rejected.review_item_id, "Steps need source-owner clarification.", reviewer="qa-reviewer")

    rewrite_approved = next(item for item in by_category[ReviewCategory.REWRITE]
                            if item.content.get("field") == "expected_result"
                            and item.source_references[0].original_row_number == 2)
    rewrite_rejected = next(item for item in by_category[ReviewCategory.REWRITE]
                            if item.content.get("field") == "test_steps"
                            and item.source_references[0].original_row_number == 2)
    rewrite_clarification = next(item for item in by_category[ReviewCategory.REWRITE]
                                 if item.content.get("field") == "expected_result"
                                 and item.source_references[0].original_row_number == 3)
    rewrite_pending = next(item for item in by_category[ReviewCategory.REWRITE]
                           if item.source_references[0].original_row_number == 4
                           and item.content.get("field") == "preconditions")
    service.approve(rewrite_approved.review_item_id, reviewer="qa-approver")
    service.reject(rewrite_rejected.review_item_id, "Review against requirements before accepting.", reviewer="qa-reviewer")
    service.request_clarification(rewrite_clarification.review_item_id,
                                  "Confirm expected result wording.", reviewer="qa-lead")

    scenario_approved = by_category[ReviewCategory.MISSING_SCENARIO][0]
    service.approve(scenario_approved.review_item_id, reviewer="qa-approver")
    service.approve(by_category[ReviewCategory.STANDARDIZED_CASE][0].review_item_id, reviewer="qa-approver")
    statuses = {item.review_item_id: item.status for item in service.list_queue()}
    assert statuses[rewrite_pending.review_item_id] is ReviewStatus.PENDING_REVIEW
    assert statuses[rewrite_rejected.review_item_id] is ReviewStatus.REJECTED
    assert statuses[rewrite_clarification.review_item_id] is ReviewStatus.NEEDS_CLARIFICATION

    export_excel(ExcelExportRequest(output_path, imported_cases, service, analysis=analysis,
                                    source_workbook_paths=(source_path,)))
    exported = load_workbook(output_path, read_only=True, data_only=False)
    try:
        original_rows = list(exported["Original Test Cases"].iter_rows(min_row=2, values_only=True))
        assert len(original_rows) == 3
        assert [row[2] for row in original_rows] == [2, 3, 4]
        assert [row[3] for row in original_rows[:2]] == ["DUP-7", "DUP-7"]
        assert "Original: Legacy Note" in [cell.value for cell in exported["Original Test Cases"][1]]

        approved_improvements = list(exported["Approved Improvements"].iter_rows(min_row=2, values_only=True))
        approved_rewrites = list(exported["Approved Rewrites"].iter_rows(min_row=2, values_only=True))
        approved_scenarios = list(exported["Approved New Scenarios"].iter_rows(min_row=2, values_only=True))
        assert [row[0] for row in approved_improvements] == [improvement_approved.review_item_id]
        assert [row[0] for row in approved_rewrites] == [rewrite_approved.review_item_id]
        assert [row[0] for row in approved_scenarios] == [scenario_approved.review_item_id]
        assert not {rewrite_rejected.review_item_id, rewrite_clarification.review_item_id,
                    rewrite_pending.review_item_id} & {row[0] for row in approved_rewrites}
        assert improvement_rejected.review_item_id not in {row[0] for row in approved_improvements}
        approved_ids_by_category = {
            ReviewCategory.IMPROVEMENT: {row[0] for row in approved_improvements},
            ReviewCategory.REWRITE: {row[0] for row in approved_rewrites},
            ReviewCategory.MISSING_SCENARIO: {row[0] for row in approved_scenarios},
        }
        for category, exported_ids in approved_ids_by_category.items():
            expected_approved_ids = {
                item.review_item_id for item in service.list_queue(category=category, status=ReviewStatus.APPROVED)
            }
            assert exported_ids == expected_approved_ids

        history = list(exported["Review History"].iter_rows(min_row=2, values_only=True))
        assert any(row[0] == improvement_rejected.review_item_id and row[6] == ReviewStatus.REJECTED.value for row in history)
        assert any(row[0] == rewrite_clarification.review_item_id and row[6] == ReviewStatus.NEEDS_CLARIFICATION.value for row in history)
        assert any(row[0] == rewrite_pending.review_item_id and row[6] == ReviewStatus.PENDING_REVIEW.value for row in history)

        trace_rows = list(exported["Source Traceability"].iter_rows(min_row=2, values_only=True))
        trace_by_identity = {(row[0], row[1], row[2]): row for row in trace_rows}
        assert set(trace_by_identity) == source_keys
        assert trace_by_identity[(source_path.name, "Legacy Cases", 2)][3] == "DUP-7"
        assert trace_by_identity[(source_path.name, "Legacy Cases", 3)][3] == "DUP-7"
        assert rewrite_pending.review_item_id in trace_by_identity[(source_path.name, "Legacy Cases", 4)][9]
    finally:
        exported.close()

    assert tuple(case.original_data for case in imported_cases) == original_case_data
    assert source_path.read_bytes() == original_workbook_bytes
