"""Review-only test scenario proposals and duplicate screening results."""

from dataclasses import dataclass
from enum import Enum

from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.analysis.results import CaseReference, DuplicateMatchCategory


class ScenarioSupport(str, Enum):
    """How the available records support a proposed scenario."""

    SOURCE_SUPPORTED = "Source Supported"
    NEEDS_CLARIFICATION = "Needs Clarification"


@dataclass(frozen=True)
class ScenarioSuggestion:
    """Immutable scenario proposal, separate from imported and rewritten cases."""

    suggestion_id: str
    module_name: str
    screen_name: str
    coverage_category: str
    scenario: str
    explanation: str
    evidence: tuple[CaseReference, ...]
    confidence: float
    support: ScenarioSupport = ScenarioSupport.SOURCE_SUPPORTED


@dataclass(frozen=True)
class ScenarioSuggestionReview:
    """Human review status stored separately from suggestion content."""

    suggestion_id: str
    status: ReviewStatus = ReviewStatus.PENDING_REVIEW


@dataclass(frozen=True)
class ScenarioSuggestionItem:
    suggestion: ScenarioSuggestion
    review: ScenarioSuggestionReview

    def __post_init__(self) -> None:
        if self.review.suggestion_id != self.suggestion.suggestion_id:
            raise ValueError("Review state must reference its scenario suggestion ID.")


@dataclass(frozen=True)
class ScenarioDuplicate:
    """A generated proposal screened as duplicating or overlapping a case."""

    scenario: str
    coverage_category: str
    matched_reference: CaseReference
    similarity_score: float
    match_category: DuplicateMatchCategory
    explanation: str


@dataclass(frozen=True)
class ScenarioGenerationError:
    module_name: str
    screen_name: str
    category: str
    message: str


@dataclass(frozen=True)
class ScenarioGenerationResult:
    suggestions: tuple[ScenarioSuggestionItem, ...]
    duplicates: tuple[ScenarioDuplicate, ...]
    errors: tuple[ScenarioGenerationError, ...]
