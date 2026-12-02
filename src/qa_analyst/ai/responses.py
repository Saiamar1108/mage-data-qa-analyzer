"""Pydantic response contracts and source-reference verification for Gemini."""

from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.models.imported_case import ImportedTestCase


class AIResponseError(ValueError):
    """Safe validation failure; raw model output is never included."""


class AIFindingType(str, Enum):
    MISSING_SCENARIO = "missing_scenario"
    SEMANTIC_DUPLICATE = "semantic_duplicate"
    SCENARIO_IMPROVEMENT = "scenario_improvement"
    COVERAGE_REASONING = "coverage_reasoning"


class AIReviewStatus(str, Enum):
    PENDING_REVIEW = "Pending Review"


class AIReference(BaseModel):
    """Reference locator returned by the model, checked against imported rows."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source_filename: str = Field(min_length=1)
    worksheet_name: str = Field(min_length=1)
    original_row_number: int = Field(ge=1)
    original_test_case_id: str | None = None


class AIAnalysisFinding(BaseModel):
    """One structured, review-only model finding.

    The schema intentionally excludes generated steps, expected results, or
    automation code. Later task-specific services add tighter constraints.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    finding_type: AIFindingType
    explanation: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    source_references: list[AIReference] = Field(default_factory=list)
    screen_name: str | None = None
    module_name: str | None = None
    suggested_scenario: str | None = None
    improved_scenario: str | None = None
    coverage_category: str | None = None
    review_status: AIReviewStatus = AIReviewStatus.PENDING_REVIEW


class AIAnalysisResponse(BaseModel):
    """Top-level structured response consumed by Phase 4 services."""

    model_config = ConfigDict(extra="forbid", strict=True)

    findings: list[AIAnalysisFinding]


@dataclass(frozen=True)
class VerifiedAIResponse:
    """Validated model response plus authoritative source records per finding."""

    response: AIAnalysisResponse
    finding_source_references: tuple[tuple[CaseReference, ...], ...]

    def references_for(self, finding_index: int) -> tuple[CaseReference, ...]:
        """Return canonical traceability references for a response finding."""
        return self.finding_source_references[finding_index]


def validate_and_verify_response(
    raw_response: str,
    source_cases: tuple[ImportedTestCase, ...] | list[ImportedTestCase],
) -> VerifiedAIResponse:
    """Parse strict JSON and verify every model-supplied locator against rows.

    Errors intentionally do not include model output, cell contents, or API
    details, since those may contain confidential workbook data.
    """
    if not isinstance(raw_response, str) or not raw_response.strip():
        raise AIResponseError("Gemini response was empty or not text.")
    try:
        response = AIAnalysisResponse.model_validate_json(raw_response)
    except ValidationError as exc:
        has_json_error = any(error.get("type") == "json_invalid" for error in exc.errors())
        message = "Gemini response was not valid JSON." if has_json_error else "Gemini response did not match the required schema."
        raise AIResponseError(message) from None

    by_key: dict[tuple[str, str, int], list[CaseReference]] = {}
    for case in source_cases:
        reference = case_reference(case)
        by_key.setdefault(reference.key, []).append(reference)

    verified_findings: list[tuple[CaseReference, ...]] = []
    for finding in response.findings:
        finding_references: list[CaseReference] = []
        seen: set[tuple[str, str, int]] = set()
        for proposed in finding.source_references:
            key = (proposed.source_filename, proposed.worksheet_name, proposed.original_row_number)
            candidates = by_key.get(key, [])
            if len(candidates) != 1:
                raise AIResponseError("Gemini referenced a source row that is missing or ambiguous.")
            authoritative = candidates[0]
            if (
                proposed.original_test_case_id is not None
                and proposed.original_test_case_id != authoritative.original_test_case_id
            ):
                raise AIResponseError("Gemini supplied a test case ID that does not match the referenced source row.")
            if key not in seen:
                finding_references.append(authoritative)
                seen.add(key)
        verified_findings.append(tuple(finding_references))

    return VerifiedAIResponse(response, tuple(verified_findings))
