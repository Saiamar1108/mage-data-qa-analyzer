"""Offline coverage-driven missing scenario generation tests."""

import json
from dataclasses import replace

import pytest

from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.analysis.results import CoverageFinding, CoverageStatus
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.generation.scenario_generator import ScenarioGenerationConfig, generate_missing_scenarios
from tests.test_analysis_engine import make_case


class Provider:
    def __init__(self, callback=None, error=None):
        self.prompts = []
        self.callback = callback
        self.error = error

    def generate_structured(self, prompt, response_schema):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        data = json.loads(prompt.split("\n\n", 1)[1])
        ref = data["existing_test_cases"][0]["reference"]
        category = data["candidate_coverage"][0]["category"]
        if self.callback:
            return self.callback(data)
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "The source scenarios identify this screen context.",
            "confidence": 0.8, "source_references": [ref], "screen_name": data["screen"],
            "module_name": data["module"], "suggested_scenario": "Verify boundary value for account name",
            "coverage_category": category, "review_status": "Pending Review",
        }]})


def test_generation_is_category_linked_traceable_and_pending_review():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    before = cases[0]
    analysis = analyze_test_cases(cases)
    provider = Provider()
    result = generate_missing_scenarios(analysis, provider)

    assert result.errors == ()
    assert len(result.suggestions) == 1
    item = result.suggestions[0]
    assert item.suggestion.coverage_category in {
        finding.coverage_category for finding in analysis.coverage_report
        if finding.status in {CoverageStatus.NOT_EVIDENT, CoverageStatus.POSSIBLY_COVERED}
    }
    assert item.suggestion.evidence[0].key == (before.source_filename, before.worksheet_name, before.source_row_number)
    assert item.review.status is ReviewStatus.PENDING_REVIEW
    assert json.loads(provider.prompts[0].split("\n\n", 1)[1])["candidate_coverage"]
    assert cases[0] == before


