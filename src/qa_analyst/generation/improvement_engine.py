"""Review-only suggestions for incomplete standardized test cases."""

from collections import defaultdict
import hashlib
import re
from typing import Iterable, Protocol

from src.qa_analyst.ai.case_improvement import CaseImprovementResult, improve_vague_scenarios
from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory
from src.qa_analyst.analysis.results import AnalysisResult, CaseReference, IncompleteCaseFinding
from src.qa_analyst.analysis.text_utils import case_reference
from src.qa_analyst.models.improvement import (
    ImprovementItem,
    ImprovementResult,
    ImprovementSuggestion,
    ImprovementType,
    ProviderOutcome,
    ProviderState,
)
from src.qa_analyst.models.imported_case import ImportedTestCase
from src.qa_analyst.models.standardized_case import StandardizedFieldStatus, StandardizedTestCase
from src.qa_analyst.generation.standardizer import standardize_test_case


_FIELD_ISSUES = {
    "missing_scenario": ("title", "test_scenario"),
    "missing_test_steps": ("test_steps", "test_steps"),
    "missing_expected_result": ("expected_result", "expected_result"),
    "missing_priority": ("priority", "priority"),
    "missing_screen": ("screen_name", "screen_name"),
}
_STANDARD_FIELDS = {
    "test_case_id": "test_case_id",
    "module": "module",
    "screen_name": "screen_name",
    "test_scenario": "title",
    "preconditions": "preconditions",
    "test_steps": "test_steps",
    "expected_result": "expected_result",
    "priority": "priority",
}
_SAFE_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "for", "from",
    "has", "have", "in", "into", "is", "it", "of", "on", "or", "the", "this", "to", "was",
    "were", "will", "with", "verify", "check", "test", "scenario", "case",
})


class ImprovementProvider(Protocol):
    """Provider interface required by the existing Phase 4 service."""

    model: str

    def generate_structured(self, prompt: str, response_schema: type) -> str: ...


class _FailureSafeProvider:
    """Translate unexpected injected-provider errors into safe typed failures."""

    def __init__(self, provider: ImprovementProvider) -> None:
        self._provider = provider
        self.request_count = 0
        self.success_count = 0

    @property
    def model(self) -> str:
        return self._provider.model

    def generate_structured(self, prompt: str, response_schema: type) -> str:
        from src.qa_analyst.ai.gemini_provider import GeminiProviderError

        try:
            self.request_count += 1
            result = self._provider.generate_structured(prompt, response_schema)
            self.success_count += 1
            return result
        except GeminiProviderError:
            raise
        except Exception:
            raise GeminiProviderError(
                GeminiErrorCategory.REQUEST_FAILED,
                "The improvement provider failed; sensitive details were withheld.",
            ) from None


