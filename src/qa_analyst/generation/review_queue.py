"""Unified adapters and human review workflow for Phase 5 suggestion types."""

from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
import hashlib
import json
import math
from typing import Any, Iterable, Mapping

from src.qa_analyst.ai.review_store import ReviewEvent, ReviewRecord, ReviewStateError, ReviewStatus, ReviewStore
from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.models.improvement import ImprovementItem, ImprovementReviewStatus
from src.qa_analyst.models.imported_case import ImportedTestCase
from src.qa_analyst.models.review import ReviewCategory, ReviewSourceReference, UnifiedReviewItem
from src.qa_analyst.models.rewrite import RewriteItem
from src.qa_analyst.models.scenario_suggestion import ScenarioSuggestionItem
from src.qa_analyst.models.standardized_case import StandardizedTestCase


SourceKey = tuple[str, str, int]
CaseContext = Mapping[SourceKey, tuple[str | None, str | None]]


def _json_value(value: Any) -> Any:
    """Convert domain and spreadsheet values to deterministic finite JSON data."""
    if is_dataclass(value):
        return _json_value(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_json_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "item"):
        try:
            return _json_value(value.item())
        except (TypeError, ValueError):
            pass
    return str(value)


def _source_dict(reference: ReviewSourceReference) -> dict[str, Any]:
    return {
        "source_filename": reference.source_filename,
        "worksheet_name": reference.worksheet_name,
        "original_row_number": reference.original_row_number,
        "original_test_case_id": reference.original_test_case_id,
        "original_scenario": reference.original_scenario,
    }


def _from_case_reference(reference: CaseReference) -> ReviewSourceReference:
    return ReviewSourceReference(
        reference.source_filename,
        reference.worksheet_name,
        reference.original_row_number,
        reference.original_test_case_id,
        reference.original_scenario,
    )


def _module_screen(reference: ReviewSourceReference, context: CaseContext | None) -> tuple[str | None, str | None]:
    return (context or {}).get(reference.key, (None, None))


def _stable_id(category: ReviewCategory, identity: str) -> str:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{category.value}:{digest}"


def _standardized_snapshot(case: StandardizedTestCase) -> dict[str, Any]:
    return _json_value(case)


