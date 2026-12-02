"""Offline tests for conservative, review-only scenario wording improvements."""

import json

from src.qa_analyst.ai.case_improvement import improve_vague_scenarios
from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.responses import AIReviewStatus
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from tests.test_analysis_engine import make_case


class FakeProvider:
    def __init__(self, *, add_steps=False, fail=False):
        self.prompts = []
        self.add_steps = add_steps
        self.fail = fail

    def generate_structured(self, prompt, response_schema):
        self.prompts.append(prompt)
        if self.fail:
            raise GeminiProviderError(GeminiErrorCategory.QUOTA_EXHAUSTED, "quota exhausted")
        data = json.loads(prompt.split("\n\n", 1)[1])
        reference = data["vague_scenarios"][0]["reference"]
        finding = {
            "finding_type": "scenario_improvement",
            "explanation": "The revised wording is clearer while staying at scenario level.",
            "confidence": 0.7,
            "source_references": [reference],
            "screen_name": data["screen"],
            "module_name": data["module"],
            "improved_scenario": "Verify the supplied functionality using the described valid details.",
            "review_status": "Pending Review",
        }
        if self.add_steps:
            finding["steps"] = ["Invented step"]
        return json.dumps({"findings": [finding]})


def test_only_vague_cases_are_sent_and_original_text_is_preserved():
    cases = [
        make_case(2, "Verify functionality", "Login", "Access"),
        make_case(3, "Valid user logs in successfully", "Login", "Access"),
    ]
    analysis = analyze_test_cases(cases)
    provider = FakeProvider()

    result = improve_vague_scenarios(analysis, provider)

    assert len(provider.prompts) == 1
    prompt_data = json.loads(provider.prompts[0].split("\n\n", 1)[1])
    assert [item["original_scenario"] for item in prompt_data["vague_scenarios"]] == ["Verify functionality"]
    assert len(result.improvements) == 1
    improvement = result.improvements[0]
    assert improvement.original_scenario == "Verify functionality"
    assert improvement.source_reference.original_row_number == 2
    assert improvement.improved_scenario != improvement.original_scenario
    assert improvement.review_status is AIReviewStatus.PENDING_REVIEW
    assert cases[0].test_scenario == "Verify functionality"
    assert result.errors == ()


def test_no_vague_cases_means_no_ai_call():
    provider = FakeProvider()
    result = improve_vague_scenarios(analyze_test_cases([make_case(2, "Valid user logs in successfully")]), provider)
    assert provider.prompts == []
    assert result.improvements == ()


def test_undeclared_steps_are_rejected_and_provider_errors_are_not_fabricated():
    analysis = analyze_test_cases([make_case(2, "Verify functionality")])
    invalid = improve_vague_scenarios(analysis, FakeProvider(add_steps=True))
    assert invalid.improvements == ()
    assert invalid.errors[0].category == "response_validation"

    failed = improve_vague_scenarios(analysis, FakeProvider(fail=True))
    assert failed.improvements == ()
    assert failed.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
