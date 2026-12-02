"""Evidence-constrained missing test scenario suggestions."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Protocol

from src.qa_analyst.ai.gemini_provider import GeminiProviderError
from src.qa_analyst.ai.responses import (
    AIAnalysisResponse,
    AIFindingType,
    AIResponseError,
    validate_and_verify_response,
)
from src.qa_analyst.analysis.duplicate_detector import detect_potential_duplicates
from src.qa_analyst.analysis.results import AnalysisResult, CaseReference, CoverageStatus, DuplicateMatchCategory
from src.qa_analyst.analysis.rules import DuplicateRules
from src.qa_analyst.analysis.text_utils import case_reference, normalize_group_label, normalize_scenario_text
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus
from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.models.scenario_suggestion import (
    ScenarioDuplicate,
    ScenarioGenerationError,
    ScenarioGenerationResult,
    ScenarioSuggestion,
    ScenarioSuggestionItem,
    ScenarioSuggestionReview,
)


class StructuredScenarioProvider(Protocol):
    """Injectable interface implemented by the configured structured provider."""

    def generate_structured(self, prompt: str, response_schema: type[AIAnalysisResponse]) -> str: ...


@dataclass(frozen=True)
class ScenarioGenerationConfig:
    """Controls eligible coverage statuses and duplicate comparison scope."""

    eligible_statuses: frozenset[CoverageStatus] = frozenset({
        CoverageStatus.NOT_EVIDENT,
        CoverageStatus.POSSIBLY_COVERED,
    })

    def __post_init__(self) -> None:
        allowed = {CoverageStatus.NOT_EVIDENT, CoverageStatus.POSSIBLY_COVERED}
        if not self.eligible_statuses or not self.eligible_statuses <= allowed:
            raise ValueError("Scenario generation may only consider Not Evident or Possibly Covered findings.")


_GENERIC_SCENARIO_WORDS = frozenset({
    "a", "an", "the", "and", "or", "for", "to", "of", "on", "in", "with", "using", "when", "whether",
    "verify", "check", "test", "scenario", "case", "value", "values", "field", "fields",
    "expected", "result", "behavior", "behaviour", "positive", "negative", "boundary", "condition",
    "conditions", "validation", "error", "handling", "input", "valid", "invalid", "required", "optional",
    "minimum", "maximum", "limit", "limits", "edge", "reject", "accept", "success", "failure",
})


def _is_lexically_grounded(
    scenario: str,
    categories: set[str],
    cases: tuple[ImportedTestCase, ...],
    module: str,
    screen: str,
) -> bool:
    """Reject feature-specific wording absent from source rows and category."""
    source_tokens = {
        token for case in cases for token in re.findall(r"[^\W_]+", case.test_scenario or "", flags=re.UNICODE)
    }
    category_tokens = {
        token for category in categories
        for token in re.findall(r"[^\W_]+", category, flags=re.UNICODE)
    }
    context_tokens = set(re.findall(r"[^\W_]+", f"{module} {screen}", flags=re.UNICODE))
    allowed = source_tokens | category_tokens | context_tokens | _GENERIC_SCENARIO_WORDS
    proposed = {token.casefold() for token in re.findall(r"[^\W_]+", scenario, flags=re.UNICODE)}
    return proposed <= {token.casefold() for token in allowed}


def _screen_findings(analysis: AnalysisResult, module: str, screen: str, config: ScenarioGenerationConfig):
    module_key, screen_key = normalize_group_label(module), normalize_group_label(screen)
    return tuple(
        finding for finding in analysis.coverage_report
        if normalize_group_label(finding.module_name) == module_key
        and normalize_group_label(finding.screen_name) == screen_key
        and finding.status in config.eligible_statuses
    )


def _prompt(module: str, screen: str, cases: tuple[ImportedTestCase, ...], findings) -> str:
    refs = [case_reference(case) for case in cases]
    payload = {
        "module": module,
        "screen": screen,
        "existing_test_cases": [
            {"reference": _reference_dict(ref), "scenario": ref.original_scenario}
            for ref in refs
        ],
        "candidate_coverage": [
            {"category": finding.coverage_category, "status": finding.status.value,
             "reason": finding.explanation}
            for finding in findings
        ],
    }
    return (
        "Suggest only additional test scenario titles for this exact screen and candidate coverage category. "
        "Coverage findings are signals about descriptions, not proof of application functionality. "
        "Use only behavior and context supported by the supplied source scenarios. Do not invent features, "
        "workflows, rules, UI behavior, steps, expected results, credentials, selectors, or test data. "
        "Do not suggest a category marked Not Applicable, Covered, or Needs Review. If no grounded suggestion "
        "is possible, return no findings. Each finding must use one candidate category, cite one or more exact "
        "source rows from this screen, and set review_status to Pending Review. Return missing_scenario findings only.\n\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def _reference_dict(ref: CaseReference) -> dict[str, object]:
    return {
        "source_filename": ref.source_filename,
        "worksheet_name": ref.worksheet_name,
        "original_row_number": ref.original_row_number,
        "original_test_case_id": ref.original_test_case_id,
    }


def _synthetic_case(scenario: str, module: str, screen: str, row: int) -> ImportedTestCase:
    """Create an isolated in-memory record solely for existing duplicate screening."""
    return ImportedTestCase(
        test_case_id=None, test_scenario=scenario, screen_name=screen, module=module,
        priority=None, test_steps=None, expected_result=None,
        source_filename="__scenario_proposal__", worksheet_name="__generated__", source_row_number=row,
        validation_status=ValidationStatus.NEEDS_REVIEW, validation_issues=(), original_data={},
    )


def generate_missing_scenarios(
    analysis: AnalysisResult,
    provider: StructuredScenarioProvider,
    config: ScenarioGenerationConfig | None = None,
) -> ScenarioGenerationResult:
    """Generate source-linked suggestions without changing any source records.

    Not Evident and Possibly Covered are potential test coverage candidates only.
    Categories marked Not Applicable, Covered, or Needs Review are not sent to AI.
    Each screen is isolated so one request failure does not discard other results.
    """
    configured = config or ScenarioGenerationConfig()
    suggestions: list[ScenarioSuggestionItem] = []
    duplicates: list[ScenarioDuplicate] = []
    errors: list[ScenarioGenerationError] = []
    seen_suggestions: dict[tuple[str, str, str], ScenarioSuggestionItem] = {}

    for screen_data in analysis.screen_analyses:
        module, screen = screen_data.module_name, screen_data.screen_name
        cases = tuple(screen_data.test_cases)
        findings = _screen_findings(analysis, module, screen, configured)
        if not cases or not findings or normalize_group_label(screen).startswith("(unspecified"):
            continue
        categories = {finding.coverage_category for finding in findings}
        try:
            raw = provider.generate_structured(_prompt(module, screen, cases, findings), AIAnalysisResponse)
            verified = validate_and_verify_response(raw, list(cases))
            existing = {normalize_scenario_text(case.test_scenario) for case in cases if case.test_scenario}
            screen_refs = {case_reference(case).key for case in cases}
            cases_by_reference = {case_reference(case).key: case for case in cases}
            candidates: list[tuple[str, str, str, tuple[CaseReference, ...], float]] = []
            for index, finding in enumerate(verified.response.findings):
                if finding.finding_type is not AIFindingType.MISSING_SCENARIO:
                    raise AIResponseError("The response included a finding type not requested for this screen.")
                if finding.screen_name != screen or finding.module_name != module:
                    raise AIResponseError("The response finding did not match the requested module and screen.")
                if finding.coverage_category not in categories:
                    raise AIResponseError("The response referenced a coverage category that was not eligible for this screen.")
                scenario = (finding.suggested_scenario or "").strip()
                evidence = verified.references_for(index)
                if not scenario or not evidence or any(ref.key not in screen_refs for ref in evidence):
                    raise AIResponseError("A suggestion was empty or did not cite source evidence from this screen.")
                evidence_cases = tuple(cases_by_reference[reference.key] for reference in evidence)
                if not _is_lexically_grounded(scenario, categories, evidence_cases, module, screen):
                    raise AIResponseError("A suggestion introduced feature-specific wording absent from its cited source context.")
                if normalize_scenario_text(scenario) in existing:
                    ref = next(case_reference(case) for case in cases if normalize_scenario_text(case.test_scenario) == normalize_scenario_text(scenario))
                    duplicates.append(ScenarioDuplicate(scenario, finding.coverage_category or "", ref, 1.0,
                        DuplicateMatchCategory.EXACT_DUPLICATE, "The proposed scenario matches an existing scenario after text normalization."))
                    continue
                coverage_finding = next(
                    item for item in findings if item.coverage_category == finding.coverage_category
                )
                explanation = (
                    f"Potential test coverage candidate: Phase 3 classified this category as "
                    f"{coverage_finding.status.value} because {coverage_finding.explanation} "
                    "This does not confirm that application functionality is missing."
                )
                candidates.append((scenario, finding.coverage_category or "", explanation, evidence, finding.confidence))

            # Screen-local comparison of existing rows and the suggestions as one set.
            proposed_records = list(cases)
            for offset, (scenario, _category, _why, _evidence, _confidence) in enumerate(candidates, start=1):
                proposed_records.append(_synthetic_case(scenario, module, screen, offset))
            duplicate_result = detect_potential_duplicates(
                proposed_records, DuplicateRules(),
            )
            duplicate_keys = {finding.second_test_case_reference.key: finding for finding in duplicate_result.findings
                              if finding.second_test_case_reference.source_filename == "__scenario_proposal__"}
            for offset, (scenario, category, why, evidence, confidence) in enumerate(candidates, start=1):
                key = (normalize_group_label(module), normalize_group_label(screen), normalize_scenario_text(scenario))
                finding = duplicate_keys.get(("__scenario_proposal__", "__generated__", offset))
                if finding is not None:
                    if finding.first_test_case_reference.source_filename == "__scenario_proposal__":
                        prior_offset = finding.first_test_case_reference.original_row_number - 1
                        match_ref = candidates[prior_offset - 1][3][0]
                    else:
                        match_ref = finding.first_test_case_reference
                    duplicates.append(ScenarioDuplicate(scenario, category, match_ref, finding.similarity_score,
                                                        finding.match_category, finding.explanation))
                    continue
                if key in seen_suggestions:
                    prior = seen_suggestions[key].suggestion
                    duplicates.append(ScenarioDuplicate(scenario, category, prior.evidence[0], 1.0,
                                                        DuplicateMatchCategory.EXACT_DUPLICATE,
                                                        "The suggestion duplicates another proposal in this analysis run."))
                    continue
                digest = hashlib.sha256(("|".join((module, screen, category, scenario))).encode("utf-8")).hexdigest()[:20]
                suggestion = ScenarioSuggestion(digest, module, screen, category, scenario, why, evidence, confidence)
                item = ScenarioSuggestionItem(suggestion, ScenarioSuggestionReview(digest))
                suggestions.append(item)
                seen_suggestions[key] = item
        except GeminiProviderError as exc:
            errors.append(ScenarioGenerationError(module, screen, exc.category.value, str(exc)))
        except AIResponseError as exc:
            errors.append(ScenarioGenerationError(module, screen, "response_validation", str(exc)))
        except Exception:
            errors.append(ScenarioGenerationError(
                module, screen, "request_failed",
                "The scenario generation provider failed; sensitive details were withheld.",
            ))

    return ScenarioGenerationResult(tuple(suggestions), tuple(duplicates), tuple(errors))
