"""Immutable public models for an orchestrated QA pipeline run."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.qa_analyst.analysis.results import AnalysisResult
    from src.qa_analyst.generation.review_queue import ReviewQueueService
    from src.qa_analyst.ingestion.data_validator import DataValidationResult
    from src.qa_analyst.models.export import ExcelExportResult
    from src.qa_analyst.models.improvement import ImprovementResult
    from src.qa_analyst.models.rewrite import RewriteResult
    from src.qa_analyst.models.scenario_suggestion import ScenarioGenerationResult
    from src.qa_analyst.models.standardized_case import StandardizedTestCase
    from src.qa_analyst.models.review import UnifiedReviewItem


class PipelineStage(str, Enum):
    INGESTION = "ingestion_validation"
    ANALYSIS = "analysis"
    STANDARDIZATION = "standardization"
    IMPROVEMENTS = "improvements"
    REWRITES = "rewrites"
    SCENARIOS = "scenario_generation"
    REVIEW_REGISTRATION = "review_registration"
    EXPORT = "export"


class StageStatus(str, Enum):
    PENDING = "Pending"
    RUNNING = "Running"
    SUCCEEDED = "Succeeded"
    PARTIAL = "Partial"
    SKIPPED = "Skipped"
    FAILED = "Failed"


class PipelineRunStatus(str, Enum):
    RUNNING = "Running"
    SUCCEEDED = "Succeeded"
    SUCCEEDED_WITH_WARNINGS = "Succeeded with Warnings"
    PARTIAL = "Partial"
    FAILED = "Failed"
    INTERRUPTED = "Interrupted"


@dataclass(frozen=True)
class PipelineError:
    stage: PipelineStage
    category: str
    message: str
    retryable: bool = False


@dataclass(frozen=True)
class PipelineWarning:
    stage: PipelineStage
    category: str
    message: str


@dataclass(frozen=True)
class StageExecution:
    stage: PipelineStage
    status: StageStatus
    started_at: str | None = None
    finished_at: str | None = None
    input_count: int | None = None
    output_count: int | None = None
    message: str | None = None
    error_category: str | None = None


@dataclass(frozen=True)
class PipelineOptions:
    """Safe per-run behavior; external AI use is disabled by default."""

    external_processing_approved: bool = False
    export_path: Path | None = None
    overwrite_export: bool = False
    run_ai_cache: bool = True
    stale_run_after_seconds: int = 21_600

    def __post_init__(self) -> None:
        if self.stale_run_after_seconds < 1:
            raise ValueError("stale_run_after_seconds must be positive.")
        if self.overwrite_export and self.export_path is None:
            raise ValueError("overwrite_export requires an export_path.")


@dataclass(frozen=True)
class PipelineRunResult:
    """Summary and available outputs, including outputs from partial runs."""

    run_id: str
    status: PipelineRunStatus
    source_filename: str
    started_at: str
    finished_at: str
    stages: tuple[StageExecution, ...]
    errors: tuple[PipelineError, ...]
    warnings: tuple[PipelineWarning, ...]
    imported: DataValidationResult | None = None
    analysis: AnalysisResult | None = None
    standardized_cases: tuple[StandardizedTestCase, ...] = ()
    improvements: ImprovementResult | None = None
    rewrites: RewriteResult | None = None
    scenarios: ScenarioGenerationResult | None = None
    review_items: tuple[UnifiedReviewItem, ...] = ()
    export: ExcelExportResult | None = None

    @property
    def succeeded_stages(self) -> tuple[PipelineStage, ...]:
        """List stages that returned a complete result."""
        return tuple(item.stage for item in self.stages if item.status is StageStatus.SUCCEEDED)

    def summary(self) -> dict[str, Any]:
        """Return a compact JSON-friendly execution summary without case data."""
        return {
            "run_id": self.run_id,
            "status": self.status.value,
            "source_filename": self.source_filename,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "stage_counts": {
                item.value: sum(stage.stage is item for stage in self.stages)
                for item in PipelineStage
            },
            "stages": [
                {
                    "stage": stage.stage.value,
                    "status": stage.status.value,
                    "input_count": stage.input_count,
                    "output_count": stage.output_count,
                    "message": stage.message,
                    "error_category": stage.error_category,
                }
                for stage in self.stages
            ],
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "export_path": str(self.export.output_path) if self.export else None,
        }


class DuplicateActiveRunError(RuntimeError):
    """An identical source/options combination is already being processed."""


class PipelineRunStoreError(RuntimeError):
    """Safe failure while persisting pipeline run metadata."""