class ReviewQueueService:
    """Normalize unlike suggestion records into one persistent, filterable queue.

    The service stores immutable snapshots and delegates status/history storage
    to the existing SQLite ReviewStore. It never writes review status back into
    source or generation models.
    """

    def __init__(self, store: ReviewStore):
        self.store = store

    @staticmethod
    def _canonical_content(content: dict[str, Any]) -> str:
        return json.dumps(_json_value(content), ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))

    def _register(
        self,
        review_item_id: str,
        category: ReviewCategory,
        content: dict[str, Any],
        sources: tuple[ReviewSourceReference, ...],
        module_name: str | None,
        screen_name: str | None,
        *,
        is_pending: bool,
    ) -> UnifiedReviewItem:
        canonical = json.loads(self._canonical_content(content))
        refs = tuple(_source_dict(source) for source in sources)
        try:
            existing = self.store.get(review_item_id)
        except ReviewStateError:
            existing = None
        if existing is None and not is_pending:
            raise ReviewStateError("A suggestion without a central review record must start Pending Review.")
        if existing is not None:
            digest = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")).hexdigest()
            if (
                existing.finding_type != category.value
                or existing.content_hash != digest
                or existing.module_name != module_name
                or existing.screen_name != screen_name
                or existing.source_references != refs
            ):
                raise ReviewStateError("The review item ID already exists with different immutable content.")
        record = self.store.register_pending(
            review_item_id,
            category.value,
            canonical,
            module_name=module_name,
            screen_name=screen_name,
            source_references=refs,
        )
        return self._to_item(record)

    @staticmethod
    def _to_item(record: ReviewRecord) -> UnifiedReviewItem:
        category = record.finding_type
        if category not in {item.value for item in ReviewCategory}:
            raise ReviewStateError("Stored review type is not a supported unified suggestion category.")
        sources = tuple(ReviewSourceReference(
            source_filename=str(ref.get("source_filename", "")),
            worksheet_name=str(ref.get("worksheet_name", "")),
            original_row_number=int(ref.get("original_row_number", 0)),
            original_test_case_id=ref.get("original_test_case_id"),
            original_scenario=ref.get("original_scenario"),
        ) for ref in record.source_references)
        return UnifiedReviewItem(
            review_item_id=record.finding_id,
            category=ReviewCategory(category),
            content_json=ReviewQueueService._canonical_content(record.content),
            status=record.status,
            module_name=record.module_name,
            screen_name=record.screen_name,
            source_references=sources,
            reviewer=record.reviewer,
            comment=record.comment,
            created_at=record.created_at,
            updated_at=record.updated_at,
            content_hash=record.content_hash,
        )

    def add_standardized_case(
        self,
        case: StandardizedTestCase,
    ) -> UnifiedReviewItem:
        source = ReviewSourceReference(
            case.source_filename, case.worksheet_name, case.excel_row_number,
            str(case.original_test_case_id) if case.original_test_case_id is not None else None,
            str(case.original_scenario) if case.original_scenario is not None else None,
        )
        identity = "\0".join((source.source_filename, source.worksheet_name, str(source.original_row_number)))
        module, screen = case.module, case.screen_name
        return self._register(
            _stable_id(ReviewCategory.STANDARDIZED_CASE, identity), ReviewCategory.STANDARDIZED_CASE,
            _standardized_snapshot(case), (source,), module, screen,
            is_pending=case.review_status == ReviewStatus.PENDING_REVIEW.value,
        )

    def add_improvement(
        self,
        item: ImprovementItem,
        *,
        case_context: CaseContext | None = None,
    ) -> UnifiedReviewItem:
        suggestion = item.suggestion
        source = _from_case_reference(suggestion.source_reference)
        module, screen = _module_screen(source, case_context)
        status = item.review.status if item.review else ImprovementReviewStatus.PENDING_REVIEW
        return self._register(
            f"{ReviewCategory.IMPROVEMENT.value}:{suggestion.suggestion_id}", ReviewCategory.IMPROVEMENT,
            _json_value(suggestion), (source,), module, screen,
            is_pending=status is ImprovementReviewStatus.PENDING_REVIEW,
        )

    def add_rewrite(
        self,
        item: RewriteItem,
        *,
        case_context: CaseContext | None = None,
    ) -> UnifiedReviewItem:
        suggestion = item.suggestion
        source = _from_case_reference(suggestion.source_reference)
        module, screen = _module_screen(source, case_context)
        status = item.review.status if item.review else ReviewStatus.PENDING_REVIEW
        return self._register(
            f"{ReviewCategory.REWRITE.value}:{suggestion.suggestion_id}", ReviewCategory.REWRITE,
            _json_value(suggestion), (source,), module, screen,
            is_pending=status is ReviewStatus.PENDING_REVIEW,
        )

    def add_scenario(self, item: ScenarioSuggestionItem) -> UnifiedReviewItem:
        suggestion = item.suggestion
        sources = tuple(sorted((_from_case_reference(ref) for ref in suggestion.evidence), key=lambda ref: ref.key))
        if not sources:
            raise ReviewStateError("A missing-scenario suggestion must include source traceability.")
        source_identity = "\0".join(
            "\0".join((source.source_filename, source.worksheet_name, str(source.original_row_number)))
            for source in sources
        )
        identity = f"{suggestion.suggestion_id}\0{source_identity}"
        content = _json_value(suggestion)
        status = item.review.status if item.review else ReviewStatus.PENDING_REVIEW
        return self._register(
            _stable_id(ReviewCategory.MISSING_SCENARIO, identity), ReviewCategory.MISSING_SCENARIO,
            content, sources, suggestion.module_name, suggestion.screen_name,
            is_pending=status is ReviewStatus.PENDING_REVIEW,
        )

    def register_all(
        self,
        *,
        standardized_cases: Iterable[StandardizedTestCase] = (),
        improvements: Iterable[ImprovementItem] = (),
        rewrites: Iterable[RewriteItem] = (),
        scenarios: Iterable[ScenarioSuggestionItem] = (),
        source_cases: Iterable[ImportedTestCase] = (),
        case_context: CaseContext | None = None,
    ) -> tuple[UnifiedReviewItem, ...]:
        """Register records from each engine and return their central queue views."""
        source_groups: dict[SourceKey, list[ImportedTestCase]] = {}
        for case in source_cases:
            key = (case.source_filename, case.worksheet_name, case.source_row_number)
            source_groups.setdefault(key, []).append(case)
        resolved_context: dict[SourceKey, tuple[str | None, str | None]] = {
            key: (records[0].module, records[0].screen_name)
            for key, records in source_groups.items() if len(records) == 1
        }
        if case_context:
            resolved_context.update(case_context)
        result = [self.add_standardized_case(case) for case in standardized_cases]
        result.extend(self.add_improvement(item, case_context=resolved_context) for item in improvements)
        result.extend(self.add_rewrite(item, case_context=resolved_context) for item in rewrites)
        result.extend(self.add_scenario(item) for item in scenarios)
        return tuple(result)

    def list_queue(
        self,
        *,
        category: ReviewCategory | None = None,
        status: ReviewStatus | None = None,
        module_name: str | None = None,
        screen_name: str | None = None,
    ) -> tuple[UnifiedReviewItem, ...]:
        """Filter the central queue using exact module and screen labels."""
        records = self.store.list_records(
            status,
            finding_type=category.value if category else None,
            module_name=module_name,
            screen_name=screen_name,
        )
        return tuple(self._to_item(record) for record in records if record.finding_type in {item.value for item in ReviewCategory})

    def approved_items(self, *, category: ReviewCategory | None = None) -> tuple[UnifiedReviewItem, ...]:
        """Return centrally approved items for future export integrations."""
        return self.list_queue(category=category, status=ReviewStatus.APPROVED)

    def _decision(
        self,
        review_item_id: str,
        status: ReviewStatus,
        *,
        reviewer: str | None,
        comment: str | None,
        reason: str | None,
        action_id: str | None,
    ) -> UnifiedReviewItem:
        if status in {ReviewStatus.REJECTED, ReviewStatus.NEEDS_CLARIFICATION} and not (reason or "").strip():
            label = "rejection reason" if status is ReviewStatus.REJECTED else "clarification request"
            raise ValueError(f"A non-empty {label} is required.")
        current = self.store.get(review_item_id)
        effective_action_id = action_id or hashlib.sha256("\0".join((
            review_item_id, current.status.value, status.value, reviewer or "", comment or "", reason or "",
        )).encode("utf-8")).hexdigest()
        record = self.store.transition(
            review_item_id, status, reviewer=reviewer, comment=comment,
            reason=reason, action_id=effective_action_id,
        )
        return self._to_item(record)

    def approve(
        self, review_item_id: str, *, reviewer: str | None = None,
        comment: str | None = None, action_id: str | None = None,
    ) -> UnifiedReviewItem:
        return self._decision(review_item_id, ReviewStatus.APPROVED, reviewer=reviewer,
                              comment=comment, reason=None, action_id=action_id)

    def reject(
        self, review_item_id: str, reason: str, *, reviewer: str | None = None,
        comment: str | None = None, action_id: str | None = None,
    ) -> UnifiedReviewItem:
        return self._decision(review_item_id, ReviewStatus.REJECTED, reviewer=reviewer,
                              comment=comment, reason=reason, action_id=action_id)

    def request_clarification(
        self, review_item_id: str, question: str, *, reviewer: str | None = None,
        comment: str | None = None, action_id: str | None = None,
    ) -> UnifiedReviewItem:
        return self._decision(review_item_id, ReviewStatus.NEEDS_CLARIFICATION, reviewer=reviewer,
                              comment=comment, reason=question, action_id=action_id)

    def return_to_pending(
        self, review_item_id: str, *, reviewer: str | None = None,
        comment: str | None = None, action_id: str | None = None,
    ) -> UnifiedReviewItem:
        return self._decision(review_item_id, ReviewStatus.PENDING_REVIEW, reviewer=reviewer,
                              comment=comment, reason=None, action_id=action_id)

    def add_comment(
        self, review_item_id: str, comment: str, *, reviewer: str | None = None,
        action_id: str | None = None,
    ) -> UnifiedReviewItem:
        current = self.store.get(review_item_id)
        effective_action_id = action_id or hashlib.sha256("\0".join((
            review_item_id, current.status.value, reviewer or "", comment,
        )).encode("utf-8")).hexdigest()
        record = self.store.add_comment(review_item_id, comment, reviewer=reviewer, action_id=effective_action_id)
        return self._to_item(record)

    def events(self, review_item_id: str) -> tuple[ReviewEvent, ...]:
        return self.store.events(review_item_id)

    def history(self, review_item_id: str):
        """Return status-only transition history for compatibility with older callers."""
        return self.store.history(review_item_id)
