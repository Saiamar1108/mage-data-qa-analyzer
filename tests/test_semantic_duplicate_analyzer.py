"""Offline tests for AI semantic duplicate review."""

import json

from src.qa_analyst.ai.semantic_duplicate_analyzer import analyze_semantic_duplicates
from src.qa_analyst.ai.responses import AIReviewStatus
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from tests.test_analysis_engine import make_case


class FakeProvider:
    def __init__(self, *, wrong_screen=False):
        self.prompts = []
        self.wrong_screen = wrong_screen

    def generate_structured(self, prompt, response_schema):
        self.prompts.append(prompt)
        payload = json.loads(prompt.split("\n\n", 1)[1])
        scenarios = payload["scenarios"]
        refs = [item["reference"] for item in scenarios[:2]]
        if self.wrong_screen:
            refs = [{**refs[0], "original_row_number": 999}, refs[1]]
        return json.dumps({"findings": [{
            "finding_type": "semantic_duplicate",
            "explanation": "Both scenarios describe creating the same resource with equivalent valid input.",
            "confidence": 0.91,
            "source_references": refs,
            "screen_name": payload["screen"],
            "module_name": payload["module"],
            "review_status": "Pending Review",
        }]})


def test_semantic_pairs_are_screen_scoped_traceable_and_review_only():
    cases = [
        make_case(2, "Create an account with accepted details", "Accounts", "Admin"),
        make_case(3, "Register a new account using valid information", "Accounts", "Admin"),
        make_case(4, "Create an account", "Accounts Archive", "Admin"),
    ]
    analysis = analyze_test_cases(cases)
    provider = FakeProvider()

    result = analyze_semantic_duplicates(analysis, provider)

    assert len(provider.prompts) == 1
    assert len(result.suggestions) == 1
    finding = result.suggestions[0]
    assert finding.first_reference.original_row_number == 2
    assert finding.second_reference.original_row_number == 3
    assert finding.first_reference.worksheet_name == "Cases"
    assert finding.explanation and finding.confidence == 0.91
    assert finding.review_status is AIReviewStatus.PENDING_REVIEW
    assert result.errors == ()


def test_fabricated_cross_screen_reference_is_rejected():
    analysis = analyze_test_cases([
        make_case(2, "Scenario A", "Accounts", "Admin"),
        make_case(3, "Scenario B", "Accounts", "Admin"),
    ])

    result = analyze_semantic_duplicates(analysis, FakeProvider(wrong_screen=True))

    assert result.suggestions == ()
    assert result.errors[0].category == "response_validation"


def test_large_screen_is_bounded_without_pairwise_api_expansion():
    cases = [make_case(row, f"Scenario {row}", "Accounts", "Admin") for row in range(2, 8)]
    analysis = analyze_test_cases(cases)
    provider = FakeProvider()

    result = analyze_semantic_duplicates(analysis, provider, maximum_cases_per_screen=5)

    assert provider.prompts == []
    assert result.suggestions == ()
    assert result.errors[0].category == "screen_limit"


def test_single_case_screens_do_not_call_provider():
    analysis = analyze_test_cases([make_case(2, "Scenario", "Accounts", "Admin")])
    provider = FakeProvider()

    result = analyze_semantic_duplicates(analysis, provider)

    assert provider.prompts == []
    assert result.suggestions == ()
    assert result.errors == ()
