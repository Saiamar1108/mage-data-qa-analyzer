"""Offline tests for screen-specific AI missing-scenario suggestions."""

import json

from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.missing_scenario_analyzer import suggest_missing_scenarios
from src.qa_analyst.ai.responses import AIReviewStatus
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from tests.test_analysis_engine import make_case


class FakeStructuredProvider:
    def __init__(self, *, failure=None):
        self.prompts = []
        self.failure = failure

    def generate_structured(self, prompt, response_schema):
        self.prompts.append((prompt, response_schema))
        if self.failure:
            raise self.failure
        user_data = json.loads(prompt.split("\n\n", 1)[1])
        reference = user_data["existing_test_cases"][0]["reference"]
        finding = {
            "finding_type": "missing_scenario",
            "explanation": "Existing scenarios cover ordinary values but provide evidence for checking a field boundary.",
            "confidence": 0.76,
            "source_references": [reference],
            "screen_name": user_data["screen"],
            "module_name": user_data["module"],
            "suggested_scenario": f"Check a boundary value on {user_data['screen']}.",
            "review_status": "Pending Review",
        }
        return json.dumps({"findings": [finding]})


def test_suggestions_are_generated_per_screen_with_verified_evidence_and_pending_review():
    cases = [
        make_case(2, "Create user with valid details", "Users", "Admin"),
        make_case(3, "Edit user name", "Users", "Admin"),
        make_case(4, "Create role with valid details", "Roles", "Admin"),
    ]
    analysis = analyze_test_cases(cases)
    provider = FakeStructuredProvider()

    result = suggest_missing_scenarios(analysis, provider)

    assert len(provider.prompts) == 2
    assert len(result.suggestions) == 2
    assert result.errors == ()
    assert {item.screen_name for item in result.suggestions} == {"Users", "Roles"}
    assert all(item.review_status is AIReviewStatus.PENDING_REVIEW for item in result.suggestions)
    assert all(item.confidence == 0.76 and item.explanation for item in result.suggestions)
    assert all(item.evidence[0].original_scenario in {"Create user with valid details", "Edit user name", "Create role with valid details"} for item in result.suggestions)
    assert all(schema.__name__ == "AIAnalysisResponse" for _, schema in provider.prompts)
    assert all('"rule_based_coverage"' in prompt and '"existing_test_cases"' in prompt for prompt, _ in provider.prompts)
    assert [case.test_scenario for case in cases] == ["Create user with valid details", "Edit user name", "Create role with valid details"]


def test_provider_failure_is_returned_without_fabricating_suggestions():
    analysis = analyze_test_cases([make_case(2, "Create user")])
    provider = FakeStructuredProvider(failure=GeminiProviderError(
        GeminiErrorCategory.QUOTA_EXHAUSTED,
        "Gemini quota or rate limit was reached; no retry or fallback was attempted.",
    ))

    result = suggest_missing_scenarios(analysis, provider)

    assert result.suggestions == ()
    assert len(result.errors) == 1
    assert result.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
    assert "no retry" in result.errors[0].message


def test_non_screen_evidence_is_rejected_and_original_analysis_remains_usable():
    class WrongScreenProvider(FakeStructuredProvider):
        def generate_structured(self, prompt, response_schema):
            data = json.loads(prompt.split("\n\n", 1)[1])
            ref = data["existing_test_cases"][0]["reference"]
            return json.dumps({"findings": [{
                "finding_type": "missing_scenario",
                "explanation": "unsupported cross-screen claim",
                "confidence": 0.8,
                "source_references": [ref],
                "screen_name": "Another Screen",
                "module_name": data["module"],
                "suggested_scenario": "A scenario for another screen",
                "review_status": "Pending Review",
            }]})

    analysis = analyze_test_cases([make_case(2, "Create user")])
    result = suggest_missing_scenarios(analysis, WrongScreenProvider())

    assert result.suggestions == ()
    assert result.errors[0].category == "response_validation"
    assert analysis.total_test_cases == 1
    assert analysis.screen_analyses[0].test_cases[0].test_scenario == "Create user"
