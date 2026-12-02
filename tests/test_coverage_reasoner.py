"""Offline tests for AI explanations layered on rule-based coverage."""

import json

from src.qa_analyst.ai.coverage_reasoner import reason_about_coverage
from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.analysis.results import CoverageStatus
from src.qa_analyst.analysis.rules import AnalysisConfig, CoverageCategoryRule, CoverageRules
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from tests.test_analysis_engine import make_case


class FakeProvider:
    def __init__(self, *, wrong_category=False, fail=False):
        self.prompts = []
        self.wrong_category = wrong_category
        self.fail = fail

    def generate_structured(self, prompt, response_schema):
        self.prompts.append(prompt)
        if self.fail:
            raise GeminiProviderError(GeminiErrorCategory.QUOTA_EXHAUSTED, "quota exhausted")
        data = json.loads(prompt.split("\n\n", 1)[1])
        reference = data["scenarios"][0]["reference"]
        findings = []
        for category in data["rule_based_coverage"]:
            findings.append({
                "finding_type": "coverage_reasoning",
                "explanation": "The supplied scenario shows a basic positive path; boundary behavior remains unproven.",
                "confidence": 0.65,
                "source_references": [reference],
                "screen_name": data["screen"],
                "module_name": data["module"],
                "coverage_category": "Invented category" if self.wrong_category else category["category"],
                "review_status": "Pending Review",
            })
        return json.dumps({"findings": findings})


def make_analysis():
    config = AnalysisConfig(coverage=CoverageRules(categories=(
        CoverageCategoryRule("Boundary conditions", ("boundary",), ("input",)),
        CoverageCategoryRule("Positive scenarios", ("valid", "success"), ("input",)),
        CoverageCategoryRule("Authentication", ("login",), ("login",)),
    )))
    return analyze_test_cases([make_case(2, "Create valid user", "User Input", "Admin")], config)


def test_reasoning_keeps_rule_status_and_source_references():
    analysis = make_analysis()
    baseline_status = {item.coverage_category: item.status for item in analysis.coverage_report}
    provider = FakeProvider()

    result = reason_about_coverage(analysis, provider)

    assert len(result.reasoning) == 2
    assert result.errors == ()
    assert all(item.manual_review_required for item in result.reasoning)
    assert {item.coverage_category: item.rule_based_status for item in result.reasoning} == {
        item.coverage_category: baseline_status[item.coverage_category] for item in result.reasoning
    }
    assert all(item.evidence[0].original_row_number == 2 for item in result.reasoning)
    assert all(
        all(item["status"] != "Not Applicable" for item in json.loads(prompt.split("\n\n", 1)[1])["rule_based_coverage"])
        for prompt in provider.prompts
    )
    assert {item.status for item in analysis.coverage_report} >= {CoverageStatus.COVERED, CoverageStatus.NOT_EVIDENT, CoverageStatus.NOT_APPLICABLE}


def test_unconfigured_coverage_category_is_rejected():
    result = reason_about_coverage(make_analysis(), FakeProvider(wrong_category=True))
    assert result.reasoning == ()
    assert result.errors[0].category == "response_validation"


def test_provider_failure_preserves_phase3_analysis():
    analysis = make_analysis()
    initial_coverage_count = len(analysis.coverage_report)
    result = reason_about_coverage(analysis, FakeProvider(fail=True))

    assert result.reasoning == ()
    assert result.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
    assert len(analysis.coverage_report) == initial_coverage_count
