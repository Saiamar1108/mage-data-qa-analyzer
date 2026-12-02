"""Offline integration of Phase 2 imports, Phase 3 analysis, and Phase 4 services."""

from pathlib import Path

from openpyxl import Workbook

from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.integration import run_ai_analysis
from src.qa_analyst.ai.batch_manager import BatchManagerConfig
from src.qa_analyst.ingestion.data_validator import validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file


class EmptyStructuredProvider:
    model = "gemini-3.5-flash-lite"

    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def generate_structured(self, prompt, response_schema):
        self.calls.append((prompt, response_schema))
        if self.fail:
            raise GeminiProviderError(GeminiErrorCategory.QUOTA_EXHAUSTED, "Quota reached.")
        return '{"findings": []}'


def make_phase2_data(tmp_path: Path):
    workbook_path = tmp_path / "phase4_synthetic.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Test Scenarios"
    sheet.append(["Test Case ID", "Module", "Screen Name", "Test Scenario", "Priority"])
    sheet.append(["TC-101", "Accounts", "User Form", "Verify functionality", "Medium"])
    sheet.append(["TC-102", "Accounts", "User Form", "Valid user creates an account", "High"])
    workbook.save(workbook_path)
    parsed = read_source_file(workbook_path)
    return validate_workbook(parsed)


def test_phase2_cases_flow_directly_into_phase3_and_phase4_with_provenance(tmp_path):
    imported = make_phase2_data(tmp_path)
    provider = EmptyStructuredProvider()
    original_rows = [(case.source_row_number, dict(case.original_data)) for case in imported.cases]

    result = run_ai_analysis(
        imported,
        provider,
        external_processing_approved=True,
        batch_config=BatchManagerConfig(tmp_path / "cache" / "progress.sqlite", max_batches_per_run=20),
    )

    assert result.rule_based_analysis.total_test_cases == 2
    assert result.rule_based_analysis.screen_analyses[0].total_test_cases == 2
    assert result.rule_based_analysis.screen_analyses[0].screen_name == "User Form"
    assert any(item.issue_code == "vague_scenario" for item in result.rule_based_analysis.incomplete_case_report)
    assert provider.calls
    assert all(schema.__name__ == "AIAnalysisResponse" for _, schema in provider.calls)
    assert len(provider.calls) >= 4  # missing scenarios, semantic duplicates, improvement, and coverage
    assert [(case.source_row_number, case.original_data) for case in imported.cases] == original_rows
    assert result.missing_scenarios.errors == ()
    assert result.semantic_duplicates.errors == ()
    assert result.case_improvements.errors == ()
    assert result.coverage_reasoning.errors == ()


def test_external_processing_requires_explicit_approval_and_keeps_phase3_results(tmp_path):
    imported = make_phase2_data(tmp_path)
    provider = EmptyStructuredProvider()

    result = run_ai_analysis(imported, provider)

    assert result.rule_based_analysis.total_test_cases == 2
    assert result.ai_skipped_reason and "not approved" in result.ai_skipped_reason
    assert provider.calls == []
    assert result.missing_scenarios.suggestions == ()


def test_progress_cache_reuses_identical_analysis_without_recalling_provider(tmp_path):
    imported = make_phase2_data(tmp_path)
    provider = EmptyStructuredProvider()
    config = BatchManagerConfig(tmp_path / "cache" / "progress.sqlite", max_batches_per_run=20)

    run_ai_analysis(imported, provider, external_processing_approved=True, batch_config=config)
    first_call_count = len(provider.calls)
    second = run_ai_analysis(imported, provider, external_processing_approved=True, batch_config=config)

    assert first_call_count >= 4
    assert len(provider.calls) == first_call_count
    assert second.rule_based_analysis.total_test_cases == 2


def test_quota_failure_stops_further_calls_and_preserves_rule_based_analysis(tmp_path):
    imported = make_phase2_data(tmp_path)
    provider = EmptyStructuredProvider(fail=True)

    result = run_ai_analysis(
        imported,
        provider,
        external_processing_approved=True,
        batch_config=BatchManagerConfig(tmp_path / "cache" / "progress.sqlite", max_batches_per_run=20),
    )

    assert len(provider.calls) == 1
    assert result.rule_based_analysis.total_test_cases == 2
    assert not result.missing_scenarios.suggestions
    assert result.missing_scenarios.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
    assert result.semantic_duplicates.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