def test_not_applicable_covered_and_needs_review_categories_are_not_sent():
    cases = [make_case(2, "Create account", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    excluded = CoverageFinding("Account Form", "Accounts", "Search", CoverageStatus.NOT_APPLICABLE, (), "n/a", False)
    analysis = analysis.__class__(**{**analysis.__dict__, "coverage_report": (excluded,)})
    provider = Provider()
    result = generate_missing_scenarios(analysis, provider)
    assert provider.prompts == []
    assert result.suggestions == ()


@pytest.mark.parametrize("category,scenario", [
    ("Positive scenarios", "Check positive account name"),
    ("Negative scenarios", "Check negative account name"),
    ("Boundary conditions", "Check boundary account name"),
    ("Input validation", "Check input validation account name"),
    ("Error handling", "Check error handling account name"),
])
def test_supported_coverage_categories_are_bound_to_the_screen(category, scenario):
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    candidate = CoverageFinding("Account Form", "Accounts", category, CoverageStatus.NOT_EVIDENT, (), "potential only", True)
    analysis = replace(analysis, coverage_report=(candidate,))
    def response(data):
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "Potential coverage proposal.", "confidence": 0.7,
            "source_references": [data["existing_test_cases"][0]["reference"]],
            "screen_name": data["screen"], "module_name": data["module"], "suggested_scenario": scenario,
            "coverage_category": category, "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert len(result.suggestions) == 1
    assert result.suggestions[0].suggestion.coverage_category == category


def test_missing_screen_context_skips_provider_request():
    analysis = analyze_test_cases([make_case(2, "Create account with valid name", None, "Accounts")])
    provider = Provider()
    result = generate_missing_scenarios(analysis, provider)
    assert provider.prompts == []
    assert result.suggestions == ()


def test_configuration_cannot_promote_non_gap_status_to_generation_candidate():
    with pytest.raises(ValueError):
        ScenarioGenerationConfig(eligible_statuses=frozenset({CoverageStatus.COVERED}))


def test_duplicate_source_ids_remain_traceable_by_filename_sheet_and_row():
    first = make_case(2, "Create account with valid name", "Account Form", "Accounts")
    second = make_case(3, "Edit account name", "Account Form", "Accounts")
    first = replace(first, test_case_id="DUP", original_data={**first.original_data, "Test Case ID": "DUP"})
    second = replace(second, test_case_id="DUP", original_data={**second.original_data, "Test Case ID": "DUP"})
    cases = [first, second]
    analysis = analyze_test_cases(cases)
    def response(data):
        evidence = data["existing_test_cases"][1]["reference"]
        category = data["candidate_coverage"][0]["category"]
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "grounded", "confidence": 0.8,
            "source_references": [evidence], "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Check boundary account name", "coverage_category": category,
            "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert len(result.suggestions) == 1
    reference = result.suggestions[0].suggestion.evidence[0]
    assert reference.original_test_case_id == "DUP"
    assert reference.key == (second.source_filename, second.worksheet_name, second.source_row_number)


def test_model_cannot_request_category_outside_candidate_context():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    def response(data):
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "claim", "confidence": 0.8,
            "source_references": [data["existing_test_cases"][0]["reference"]],
            "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Verify unrelated function", "coverage_category": "Unconfigured feature",
            "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert result.suggestions == ()
    assert result.errors[0].category == "response_validation"


def test_feature_specific_unsupported_wording_is_rejected():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    def response(data):
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "unsupported feature", "confidence": 0.8,
            "source_references": [data["existing_test_cases"][0]["reference"]],
            "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Verify email notification is sent", "coverage_category": data["candidate_coverage"][0]["category"],
            "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert result.suggestions == ()
    assert result.errors[0].category == "response_validation"


def test_exact_duplicate_suggestion_is_reported_and_not_returned():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    def response(data):
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "overlap", "confidence": 0.8,
            "source_references": [data["existing_test_cases"][0]["reference"]],
            "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Create account with valid name", "coverage_category": data["candidate_coverage"][0]["category"],
            "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert result.suggestions == ()
    assert len(result.duplicates) == 1
    assert result.duplicates[0].matched_reference.key == (cases[0].source_filename, cases[0].worksheet_name, cases[0].source_row_number)


def test_similar_duplicate_against_existing_case_is_reported():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    def response(data):
        return json.dumps({"findings": [{
            "finding_type": "missing_scenario", "explanation": "overlap", "confidence": 0.8,
            "source_references": [data["existing_test_cases"][0]["reference"]],
            "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Create an account using a valid name", "coverage_category": data["candidate_coverage"][0]["category"],
            "review_status": "Pending Review",
        }]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert result.suggestions == ()
    assert result.duplicates


def test_duplicate_suggestions_in_same_response_are_screened():
    cases = [make_case(2, "Create account with valid name", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    def response(data):
        reference = data["existing_test_cases"][0]["reference"]
        category = data["candidate_coverage"][0]["category"]
        finding = {
            "finding_type": "missing_scenario", "explanation": "potential gap", "confidence": 0.8,
            "source_references": [reference], "screen_name": data["screen"], "module_name": data["module"],
            "suggested_scenario": "Check boundary condition for account name", "coverage_category": category,
            "review_status": "Pending Review",
        }
        return json.dumps({"findings": [finding, finding]})
    result = generate_missing_scenarios(analysis, Provider(callback=response))
    assert len(result.suggestions) == 1
    assert len(result.duplicates) == 1


def test_unexpected_provider_failure_is_sanitized():
    cases = [make_case(2, "Create account", "Account Form", "Accounts")]
    result = generate_missing_scenarios(analyze_test_cases(cases), Provider(error=RuntimeError("private response body")))
    assert result.suggestions == ()
    assert result.errors[0].category == "request_failed"
    assert "private response body" not in result.errors[0].message


def test_malformed_response_and_provider_failure_are_safe():
    cases = [make_case(2, "Create account", "Account Form", "Accounts")]
    analysis = analyze_test_cases(cases)
    bad = Provider(callback=lambda _data: "not json")
    failed = Provider(error=GeminiProviderError(GeminiErrorCategory.QUOTA_EXHAUSTED, "quota exhausted"))
    assert generate_missing_scenarios(analysis, bad).errors[0].category == "response_validation"
    failed_result = generate_missing_scenarios(analysis, failed)
    assert failed_result.suggestions == ()
    assert failed_result.errors[0].category == GeminiErrorCategory.QUOTA_EXHAUSTED.value