def _suggestion_id(
    reference: CaseReference,
    field_name: str,
    improvement_type: ImprovementType,
    original_value: str | None,
    suggested_value: str | None,
) -> str:
    identity = "\0".join((
        reference.source_filename,
        reference.worksheet_name,
        str(reference.original_row_number),
        field_name,
        improvement_type.value,
        repr(original_value),
        suggested_value or "",
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _make_item(
    reference: CaseReference,
    field_name: str,
    improvement_type: ImprovementType,
    original_value: str | None,
    suggested_value: str | None,
    explanation: str,
    evidence: tuple[str, ...] = (),
    confidence: float | None = None,
) -> ImprovementItem:
    suggestion = ImprovementSuggestion(
        suggestion_id=_suggestion_id(reference, field_name, improvement_type, original_value, suggested_value),
        source_reference=reference,
        field_name=field_name,
        improvement_type=improvement_type,
        original_value=original_value,
        suggested_value=suggested_value,
        explanation=explanation,
        evidence=evidence,
        confidence=confidence,
    )
    return ImprovementItem(suggestion)


def _deterministic_suggestions(
    cases: tuple[ImportedTestCase, ...],
    standardized: tuple[StandardizedTestCase, ...],
    findings: tuple[IncompleteCaseFinding, ...],
) -> list[ImprovementItem]:
    by_key: dict[tuple[str, str, int], list[tuple[ImportedTestCase, StandardizedTestCase]]] = defaultdict(list)
    for case, normalized in zip(cases, standardized):
        by_key[case_reference(case).key].append((case, normalized))

    seen: set[tuple[tuple[str, str, int], str]] = set()
    suggestions: list[ImprovementItem] = []

    def add(reference: CaseReference, field_name: str, original_value: str | None, reason: str) -> None:
        marker = (reference.key, field_name)
        if marker in seen:
            return
        seen.add(marker)
        suggestions.append(_make_item(
            reference,
            field_name,
            ImprovementType.CLARIFICATION_REQUIRED,
            original_value,
            None,
            reason,
        ))

    for finding in findings:
        if finding.issue_code == "vague_scenario":
            continue  # Phase 4 owns wording rewrites for these findings.
        target = _FIELD_ISSUES.get(finding.issue_code)
        if target is None:
            continue
        if len(by_key.get(finding.test_case_reference.key, ())) != 1:
            continue
        field_name, canonical = target
        source_case, normalized = by_key[finding.test_case_reference.key][0]
        raw_value = normalized.original_values.get(canonical)
        add(
            case_reference(source_case),
            field_name,
            str(raw_value) if raw_value is not None else None,
            finding.reason,
        )

    # Preconditions are not part of Phase 3's detector. Phase 5.1 field states
    # identify an explicitly empty source cell without changing Phase 3 rules.
    for case, normalized in zip(cases, standardized):
        reference = case_reference(case)
        if len(by_key[reference.key]) != 1:
            # A filename/sheet/row collision is an ambiguous source identity.
            continue
        for source_field in normalized.ambiguous_fields:
            target_field = _STANDARD_FIELDS.get(source_field)
            if target_field:
                add(
                    reference,
                    target_field,
                    None,
                    f"Multiple source columns could map to {source_field}; confirm the authoritative source field. No value was selected.",
                )
        for source_field in normalized.missing_fields:
            if source_field not in {"test_case_id", "module", "preconditions"}:
                continue  # Phase 3 findings already cover its supported missing fields.
            target_field = _STANDARD_FIELDS[source_field]
            raw_value = normalized.original_values.get(source_field)
            add(
                reference,
                target_field,
                str(raw_value) if raw_value is not None else None,
                f"The source contains a {source_field.replace('_', ' ')} field, but this row is empty. Confirm or supply the source value; no content was generated.",
            )
        if normalized.status_for("preconditions") is StandardizedFieldStatus.MISSING:
            add(
                reference,
                "preconditions",
                str(normalized.original_values["preconditions"]) if normalized.original_values.get("preconditions") is not None else None,
                "The source contains a preconditions field, but this row is empty. Provide or confirm the required setup; no preconditions were generated.",
            )

    return suggestions


def _supported_wording(original: str, proposed: str) -> bool:
    """Require content words in a rewrite to be present in the source text.

    This conservative lexical gate blocks obvious unsupported additions, but
    cannot establish semantic equivalence; human review remains mandatory.
    """
    original_terms = set(re.findall(r"[\w]+", original.casefold(), flags=re.UNICODE))
    proposed_terms = set(re.findall(r"[\w]+", proposed.casefold(), flags=re.UNICODE))
    original_content = original_terms - _SAFE_WORDS
    proposed_content = proposed_terms - _SAFE_WORDS
    return proposed_content.issubset(original_terms) and original_content.issubset(proposed_terms)


def _ai_suggestions(
    result: CaseImprovementResult,
    source_cases: tuple[ImportedTestCase, ...],
) -> tuple[list[ImprovementItem], list[ProviderOutcome]]:
    output: list[ImprovementItem] = []
    outcomes: list[ProviderOutcome] = []
    source_by_key: dict[tuple[str, str, int], list[CaseReference]] = defaultdict(list)
    for case in source_cases:
        source_by_key[case_reference(case).key].append(case_reference(case))
    for improvement in result.improvements:
        authoritative = source_by_key.get(improvement.source_reference.key, ())
        if len(authoritative) != 1 or authoritative[0] != improvement.source_reference:
            outcomes.append(ProviderOutcome(
                "",
                "",
                ProviderState.FAILED,
                "The wording suggestion did not match a unique supplied source row.",
                improvement.source_reference,
            ))
            continue
        if not _supported_wording(improvement.original_scenario, improvement.improved_scenario):
            outcomes.append(ProviderOutcome(
                "",
                "",
                ProviderState.FAILED,
                "A scenario rewrite introduced content words not found in its cited source text.",
                improvement.source_reference,
            ))
            continue
        output.append(_make_item(
            improvement.source_reference,
            "title",
            ImprovementType.WORDING,
            improvement.original_scenario,
            improvement.improved_scenario,
            "The proposal retains the source content terms; review it to confirm the original meaning is unchanged.",
            evidence=(improvement.original_scenario,),
            confidence=improvement.confidence,
        ))
    return output, outcomes


def _provider_state(
    provider_supplied: bool,
    approved: bool,
    ai_result: CaseImprovementResult | None,
    generated: list[ImprovementItem],
    validation_failures: list[ProviderOutcome],
    request_count: int,
    success_count: int,
) -> tuple[ProviderState, tuple[ProviderOutcome, ...]]:
    if not provider_supplied:
        return ProviderState.NOT_CONFIGURED, ()
    if not approved:
        return ProviderState.UNAVAILABLE, (ProviderOutcome("", "", ProviderState.UNAVAILABLE, "External processing was not approved."),)
    if request_count == 0:
        return ProviderState.NOT_REQUESTED, (ProviderOutcome("", "", ProviderState.NOT_REQUESTED, "No Phase 3 vague-scenario finding required a wording request; no API call was made."),)

    outcomes = list(validation_failures)
    for error in (ai_result.errors if ai_result else ()):
        category = ProviderState.UNAVAILABLE if error.category == GeminiErrorCategory.CONFIGURATION.value else ProviderState.FAILED
        outcomes.append(ProviderOutcome(error.module_name, error.screen_name, category, error.message))
    if generated:
        state = ProviderState.SUCCEEDED
    elif ai_result and ai_result.improvements:
        state = ProviderState.FAILED
    elif outcomes:
        state = ProviderState.UNAVAILABLE if all(item.state is ProviderState.UNAVAILABLE for item in outcomes) else ProviderState.FAILED
    elif success_count:
        state = ProviderState.SUCCEEDED_NO_SUGGESTIONS
    else:
        state = ProviderState.UNAVAILABLE
    return state, tuple(outcomes)


def improve_incomplete_cases(
    cases: Iterable[ImportedTestCase],
    analysis: AnalysisResult,
    *,
    standardized_cases: Iterable[StandardizedTestCase] | None = None,
    provider=None,
    external_processing_approved: bool = False,
) -> ImprovementResult:
    """Create deterministic field recommendations and reuse Phase 4 wording AI.

    Missing content is never generated. The optional provider is called only
    through Phase 4's existing ``improve_vague_scenarios`` service, which scopes
    requests to Phase 3 vague findings and validates source references.
    """
    source_cases = tuple(cases)
    normalized_cases = tuple(standardized_cases) if standardized_cases is not None else tuple(
        standardize_test_case(case) for case in source_cases
    )
    if len(source_cases) != len(normalized_cases):
        raise ValueError("Each imported case must have exactly one standardized case.")
    for case, normalized in zip(source_cases, normalized_cases):
        if (case.source_filename, case.worksheet_name, case.source_row_number) != normalized.traceability:
            raise ValueError("Standardized cases must match imported source filename, worksheet, and row.")

    suggestions = _deterministic_suggestions(source_cases, normalized_cases, analysis.incomplete_case_report)
    ai_result: CaseImprovementResult | None = None
    ai_items: list[ImprovementItem] = []
    validation_outcomes: list[ProviderOutcome] = []
    safe_provider = _FailureSafeProvider(provider) if provider is not None else None
    if provider is not None and external_processing_approved:
        ai_result = improve_vague_scenarios(analysis, safe_provider)
        ai_items, validation_outcomes = _ai_suggestions(ai_result, source_cases)
        suggestions.extend(ai_items)

    provider_state, outcomes = _provider_state(
        provider is not None,
        external_processing_approved,
        ai_result,
        ai_items,
        validation_outcomes,
        safe_provider.request_count if safe_provider is not None else 0,
        safe_provider.success_count if safe_provider is not None else 0,
    )
    return ImprovementResult(tuple(suggestions), provider_state, outcomes)
