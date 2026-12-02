"""Immutable structured test-case rewrite proposals and review records."""

from dataclasses import dataclass
from enum import Enum

from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.models.improvement import ProviderState


class RewriteField(str, Enum):
    """Existing case fields that may receive style-only rewrite proposals."""

    SCENARIO_TITLE = "title"
    PRECONDITIONS = "preconditions"
    TEST_STEPS = "test_steps"
    EXPECTED_RESULT = "expected_result"


@dataclass(frozen=True)
class RewriteSuggestion:
    """A rewrite proposal, retaining both raw and standardized source text."""

    suggestion_id: str
    source_reference: CaseReference
    field: RewriteField
    original_value: str
    standardized_value: str
    rewritten_value: str
    explanation: str
    evidence: tuple[str, ...]
    confidence: float


@dataclass(frozen=True)
class RewriteReview:
    """Review state stored separately from immutable rewrite content."""

    suggestion_id: str
    status: ReviewStatus = ReviewStatus.PENDING_REVIEW
    reviewer: str | None = None
    comment: str | None = None


@dataclass(frozen=True)
class RewriteItem:
    """A proposal paired with an independently replaceable review record."""

    suggestion: RewriteSuggestion
    review: RewriteReview | None = None

    def __post_init__(self) -> None:
        if self.review is None:
            object.__setattr__(self, "review", RewriteReview(self.suggestion.suggestion_id))
        elif self.review.suggestion_id != self.suggestion.suggestion_id:
            raise ValueError("Review state must reference its rewrite suggestion ID.")


@dataclass(frozen=True)
class RewriteProviderOutcome:
    """Safe provider outcome for one screen batch."""

    module_name: str
    screen_name: str
    state: ProviderState
    message: str | None = None


@dataclass(frozen=True)
class RewriteResult:
    """Rewrites and safe provider state, with all inputs left untouched."""

    suggestions: tuple[RewriteItem, ...]
    provider_state: ProviderState
    provider_outcomes: tuple[RewriteProviderOutcome, ...] = ()
