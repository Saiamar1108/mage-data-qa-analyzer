"""Phase 2/3 to Phase 4 orchestration with reviewable, failure-safe outputs."""

from dataclasses import dataclass
import hashlib
import json
from typing import Protocol

from pydantic import BaseModel

from src.qa_analyst.ai.batch_manager import AIBatchLimitError, AIBatchManager, BatchManagerConfig, ScreenBatchInput
from src.qa_analyst.ai.case_improvement import CaseImprovementResult, improve_vague_scenarios
from src.qa_analyst.ai.coverage_reasoner import CoverageReasoningResult, reason_about_coverage
from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.missing_scenario_analyzer import MissingScenarioAnalysisResult, suggest_missing_scenarios
from src.qa_analyst.ai.responses import AIAnalysisResponse
from src.qa_analyst.ai.semantic_duplicate_analyzer import SemanticDuplicateAnalysisResult, analyze_semantic_duplicates
from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.analysis.rules import AnalysisConfig
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.ingestion.data_validator import DataValidationResult


class StructuredProvider(Protocol):
    model: str

    def generate_structured(self, prompt: str, response_schema: type[BaseModel]) -> str: ...


@dataclass(frozen=True)
class AIIntegrationResult:
    """Rule-based results plus optional review-only AI findings."""

    rule_based_analysis: AnalysisResult
    missing_scenarios: MissingScenarioAnalysisResult
    semantic_duplicates: SemanticDuplicateAnalysisResult
    case_improvements: CaseImprovementResult
    coverage_reasoning: CoverageReasoningResult
    ai_skipped_reason: str | None = None


class CachedStructuredProvider:
    """Cache structured provider requests per screen and stop after failures."""

    def __init__(
        self,
        provider: StructuredProvider,
        manager: AIBatchManager,
        *,
        maximum_calls: int,
    ) -> None:
        self._provider = provider
        self._manager = manager
        self._maximum_calls = maximum_calls
        self._calls = 0
        self._blocked_error: GeminiProviderError | None = None

    @property
    def model(self) -> str:
        return self._provider.model

    @staticmethod
    def _screen_key(prompt: str) -> str:
        try:
            payload = json.loads(prompt.split("\n\n", 1)[1])
            module = str(payload["module"])
            screen = str(payload["screen"])
        except (IndexError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Structured AI prompt must include JSON module and screen context.") from exc
        return f"{module}/{screen}"

    def generate_structured(self, prompt: str, response_schema: type[AIAnalysisResponse]) -> str:
        if self._blocked_error is not None:
            raise self._blocked_error
        if self._calls >= self._maximum_calls:
            error = GeminiProviderError(
                GeminiErrorCategory.CONFIGURATION,
                "The configured AI request limit for this run was reached.",
            )
            self._blocked_error = error
            raise error
        screen_key = self._screen_key(prompt)
        schema_fingerprint = hashlib.sha256(
            json.dumps(response_schema.model_json_schema(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
        operation = f"structured-analysis:{schema_fingerprint}"

        def call_provider(_screen: str, records: tuple[str, ...]) -> str:
            return self._provider.generate_structured(records[0], response_schema)

        try:
            batch_results = self._manager.run(
                [ScreenBatchInput(screen_key, (prompt,))],
                call_provider,
                model=self.model,
                operation=operation,
            )
        except GeminiProviderError as exc:
            self._blocked_error = exc
            raise
        except AIBatchLimitError as exc:
            error = GeminiProviderError(
                GeminiErrorCategory.CONFIGURATION,
                "The configured AI request limit for this run was reached.",
            )
            self._blocked_error = error
            raise error from exc

        if not batch_results:
            raise GeminiProviderError(GeminiErrorCategory.REQUEST_FAILED, "No AI batch result was returned.")
        if not batch_results[0].from_cache:
            self._calls += 1
        return batch_results[0].response


def _empty_ai_results() -> tuple[
    MissingScenarioAnalysisResult,
    SemanticDuplicateAnalysisResult,
    CaseImprovementResult,
    CoverageReasoningResult,
]:
    return (
        MissingScenarioAnalysisResult((), ()),
        SemanticDuplicateAnalysisResult((), ()),
        CaseImprovementResult((), ()),
        CoverageReasoningResult((), ()),
    )


def run_ai_analysis(
    imported: DataValidationResult,
    provider: StructuredProvider,
    *,
    external_processing_approved: bool = False,
    analysis_config: AnalysisConfig | None = None,
    batch_config: BatchManagerConfig | None = None,
) -> AIIntegrationResult:
    """Run Phase 3 directly on Phase 2 cases, then optional AI services.

    External processing is disabled unless the caller explicitly confirms
    company approval. Rule-based analysis is still returned in that case.
    """
    rule_based = analyze_test_cases(imported.cases, analysis_config)
    if not external_processing_approved:
        missing, duplicates, improvements, coverage = _empty_ai_results()
        return AIIntegrationResult(
            rule_based,
            missing,
            duplicates,
            improvements,
            coverage,
            "External processing was not approved; only local rule-based analysis was run.",
        )

    config = batch_config or BatchManagerConfig()
    managed = CachedStructuredProvider(provider, AIBatchManager(config), maximum_calls=config.max_batches_per_run)
    missing = suggest_missing_scenarios(rule_based, managed)
    duplicates = analyze_semantic_duplicates(rule_based, managed)
    improvements = improve_vague_scenarios(rule_based, managed)
    coverage = reason_about_coverage(rule_based, managed)
    return AIIntegrationResult(rule_based, missing, duplicates, improvements, coverage)
