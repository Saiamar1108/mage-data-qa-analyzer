"""Coordinate the existing QA pipeline services without owning their logic."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from src.qa_analyst.ai.batch_manager import AIBatchManager, BatchManagerConfig
from src.qa_analyst.ai.integration import CachedStructuredProvider
from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.analysis.rules import AnalysisConfig
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.generation.improvement_engine import improve_incomplete_cases
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.rewrite_engine import rewrite_test_cases
from src.qa_analyst.generation.scenario_generator import generate_missing_scenarios
from src.qa_analyst.generation.standardizer import standardize_test_cases
from src.qa_analyst.ingestion.data_validator import DataValidationResult, validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file
from src.qa_analyst.models.export import ExcelExportRequest, ExcelExportResult
from src.qa_analyst.models.improvement import ImprovementResult, ProviderState
from src.qa_analyst.models.rewrite import RewriteResult
from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.models.review import UnifiedReviewItem
from src.qa_analyst.reporting.excel_exporter import export_excel
from src.qa_analyst.pipeline.models import (
    DuplicateActiveRunError,
    PipelineError,
    PipelineOptions,
    PipelineRunResult,
    PipelineRunStatus,
    PipelineStage,
    PipelineWarning,
    StageExecution,
    StageStatus,
)
from src.qa_analyst.pipeline.run_store import PipelineRunStore


class StructuredProvider(Protocol):
    """Provider contract shared by existing AI-backed generation services."""

    model: str

    def generate_structured(self, prompt: str, response_schema: type) -> str: ...


@dataclass
class _RunContext:
    run_id: str
    started_at: str
    source_filename: str
    stages: list[StageExecution]
    errors: list[PipelineError]
    warnings: list[PipelineWarning]
    imported: DataValidationResult | None = None
    analysis: AnalysisResult | None = None
    standardized: tuple[StandardizedTestCase, ...] = ()
    improvements: ImprovementResult | None = None
    rewrites: RewriteResult | None = None
    scenarios: ScenarioGenerationResult | None = None
    review_items: tuple[UnifiedReviewItem, ...] = ()
    exported: ExcelExportResult | None = None


def _safe_json(value: Any) -> Any:
    if is_dataclass(value):
        return _safe_json(asdict(value))
    if isinstance(value, dict):
        return {str(key): _safe_json(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((_safe_json(item) for item in value), key=repr)
    if isinstance(value, (tuple, list)):
        return [_safe_json(item) for item in value]
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _fingerprint_path(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        digest.update(str(path.expanduser().absolute()).encode("utf-8", errors="replace"))
    return digest.hexdigest()


def _fingerprint_stream(source: BinaryIO, name: str) -> str:
    digest = hashlib.sha256()
    try:
        position = source.tell()
        source.seek(0)
        while chunk := source.read(1024 * 1024):
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            digest.update(chunk)
        source.seek(position)
    except (AttributeError, OSError, ValueError):
        # A non-seekable upload is not consumed just to compute a key. Its
        # filename is a conservative fallback and avoids buffering it twice.
        digest.update(name.encode("utf-8", errors="replace"))
    return digest.hexdigest()


def _identity(source: str | Path | BinaryIO, filename: str | None) -> tuple[str, str, tuple[Path, ...]]:
    if filename:
        name = Path(filename).name
    elif isinstance(source, (str, Path)):
        name = Path(source).name
    else:
        name = Path(getattr(source, "name", "upload.xlsx")).name
    if isinstance(source, (str, Path)):
        path = Path(source).expanduser()
        content_fingerprint = _fingerprint_path(path)
        return name, hashlib.sha256(f"{name}\0{content_fingerprint}".encode()).hexdigest(), (path,)
    content_fingerprint = _fingerprint_stream(source, name)
    return name, hashlib.sha256(f"{name}\0{content_fingerprint}".encode()).hexdigest(), ()


def _options_fingerprint(
    options: PipelineOptions,
    analysis_config: AnalysisConfig | None,
    provider: StructuredProvider | None,
    batch_config: BatchManagerConfig | None,
) -> str:
    model = getattr(provider, "model", None) if provider is not None else None
    payload = {
        "options": _safe_json(options),
        "analysis_config": _safe_json(analysis_config or AnalysisConfig()),
        "provider_model": model,
        "batch_config": _safe_json(batch_config) if batch_config else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _count_suggestions(result: Any, attribute: str = "suggestions") -> int:
    return len(getattr(result, attribute, ()) or ()) if result is not None else 0


def _record_stage(
    context: _RunContext,
    store: PipelineRunStore,
    stage: PipelineStage,
    status: StageStatus,
    *,
    started_at: str,
    input_count: int | None = None,
    output_count: int | None = None,
    message: str | None = None,
    error_category: str | None = None,
) -> None:
    finished = store.finish_stage(
        context.run_id, stage, status, input_count=input_count,
        output_count=output_count, message=message, error_category=error_category,
    )
    completed = StageExecution(stage, status, started_at, finished, input_count, output_count, message, error_category)
    for index, current in enumerate(context.stages):
        if current.stage is stage:
            context.stages[index] = completed
            break
    else:
        context.stages.append(completed)


def _start_stage(context: _RunContext, store: PipelineRunStore, stage: PipelineStage) -> str:
    started = store.start_stage(context.run_id, stage)
    context.stages.append(StageExecution(stage, StageStatus.RUNNING, started_at=started))
    return started


def _set_skipped(context: _RunContext, store: PipelineRunStore, stage: PipelineStage, message: str) -> None:
    started = _start_stage(context, store, stage)
    _record_stage(context, store, stage, StageStatus.SKIPPED, started_at=started, message=message)
    context.warnings.append(PipelineWarning(stage, "skipped", message))


def _stage_failure(
    context: _RunContext,
    store: PipelineRunStore,
    stage: PipelineStage,
    started: str,
    exc: Exception,
    *,
    input_count: int | None = None,
) -> None:
    category = type(exc).__name__
    message = "Stage failed; details are withheld to avoid including source or provider data."
    context.errors.append(PipelineError(stage, category, message))
    _record_stage(context, store, stage, StageStatus.FAILED, started_at=started,
                  input_count=input_count, output_count=0, message=message,
                  error_category=category)


def _finish_status(context: _RunContext) -> PipelineRunStatus:
    failed = any(stage.status in {StageStatus.FAILED, StageStatus.PARTIAL} for stage in context.stages)
    if failed:
        return PipelineRunStatus.FAILED if context.imported is None or context.analysis is None else PipelineRunStatus.PARTIAL
    if context.warnings or any(stage.status is StageStatus.SKIPPED for stage in context.stages):
        return PipelineRunStatus.SUCCEEDED_WITH_WARNINGS
    return PipelineRunStatus.SUCCEEDED


def _finish_run(context: _RunContext, store: PipelineRunStore) -> PipelineRunResult:
    provisional = PipelineRunResult(
        run_id=context.run_id, status=PipelineRunStatus.RUNNING,
        source_filename=context.source_filename, started_at=context.started_at,
        finished_at="", stages=tuple(context.stages), errors=tuple(context.errors),
        warnings=tuple(context.warnings), imported=context.imported, analysis=context.analysis,
        standardized_cases=context.standardized, improvements=context.improvements,
        rewrites=context.rewrites, scenarios=context.scenarios, review_items=context.review_items,
        export=context.exported,
    )
    status = _finish_status(context)
    finished = datetime.now(timezone.utc).isoformat()
    result = PipelineRunResult(**{**provisional.__dict__, "status": status, "finished_at": finished})
    store.finish_run(context.run_id, status, result.summary())
    return result


def run_pipeline(
    source: str | Path | BinaryIO,
    *,
    review_service: ReviewQueueService,
    filename: str | None = None,
    provider: StructuredProvider | None = None,
    options: PipelineOptions | None = None,
    analysis_config: AnalysisConfig | None = None,
    batch_config: BatchManagerConfig | None = None,
    run_store: PipelineRunStore | None = None,
    run_id: str | None = None,
) -> PipelineRunResult:
    """Run ingestion, rule analysis, suggestions, review registration, and export.

    AI requests are made only when a provider and explicit external-processing
    approval are both present. Review decisions remain caller-controlled.
    Successful outputs are retained in the result if a later stage fails.
    """
    if review_service is None:
        raise ValueError("review_service is required.")
    configured = options or PipelineOptions()
    store = run_store or PipelineRunStore()
    source_name, source_fingerprint, source_paths = _identity(source, filename)
    config_fingerprint = _options_fingerprint(configured, analysis_config, provider, batch_config)
    actual_run_id, started_at = store.start_run(
        source_fingerprint, config_fingerprint, source_name,
        stale_after_seconds=configured.stale_run_after_seconds, run_id=run_id,
    )
    context = _RunContext(actual_run_id, started_at, source_name, [], [], [])

    ingestion_started = _start_stage(context, store, PipelineStage.INGESTION)
    try:
        workbook = read_source_file(source, filename)
        context.imported = validate_workbook(workbook)
        for warning in workbook.warnings:
            context.warnings.append(PipelineWarning(PipelineStage.INGESTION, "reader_warning", warning))
        for issue in context.imported.issues:
            context.warnings.append(PipelineWarning(PipelineStage.INGESTION, issue.code, issue.message))
        if not context.imported.cases:
            context.warnings.append(PipelineWarning(PipelineStage.INGESTION, "empty_dataset", "No usable test case rows were imported."))
        _record_stage(context, store, PipelineStage.INGESTION, StageStatus.SUCCEEDED,
                      started_at=ingestion_started, input_count=len(workbook.worksheets),
                      output_count=len(context.imported.cases))
    except Exception as exc:
        _stage_failure(context, store, PipelineStage.INGESTION, ingestion_started, exc)
        for stage in list(PipelineStage)[1:]:
            _set_skipped(context, store, stage, "A required upstream stage failed.")
        return _finish_run(context, store)

    analysis_started = _start_stage(context, store, PipelineStage.ANALYSIS)
    try:
        context.analysis = analyze_test_cases(context.imported.cases, analysis_config)
        _record_stage(context, store, PipelineStage.ANALYSIS, StageStatus.SUCCEEDED,
                      started_at=analysis_started, input_count=len(context.imported.cases),
                      output_count=context.analysis.total_test_cases)
    except Exception as exc:
        _stage_failure(context, store, PipelineStage.ANALYSIS, analysis_started, exc,
                       input_count=len(context.imported.cases))
        for stage in list(PipelineStage)[2:]:
            _set_skipped(context, store, stage, "A required upstream stage failed.")
        return _finish_run(context, store)

    standard_started = _start_stage(context, store, PipelineStage.STANDARDIZATION)
    try:
        context.standardized = standardize_test_cases(context.imported.cases)
        _record_stage(context, store, PipelineStage.STANDARDIZATION, StageStatus.SUCCEEDED,
                      started_at=standard_started, input_count=len(context.imported.cases),
                      output_count=len(context.standardized))
    except Exception as exc:
        _stage_failure(context, store, PipelineStage.STANDARDIZATION, standard_started, exc,
                       input_count=len(context.imported.cases))
        for stage in list(PipelineStage)[3:]:
            _set_skipped(context, store, stage, "Standardization is required by downstream generation stages.")
        return _finish_run(context, store)

    active_provider: StructuredProvider | None = None
    if provider is not None and configured.external_processing_approved:
        if configured.run_ai_cache:
            try:
                cache_config = batch_config or BatchManagerConfig()
                active_provider = CachedStructuredProvider(
                    provider, AIBatchManager(cache_config),
                    maximum_calls=cache_config.max_batches_per_run,
                )
            except Exception as exc:
                context.warnings.append(PipelineWarning(
                    PipelineStage.IMPROVEMENTS, type(exc).__name__,
                    "AI response cache could not be initialized; AI stages will use the supplied provider directly.",
                ))
                active_provider = provider
        else:
            active_provider = provider

    improvement_started = _start_stage(context, store, PipelineStage.IMPROVEMENTS)
    try:
        context.improvements = improve_incomplete_cases(
            context.imported.cases, context.analysis, standardized_cases=context.standardized,
            provider=active_provider,
            external_processing_approved=configured.external_processing_approved and active_provider is not None,
        )
        provider_state = context.improvements.provider_state
        if provider_state in {ProviderState.UNAVAILABLE, ProviderState.NOT_CONFIGURED} and provider is not None:
            message = "Gemini wording assistance was skipped; deterministic improvement suggestions were retained."
            context.warnings.append(PipelineWarning(PipelineStage.IMPROVEMENTS, provider_state.value, message))
        elif provider_state in {ProviderState.FAILED}:
            message = "Gemini wording assistance failed; deterministic and successful suggestions were retained."
            context.warnings.append(PipelineWarning(PipelineStage.IMPROVEMENTS, provider_state.value, message))
            context.errors.extend(PipelineError(PipelineStage.IMPROVEMENTS, item.state.value,
                                                 "A wording provider request failed; details were withheld.")
                                  for item in context.improvements.provider_outcomes
                                  if item.state is ProviderState.FAILED)
        improvement_status = StageStatus.PARTIAL if provider_state is ProviderState.FAILED else StageStatus.SUCCEEDED
        _record_stage(context, store, PipelineStage.IMPROVEMENTS, improvement_status,
                      started_at=improvement_started, input_count=len(context.imported.cases),
                      output_count=len(context.improvements.suggestions),
                      message=message if provider_state is ProviderState.FAILED else None,
                      error_category=provider_state.value if provider_state is ProviderState.FAILED else None)
    except Exception as exc:
        _stage_failure(context, store, PipelineStage.IMPROVEMENTS, improvement_started, exc,
                       input_count=len(context.imported.cases))

    rewrite_started = _start_stage(context, store, PipelineStage.REWRITES)
    if active_provider is None:
        message = "Rewrite generation skipped because Gemini is not configured or external processing is not approved."
        context.rewrites = rewrite_test_cases(
            context.imported.cases, context.analysis, standardized_cases=context.standardized,
            provider=None, external_processing_approved=False,
        )
        _record_stage(context, store, PipelineStage.REWRITES, StageStatus.SKIPPED,
                      started_at=rewrite_started, input_count=len(context.imported.cases),
                      output_count=0, message=message)
        context.warnings.append(PipelineWarning(PipelineStage.REWRITES, "ai_skipped", message))
    else:
        try:
            context.rewrites = rewrite_test_cases(
                context.imported.cases, context.analysis, standardized_cases=context.standardized,
                provider=active_provider, external_processing_approved=True,
            )
            outcomes = context.rewrites.provider_outcomes
            if outcomes:
                context.errors.extend(PipelineError(PipelineStage.REWRITES, item.state.value,
                                                    "A rewrite provider request failed; details were withheld.")
                                      for item in outcomes if item.state in {ProviderState.FAILED, ProviderState.UNAVAILABLE})
            has_errors = any(error.stage is PipelineStage.REWRITES for error in context.errors)
            status = StageStatus.PARTIAL if has_errors and context.rewrites.suggestions else (
                StageStatus.FAILED if has_errors else StageStatus.SUCCEEDED
            )
            if has_errors:
                context.warnings.append(PipelineWarning(PipelineStage.REWRITES, "provider_error",
                                                        "Some rewrite requests failed; successful proposals were preserved."))
            _record_stage(context, store, PipelineStage.REWRITES, status,
                          started_at=rewrite_started, input_count=len(context.imported.cases),
                          output_count=len(context.rewrites.suggestions),
                          message="One or more rewrite requests failed." if has_errors else None,
                          error_category="provider_error" if has_errors else None)
        except Exception as exc:
            _stage_failure(context, store, PipelineStage.REWRITES, rewrite_started, exc,
                           input_count=len(context.imported.cases))

    scenario_started = _start_stage(context, store, PipelineStage.SCENARIOS)
    if active_provider is None:
        message = "Scenario generation skipped because Gemini is not configured or external processing is not approved."
        _record_stage(context, store, PipelineStage.SCENARIOS, StageStatus.SKIPPED,
                      started_at=scenario_started, input_count=len(context.imported.cases),
                      output_count=0, message=message)
        context.warnings.append(PipelineWarning(PipelineStage.SCENARIOS, "ai_skipped", message))
    else:
        try:
            context.scenarios = generate_missing_scenarios(context.analysis, active_provider)
            for issue in context.scenarios.errors:
                context.errors.append(PipelineError(PipelineStage.SCENARIOS, issue.category,
                                                   "A scenario generation request failed; details were withheld."))
            has_errors = bool(context.scenarios.errors)
            status = StageStatus.PARTIAL if has_errors and context.scenarios.suggestions else (
                StageStatus.FAILED if has_errors else StageStatus.SUCCEEDED
            )
            if has_errors:
                context.warnings.append(PipelineWarning(PipelineStage.SCENARIOS, "provider_error",
                                                        "Some scenario requests failed; successful proposals were preserved."))
            _record_stage(context, store, PipelineStage.SCENARIOS, status,
                          started_at=scenario_started, input_count=len(context.imported.cases),
                          output_count=len(context.scenarios.suggestions),
                          message="One or more scenario requests failed." if has_errors else None,
                          error_category="provider_error" if has_errors else None)
        except Exception as exc:
            _stage_failure(context, store, PipelineStage.SCENARIOS, scenario_started, exc,
                           input_count=len(context.imported.cases))

    register_started = _start_stage(context, store, PipelineStage.REVIEW_REGISTRATION)
    try:
        context.review_items = review_service.register_all(
            standardized_cases=context.standardized,
            improvements=context.improvements.suggestions if context.improvements else (),
            rewrites=context.rewrites.suggestions if context.rewrites else (),
            scenarios=context.scenarios.suggestions if context.scenarios else (),
            source_cases=context.imported.cases,
        )
        _record_stage(context, store, PipelineStage.REVIEW_REGISTRATION, StageStatus.SUCCEEDED,
                      started_at=register_started, input_count=len(context.imported.cases),
                      output_count=len(context.review_items))
    except Exception as exc:
        _stage_failure(context, store, PipelineStage.REVIEW_REGISTRATION, register_started, exc,
                       input_count=len(context.imported.cases))

    if configured.export_path is None:
        _set_skipped(context, store, PipelineStage.EXPORT, "No export path was requested.")
    elif not any(error.stage is PipelineStage.REVIEW_REGISTRATION for error in context.errors):
        export_started = _start_stage(context, store, PipelineStage.EXPORT)
        try:
            context.exported = export_excel(ExcelExportRequest(
                output_path=configured.export_path,
                imported_cases=context.imported.cases,
                review_service=review_service,
                analysis=context.analysis,
                source_workbook_paths=source_paths,
                overwrite=configured.overwrite_export,
            ))
            _record_stage(context, store, PipelineStage.EXPORT, StageStatus.SUCCEEDED,
                          started_at=export_started, input_count=len(context.review_items),
                          output_count=sum(count for _sheet, count in context.exported.sheet_row_counts))
        except Exception as exc:
            _stage_failure(context, store, PipelineStage.EXPORT, export_started, exc,
                           input_count=len(context.review_items))
    else:
        _set_skipped(context, store, PipelineStage.EXPORT,
                     "Review registration failed; export was skipped to avoid an incomplete review snapshot.")

    return _finish_run(context, store)


__all__ = ["run_pipeline", "StructuredProvider"]
