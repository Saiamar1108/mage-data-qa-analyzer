"""Immutable improvement suggestions and separately managed review states."""

from dataclasses import dataclass
from enum import Enum

from src.qa_analyst.analysis.results import CaseReference


class ImprovementType(str, Enum):
    """Kinds of review recommendation produced by Phase 5.2."""

    CLARIFICATION_REQUIRED = "Clarification Required"
    WORDING = "Wording"


class ImprovementReviewStatus(str, Enum):
    """Human-controlled status kept outside immutable suggestion content."""

    PENDING_REVIEW = "Pending Review"
    APPROVED = "Approved"
    REJECTED = "Rejected"
    NEEDS_CLARIFICATION = "Needs Clarification"


class ProviderState(str, Enum):
    """Outcome state for optional AI improvement requests."""

    NOT_CONFIGURED = "Not Configured"
    NOT_REQUESTED = "Not Requested"
    UNAVAILABLE = "Unavailable"
    FAILED = "Failed"
    SUCCEEDED = "Succeeded"
    SUCCEEDED_NO_SUGGESTIONS = "Succeeded with no suggestions"


@dataclass(frozen=True)
class ImprovementSuggestion:
    """A source-linked suggestion; this content is never edited in place."""

    suggestion_id: str
    source_reference: CaseReference
    field_name: str
    improvement_type: ImprovementType
    original_value: str | None
    suggested_value: str | None
    explanation: str
    evidence: tuple[str, ...] = ()
    confidence: float | None = None


@dataclass(frozen=True)
class ImprovementReview:
    """Review state record stored separately from suggestion content."""

    suggestion_id: str
    status: ImprovementReviewStatus = ImprovementReviewStatus.PENDING_REVIEW
    reviewer_note: str | None = None


@dataclass(frozen=True)
class ImprovementItem:
    """Suggestion paired with its independently replaceable review record."""

    suggestion: ImprovementSuggestion
    review: ImprovementReview | None = None

    def __post_init__(self) -> None:
        if self.review is None:
            object.__setattr__(self, "review", ImprovementReview(self.suggestion.suggestion_id))
        elif self.review.suggestion_id != self.suggestion.suggestion_id:
            raise ValueError("Review state must reference its suggestion ID.")


@dataclass(frozen=True)
class ProviderOutcome:
    """Per-screen provider result; errors never erase other screen results."""

    module_name: str
    screen_name: str
    state: ProviderState
    message: str | None = None
    source_reference: CaseReference | None = None


@dataclass(frozen=True)
class ImprovementResult:
    """Deterministic and AI suggestions with independent provider outcomes."""

    suggestions: tuple[ImprovementItem, ...]
    provider_state: ProviderState
    provider_outcomes: tuple[ProviderOutcome, ...] = ()
