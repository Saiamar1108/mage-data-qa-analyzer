"""Unified read models for review queue items and their source identities."""

from dataclasses import dataclass
from enum import Enum
import json

from src.qa_analyst.ai.review_store import ReviewStatus


class ReviewCategory(str, Enum):
    STANDARDIZED_CASE = "phase5.1.standardized_case"
    IMPROVEMENT = "phase5.2.improvement"
    REWRITE = "phase5.3.rewrite"
    MISSING_SCENARIO = "phase5.4.missing_scenario"


@dataclass(frozen=True)
class ReviewSourceReference:
    """Canonical row identity retaining the original case identifier as metadata."""

    source_filename: str
    worksheet_name: str
    original_row_number: int
    original_test_case_id: str | None = None
    original_scenario: str | None = None

    @property
    def key(self) -> tuple[str, str, int]:
        return self.source_filename, self.worksheet_name, self.original_row_number


@dataclass(frozen=True)
class UnifiedReviewItem:
    """Immutable review state and serialized suggestion content snapshot."""

    review_item_id: str
    category: ReviewCategory
    content_json: str
    status: ReviewStatus
    module_name: str | None
    screen_name: str | None
    source_references: tuple[ReviewSourceReference, ...]
    reviewer: str | None
    comment: str | None
    created_at: str
    updated_at: str
    content_hash: str

    @property
    def content(self) -> dict:
        """Return a detached content value; changing it cannot alter the stored snapshot."""
        return json.loads(self.content_json)
