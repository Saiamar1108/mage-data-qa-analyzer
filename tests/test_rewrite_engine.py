"""Offline tests for structured, grounded test-case rewrite proposals."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import json

import pytest

from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
from src.qa_analyst.ai.review_store import ReviewStatus
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.generation.rewrite_engine import RewriteRules, rewrite_test_cases
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.improvement import ProviderState
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus
from src.qa_analyst.models.rewrite import RewriteField, RewriteItem, RewriteReview


def make_case(
    row: int,
    *,
    scenario="User logs into profile successfully",
    case_id="TC-1",
    screen="Profile",
    preconditions="User exists",
    steps="1. login user\n2. click profile",
    expected="Profile displayed",
    extra=None,
):
    data = {
        "Test Case ID": case_id,
        "Module": "Accounts",
        "Screen Name": screen,
        "Test Scenario": scenario,
        "Preconditions": preconditions,
        "Test Steps": steps,
        "Expected Result": expected,
        "Priority": "High",
    }
    if extra:
        data.update(extra)
    return ImportedTestCase(
        test_case_id=case_id,
        test_scenario=scenario,
        screen_name=screen,
        module="Accounts",
        priority="High",
        test_steps=steps,
        expected_result=expected,
        source_filename="rewrite_cases.xlsx",
        worksheet_name="Legacy",
        source_row_number=row,
        validation_status=ValidationStatus.NEEDS_REVIEW,
        validation_issues=(),
        original_data=data,
    )


def reference_for(item):
    return {
        "source_filename": item["source_reference"]["source_filename"],
        "worksheet_name": item["source_reference"]["worksheet_name"],
        "original_row_number": item["source_reference"]["original_row_number"],
        "original_test_case_id": item["source_reference"]["original_test_case_id"],
    }


class RewriteProvider:
    model = "mocked-model"

    def __init__(self, *, fail_screen=None, response_factory=None):
        self.calls = []
        self.fail_screen = fail_screen
        self.response_factory = response_factory

    def generate_structured(self, prompt, response_schema):
        self.calls.append((prompt, response_schema))
        if response_schema.__name__ == "AIAnalysisResponse":
            payload = json.loads(prompt.split("\n\n", 1)[1])
            if payload["screen"] == self.fail_screen:
                raise RuntimeError("mock failure")
            ref = payload["vague_scenarios"][0]["reference"]
            return json.dumps({"findings": [{
                "finding_type": "scenario_improvement",
                "explanation": "Title punctuation is clearer.",
                "confidence": 0.9,
                "source_references": [ref],
                "module_name": payload["module"],
                "screen_name": payload["screen"],
                "improved_scenario": "Verify functionality.",
                "review_status": "Pending Review",
            }]})
        payload = json.loads(prompt.split("\n\n", 1)[1])
        if payload["screen"] == self.fail_screen:
            raise RuntimeError("mock failure")
        if self.response_factory:
            return self.response_factory(payload)
        rewrites = []
        for request in payload["requests"]:
            field = request["field"]
            rewrite_by_field = {
                "preconditions": "The user exists",
                "test_steps": "1. log in user\n2. click profile",
                "expected_result": "Profile is displayed",
            }
            rewrites.append({
                "source_reference": request["source_reference"],
                "field": field,
                "rewritten_value": rewrite_by_field[field],
                "evidence_quotes": [request["raw_source_text"]],
                "confidence": 0.85,
            })
        return json.dumps({"rewrites": rewrites})


def run(cases, provider, *, rules=None, approved=True, standardized=None):
    analysis = analyze_test_cases(cases)
    return rewrite_test_cases(
        cases,
        analysis,
        standardized_cases=standardized,
        provider=provider,
        external_processing_approved=approved,
        rules=rules,
    )


def test_existing_fields_are_rewritten_separately_with_traceability_and_pending_review():
    case = make_case(5, preconditions="  User   exists ", steps="1.   login user \r\n2. click profile")
    source_before = deepcopy(case.original_data)
    provider = RewriteProvider()
    result = run(case_list := [case], provider, rules=RewriteRules(terminology_map=(("login", "log in"),)))

    fields = {item.suggestion.field: item for item in result.suggestions}
    assert set(fields) == {RewriteField.PRECONDITIONS, RewriteField.TEST_STEPS, RewriteField.EXPECTED_RESULT}
    assert fields[RewriteField.PRECONDITIONS].suggestion.rewritten_value == "The user exists"
    assert fields[RewriteField.TEST_STEPS].suggestion.rewritten_value == "1. log in user\n2. click profile"
    assert fields[RewriteField.TEST_STEPS].suggestion.evidence == ("1.   login user \r\n2. click profile",)
    assert fields[RewriteField.EXPECTED_RESULT].suggestion.rewritten_value == "Profile is displayed"
    assert all(item.review.status is ReviewStatus.PENDING_REVIEW for item in result.suggestions)
    assert all(item.suggestion.source_reference.original_row_number == 5 for item in result.suggestions)
    assert all(item.suggestion.evidence for item in result.suggestions)
    assert case_list[0].original_data == source_before
    assert case_list[0].test_steps == "1.   login user \r\n2. click profile"
    assert result.provider_state is ProviderState.SUCCEEDED


def test_vague_title_rewrite_delegates_to_existing_phase5_2_phase4_flow():
    case = make_case(6, scenario="Verify functionality")
    provider = RewriteProvider()
    result = run([case], provider)

    titles = [item for item in result.suggestions if item.suggestion.field is RewriteField.SCENARIO_TITLE]
    assert len(titles) == 1
    assert titles[0].suggestion.original_value == "Verify functionality"
    assert titles[0].suggestion.rewritten_value == "Verify functionality."
    assert titles[0].review.status is ReviewStatus.PENDING_REVIEW
    assert any(schema.__name__ == "AIAnalysisResponse" for _, schema in provider.calls)


def test_missing_ambiguous_and_not_applicable_fields_are_not_rewritten():
    case = make_case(7, preconditions="", expected="N/A", extra={"Test Steps": "", "Steps": "Open profile"})
    provider = RewriteProvider()
    result = run([case], provider)

    assert all(item.suggestion.field is not RewriteField.PRECONDITIONS for item in result.suggestions)
    assert all(item.suggestion.field is not RewriteField.TEST_STEPS for item in result.suggestions)
    assert all(item.suggestion.field is not RewriteField.EXPECTED_RESULT for item in result.suggestions)
    assert provider.calls == []
    assert result.provider_state is ProviderState.NOT_REQUESTED


def test_terminology_requires_explicit_mapping():
    case = make_case(8, preconditions="Account login enabled", steps="login user", expected="Login succeeds")

    class TermProvider(RewriteProvider):
        def generate_structured(self, prompt, response_schema):
            if response_schema.__name__ == "AIAnalysisResponse":
                raise AssertionError("clear title must not invoke the title path")
            payload = json.loads(prompt.split("\n\n", 1)[1])
            return json.dumps({"rewrites": [{
                "source_reference": request["source_reference"],
                "field": request["field"],
                "rewritten_value": request["standardized_text"].replace("login", "log in"),
                "evidence_quotes": [request["raw_source_text"]],
                "confidence": 0.8,
            } for request in payload["requests"]]})

    unconfigured = run([case], TermProvider())
    configured = run([case], TermProvider(), rules=RewriteRules(terminology_map=(("login", "log in"),)))
    assert unconfigured.provider_state is ProviderState.FAILED
    assert configured.provider_state is ProviderState.SUCCEEDED


def test_unsupported_evidence_or_unrequested_response_fields_are_rejected_individually():
    case = make_case(9)

    def response(payload):
        requests = payload["requests"]
        first, second = requests[:2]
        return json.dumps({"rewrites": [
            {
                "source_reference": first["source_reference"],
                "field": first["field"],
                "rewritten_value": "The user has an administrator account",
                "evidence_quotes": ["User"],
                "confidence": 0.9,
            },
            {
                "source_reference": second["source_reference"],
                "field": second["field"],
                "rewritten_value": "1. log in user\n2. click profile",
                "evidence_quotes": [second["raw_source_text"]],
                "confidence": 0.8,
            },
        ]})

    result = run([case], RewriteProvider(response_factory=response), rules=RewriteRules(terminology_map=(("login", "log in"),)))
    assert [item.suggestion.field for item in result.suggestions] == [RewriteField.TEST_STEPS]
    assert result.provider_state is ProviderState.SUCCEEDED
    assert result.provider_outcomes[0].state is ProviderState.FAILED


def test_negation_numbers_step_count_and_step_order_are_preserved():
    case = make_case(10, steps="1. Do not delete 5 records\n2. Confirm profile")

    def response(payload):
        request = next(item for item in payload["requests"] if item["field"] == "test_steps")
        return json.dumps({"rewrites": [{
            "source_reference": request["source_reference"],
            "field": request["field"],
            "rewritten_value": "1. Delete 5 records\n2. Confirm profile",
            "evidence_quotes": [request["raw_source_text"]],
            "confidence": 0.9,
        }]})

    result = run([case], RewriteProvider(response_factory=response))
    assert not result.suggestions
    assert result.provider_state is ProviderState.FAILED


def test_malformed_empty_and_invalid_json_responses_are_reported():
    case = make_case(11)

    class MalformedProvider(RewriteProvider):
        def generate_structured(self, prompt, response_schema):
            if response_schema.__name__ == "AIAnalysisResponse":
                raise AssertionError("clear title must not invoke title rewrite")
            return "{bad json"

    result = run([case], MalformedProvider())
    assert not result.suggestions
    assert result.provider_state is ProviderState.FAILED
    assert result.provider_outcomes

    class EmptyProvider(RewriteProvider):
        def generate_structured(self, prompt, response_schema):
            if response_schema.__name__ == "AIAnalysisResponse":
                raise AssertionError("clear title must not invoke title rewrite")
            return '{"rewrites": []}'

    empty = run([case], EmptyProvider())
    assert empty.provider_state is ProviderState.SUCCEEDED_NO_SUGGESTIONS

    class BlankProvider(RewriteProvider):
        def generate_structured(self, prompt, response_schema):
            if response_schema.__name__ == "AIAnalysisResponse":
                raise AssertionError("clear title must not invoke title rewrite")
            return ""

    blank = run([case], BlankProvider())
    assert blank.provider_state is ProviderState.FAILED
    assert blank.provider_outcomes

    class UnrequestedFieldProvider(RewriteProvider):
        def generate_structured(self, prompt, response_schema):
            if response_schema.__name__ == "AIAnalysisResponse":
                raise AssertionError("clear title must not invoke title rewrite")
            payload = json.loads(prompt.split("\n\n", 1)[1])
            request = payload["requests"][0]
            return json.dumps({"rewrites": [{
                "source_reference": request["source_reference"],
                "field": "url",
                "rewritten_value": "https://example.invalid",
                "evidence_quotes": [request["raw_source_text"]],
                "confidence": 0.9,
            }]})

    unrequested = run([case], UnrequestedFieldProvider())
    assert unrequested.provider_state is ProviderState.FAILED
    assert not unrequested.suggestions


def test_one_screen_provider_failure_does_not_discard_other_screen_rewrites():
    failed = make_case(12, screen="Bad screen")
    succeeded = make_case(13, screen="Good screen")
    result = run([failed, succeeded], RewriteProvider(fail_screen="Bad screen"))

    assert {item.suggestion.source_reference.original_row_number for item in result.suggestions} == {13}
    assert result.provider_state is ProviderState.SUCCEEDED
    assert any(item.state is ProviderState.FAILED for item in result.provider_outcomes)


def test_duplicate_test_case_ids_trace_to_distinct_source_rows():
    first = make_case(20, case_id="DUP")
    second = make_case(21, case_id="DUP")
    result = run([first, second], RewriteProvider())

    assert {item.suggestion.source_reference.original_row_number for item in result.suggestions} == {20, 21}
    assert {item.suggestion.source_reference.original_test_case_id for item in result.suggestions} == {"DUP"}


def test_review_state_is_separate_and_rewrite_content_is_frozen():
    case = make_case(30)
    item = run([case], RewriteProvider()).suggestions[0]
    with pytest.raises(FrozenInstanceError):
        item.suggestion.rewritten_value = "changed"  # type: ignore[misc]
    approved = RewriteItem(item.suggestion, RewriteReview(item.suggestion.suggestion_id, ReviewStatus.APPROVED))
    assert approved.suggestion is item.suggestion
    assert item.review.status is ReviewStatus.PENDING_REVIEW
    assert approved.review.status is ReviewStatus.APPROVED


def test_unapproved_or_unconfigured_provider_does_not_make_calls():
    case = make_case(31)
    provider = RewriteProvider()
    result = run([case], provider, approved=False)
    assert provider.calls == []
    assert result.provider_state is ProviderState.UNAVAILABLE
    unconfigured = rewrite_test_cases([case], analyze_test_cases([case]))
    assert unconfigured.provider_state is ProviderState.NOT_CONFIGURED


def test_standardized_source_identity_must_match_imported_record():
    case = make_case(32)
    standardized = standardize_test_case(case)
    altered = standardize_test_case(make_case(99))
    with pytest.raises(ValueError, match="matching source identity"):
        rewrite_test_cases([case], analyze_test_cases([case]), standardized_cases=[altered], provider=RewriteProvider(), external_processing_approved=True)
