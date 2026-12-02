"""Typed request and result records for Excel report generation."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.qa_analyst.analysis.results import AnalysisResult
    from src.qa_analyst.generation.review_queue import ReviewQueueService
    from src.qa_analyst.models.imported_case import ImportedTestCase


class ExcelExportError(ValueError):
    """Invalid export request or a workbook that could not be safely produced."""


@dataclass(frozen=True)
class ExcelExportRequest:
    """Inputs needed to create a new report without modifying source files."""

    output_path: Path
    imported_cases: tuple["ImportedTestCase", ...] | None
    review_service: "ReviewQueueService"
    analysis: "AnalysisResult | None" = None
    source_workbook_paths: tuple[Path, ...] = ()
    overwrite: bool = False


@dataclass(frozen=True)
class ExcelExportResult:
    """Final output location, sheet counts, creation time, and safe warnings."""

    output_path: Path
    generated_at: str
    sheet_row_counts: tuple[tuple[str, int], ...]
    warnings: tuple[str, ...] = ()
