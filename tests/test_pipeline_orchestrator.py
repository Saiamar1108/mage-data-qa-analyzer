"""Offline orchestration tests over existing QA pipeline services."""

from pathlib import Path
from datetime import datetime, timedelta, timezone
import sqlite3

from openpyxl import load_workbook
import pytest

from src.qa_analyst.ai.batch_manager import BatchManagerConfig
from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.pipeline import (
    DuplicateActiveRunError,
    PipelineOptions,
    PipelineRunStatus,
    PipelineRunStore,
    PipelineStage,
    StageStatus,
    run_pipeline,
)
from tests.test_pipeline_integration import OfflinePipelineProvider, _create_synthetic_workbook


class NoopProvider:
    model = "offline-noop"

    def __init__(self, error: Exception | None = None):
        self.calls = 0
        self.error = error

    def generate_structured(self, prompt, response_schema):
        self.calls += 1
        if self.error:
            raise self.error
        return '{"findings": []}' if response_schema.__name__ == "AIAnalysisResponse" else '{"rewrites": []}'


def _services(tmp_path):
    queue = ReviewQueueService(ReviewStore(tmp_path / "reviews.sqlite"))
    store = PipelineRunStore(tmp_path / "pipeline.sqlite")
    return queue, store


def test_full_pipeline_runs_existing_services_with_mock_provider_and_no_auto_approval(tmp_path):
    source = tmp_path / "full.xlsx"
    _create_synthetic_workbook(source)
    queue, store = _services(tmp_path)
    provider = OfflinePipelineProvider()

    result = run_pipeline(
        source,
        review_service=queue,
        provider=provider,
        options=PipelineOptions(external_processing_approved=True),
        batch_config=BatchManagerConfig(tmp_path / "ai-cache.sqlite", max_batches_per_run=40),
        run_store=store,
    )

    assert result.status is PipelineRunStatus.SUCCEEDED_WITH_WARNINGS
    assert result.imported and result.analysis and result.standardized_cases
    assert result.improvements and result.rewrites and result.scenarios
    assert provider.calls
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in result.review_items)
    assert len(result.imported.cases) == 3
    assert [case.source_row_number for case in result.imported.cases] == [2, 3, 4]
    assert len({(item.source_references[0].source_filename,
                 item.source_references[0].worksheet_name,
                 item.source_references[0].original_row_number)
                for item in result.review_items}) >= 3
    assert all(stage.status in {StageStatus.SUCCEEDED, StageStatus.SKIPPED} for stage in result.stages)
    assert result.summary()["run_id"] == result.run_id

    persisted = store.get_run(result.run_id)
    assert persisted["status"] == result.status.value
    assert {item["stage"]: item["status"] for item in persisted["stages"]}[PipelineStage.ANALYSIS.value] == StageStatus.SUCCEEDED.value


def test_pipeline_runs_deterministically_without_provider_and_preserves_suggestions(tmp_path):
    source = tmp_path / "offline.xlsx"
    _create_synthetic_workbook(source)
    queue, store = _services(tmp_path)

    result = run_pipeline(source, review_service=queue, run_store=store)

    assert result.status is PipelineRunStatus.SUCCEEDED_WITH_WARNINGS
    assert result.improvements and result.improvements.suggestions
    assert result.rewrites is not None and result.rewrites.suggestions == ()
    assert result.scenarios is None
    assert next(stage for stage in result.stages if stage.stage is PipelineStage.REWRITES).status is StageStatus.SKIPPED
    assert next(stage for stage in result.stages if stage.stage is PipelineStage.SCENARIOS).status is StageStatus.SKIPPED
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in queue.list_queue())


def test_provider_failures_mark_partial_and_keep_deterministic_results(tmp_path):
    source = tmp_path / "provider-failure.xlsx"
    _create_synthetic_workbook(source)
    queue, store = _services(tmp_path)
    provider = NoopProvider(GeminiProviderError(GeminiErrorCategory.SERVICE_UNAVAILABLE, "Temporary outage."))

    result = run_pipeline(
        source,
        review_service=queue,
        provider=provider,
        options=PipelineOptions(external_processing_approved=True),
        batch_config=BatchManagerConfig(tmp_path / "failure-cache.sqlite", max_batches_per_run=40),
        run_store=store,
    )

    assert result.status is PipelineRunStatus.PARTIAL
    assert result.analysis is not None
    assert result.improvements and result.improvements.suggestions
    assert any(stage.status in {StageStatus.FAILED, StageStatus.PARTIAL}
               for stage in result.stages if stage.stage in {PipelineStage.IMPROVEMENTS, PipelineStage.REWRITES, PipelineStage.SCENARIOS})
    assert result.errors
    assert all("Temporary outage" not in error.message for error in result.errors)


