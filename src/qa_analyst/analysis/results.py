"""Shared structured output models for deterministic test case analysis."""

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import math
from numbers import Number
from typing import Any

from src.qa_analyst.models.imported_case import ImportedTestCase


class AnalysisSeverity(str, Enum):
    CRITICAL = "Critical"
    WARNING = "Warning"
    INFORMATION = "Information"


class DuplicateMatchCategory(str, Enum):
    EXACT_DUPLICATE = "Exact duplicate"
    VERY_SIMILAR = "Very similar"
    POTENTIAL_OVERLAP = "Potential overlap"


class CoverageStatus(str, Enum):
    COVERED = "Covered"
    POSSIBLY_COVERED = "Possibly Covered"
    NOT_EVIDENT = "Not Evident"
    NOT_APPLICABLE = "Not Applicable"
    NEEDS_REVIEW = "Needs Review"


@dataclass(frozen=True)
class CaseReference:
    """Stable source reference carried by every test case analysis finding."""

    source_filename: str
    worksheet_name: str
    original_row_number: int
    original_test_case_id: str | None
    original_scenario: str | None

    @property
    def key(self) -> tuple[str, str, int]:
        return self.source_filename, self.worksheet_name, self.original_row_number


@dataclass(frozen=True)
class IncompleteCaseFinding:
    test_case_reference: CaseReference
    screen_name: str | None
    scenario: str | None
    issue: str
    issue_code: str
    severity: AnalysisSeverity
    reason: str


@dataclass(frozen=True)
class DuplicateFinding:
    first_test_case_reference: CaseReference
    second_test_case_reference: CaseReference
    similarity_score: float
    match_category: DuplicateMatchCategory
    screen_names: tuple[str | None, str | None]
    explanation: str
    review_recommendation: str
    review_status: str = "Requires human review"


@dataclass(frozen=True)
class DuplicateDetectionResult:
    findings: tuple[DuplicateFinding, ...]
    candidate_pairs_examined: int
    candidate_limit_reached: bool


@dataclass(frozen=True)
class CoverageFinding:
    screen_name: str | None
    module_name: str | None
    coverage_category: str
    status: CoverageStatus
    matching_test_case_references: tuple[CaseReference, ...]
    explanation: str
    manual_verification_required: bool


@dataclass(frozen=True)
class ScreenKey:
    """Exact-normalized module and screen identity; never fuzzy-merged."""

    module: str
    screen: str


@dataclass(frozen=True)
class ScreenStatistics:
    screen_key: ScreenKey
    screen_name: str
    module_name: str
    original_screen_names: tuple[str, ...]
    original_module_names: tuple[str, ...]
    total_test_cases: int
    valid_test_cases: int
    incomplete_test_cases: int
    has_very_few_scenarios: bool
    test_cases: tuple[ImportedTestCase, ...]


@dataclass(frozen=True)
class ModuleStatistics:
    normalized_module_name: str
    module_name: str
    original_module_names: tuple[str, ...]
    total_test_cases: int
    screen_count: int
    valid_test_cases: int
    incomplete_test_cases: int
    test_cases: tuple[ImportedTestCase, ...]


@dataclass(frozen=True)
class ScreenAnalysis:
    screen_name: str
    module_name: str
    total_test_cases: int
    valid_test_cases: int
    incomplete_test_cases: int
    potential_duplicates: int
    coverage_summary: dict[str, int]
    test_cases: tuple[ImportedTestCase, ...]


@dataclass(frozen=True)
class AnalysisResult:
    total_test_cases: int
    screen_analyses: tuple[ScreenAnalysis, ...]
    module_statistics: tuple[ModuleStatistics, ...]
    incomplete_case_report: tuple[IncompleteCaseFinding, ...]
    duplicate_report: tuple[DuplicateFinding, ...]
    coverage_report: tuple[CoverageFinding, ...]
    duplicate_candidate_limit_reached: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly representation while retaining full trace refs."""
        from dataclasses import asdict

        def json_safe(value: Any) -> Any:
            if isinstance(value, Enum):
                return value.value
            if isinstance(value, (datetime, date)):
                return value.isoformat()
            if isinstance(value, bool):
                return value
            if isinstance(value, dict):
                return {str(key): json_safe(item) for key, item in value.items()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return [json_safe(item) for item in value]
            if isinstance(value, int):
                return int(value)
            if isinstance(value, float):
                if not math.isfinite(value):
                    return None
                return float(value)
            if isinstance(value, Number):
                if isinstance(value, complex):
                    return str(value)
                if hasattr(value, "item"):
                    return json_safe(value.item())
                return str(value)
            if value is None or isinstance(value, (str, bool)):
                return value
            return str(value)

        return json_safe(asdict(self))