def test_required_analysis_failure_is_not_reported_as_success_and_upstream_result_survives(tmp_path, monkeypatch):
    import src.qa_analyst.pipeline.orchestrator as orchestrator

    source = tmp_path / "analysis-failure.xlsx"
    _create_synthetic_workbook(source)
    queue, store = _services(tmp_path)
    monkeypatch.setattr(orchestrator, "analyze_test_cases", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("private failure detail")))

    result = run_pipeline(source, review_service=queue, run_store=store)

    assert result.status is PipelineRunStatus.FAILED
    assert result.imported is not None
    assert result.analysis is None
    assert next(stage for stage in result.stages if stage.stage is PipelineStage.ANALYSIS).status is StageStatus.FAILED
    assert next(stage for stage in result.stages if stage.stage is PipelineStage.STANDARDIZATION).status is StageStatus.SKIPPED
    assert "private failure detail" not in result.errors[0].message
    assert store.get_run(result.run_id)["status"] == PipelineRunStatus.FAILED.value


def test_duplicate_active_run_is_blocked_without_preventing_a_later_rerun(tmp_path, monkeypatch):
    import src.qa_analyst.pipeline.orchestrator as orchestrator

    source = tmp_path / "duplicate.xlsx"
    _create_synthetic_workbook(source)
    queue, store = _services(tmp_path)
    read_original = orchestrator.read_source_file
    checked = False

    def check_nested_duplicate(*args, **kwargs):
        nonlocal checked
        if not checked:
            checked = True
            with pytest.raises(DuplicateActiveRunError):
                run_pipeline(source, review_service=queue, run_store=store)
        return read_original(*args, **kwargs)

    monkeypatch.setattr(orchestrator, "read_source_file", check_nested_duplicate)
    first = run_pipeline(source, review_service=queue, run_store=store)
    second = run_pipeline(source, review_service=queue, run_store=store)
    assert first.status is PipelineRunStatus.SUCCEEDED_WITH_WARNINGS
    assert second.status is PipelineRunStatus.SUCCEEDED_WITH_WARNINGS
    assert first.run_id != second.run_id


def test_current_review_approval_is_used_by_export_and_source_is_unchanged(tmp_path):
    source = tmp_path / "approved.xlsx"
    _create_synthetic_workbook(source)
    source_bytes = source.read_bytes()
    queue, store = _services(tmp_path)
    first = run_pipeline(source, review_service=queue, run_store=store)
    source_case_snapshots = tuple(dict(case.original_data) for case in first.imported.cases)
    step_item = next(
        item for item in queue.list_queue(category=ReviewCategory.IMPROVEMENT)
        if item.content.get("field_name") == "test_steps"
    )
    queue.approve(step_item.review_item_id, reviewer="qa-approver")

    report_path = tmp_path / "approved-report.xlsx"
    second = run_pipeline(
        source,
        review_service=queue,
        options=PipelineOptions(export_path=report_path),
        run_store=store,
    )

    assert second.export is not None
    exported = load_workbook(report_path, read_only=True)
    try:
        rows = list(exported["Approved Improvements"].iter_rows(min_row=2, values_only=True))
        assert [row[0] for row in rows] == [step_item.review_item_id]
        history = list(exported["Review History"].iter_rows(min_row=2, values_only=True))
        assert any(row[0] == step_item.review_item_id and row[6] == ReviewStatus.APPROVED.value for row in history)
    finally:
        exported.close()
    assert tuple(dict(case.original_data) for case in first.imported.cases) == source_case_snapshots
    assert source.read_bytes() == source_bytes


def test_unreadable_source_is_persisted_as_failed_run(tmp_path):
    queue, store = _services(tmp_path)
    result = run_pipeline(tmp_path / "missing.xlsx", review_service=queue, run_store=store)
    assert result.status is PipelineRunStatus.FAILED
    assert result.imported is None
    assert result.errors[0].stage is PipelineStage.INGESTION
    assert store.get_run(result.run_id)["status"] == PipelineRunStatus.FAILED.value


def test_stale_active_run_is_marked_interrupted_before_safe_new_attempt(tmp_path):
    store = PipelineRunStore(tmp_path / "stale.sqlite")
    old_run_id, _ = store.start_run("source-hash", "options-hash", "source.xlsx", stale_after_seconds=1)
    stale_time = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with sqlite3.connect(store.database_path) as db:
        db.execute("UPDATE pipeline_runs SET started_at=? WHERE run_id=?", (stale_time, old_run_id))
    new_run_id, _ = store.start_run("source-hash", "options-hash", "source.xlsx", stale_after_seconds=1)
    assert new_run_id != old_run_id
    assert store.get_run(old_run_id)["status"] == PipelineRunStatus.INTERRUPTED.value
    assert store.get_run(new_run_id)["status"] == PipelineRunStatus.RUNNING.value
