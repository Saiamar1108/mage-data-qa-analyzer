"""Offline tests for source-preserving Phase 5.2 improvement suggestions."""

from dataclasses import FrozenInstanceError
from copy import deepcopy
import json

import pytest

from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.generation.improvement_engine import improve_incomplete_cases
from src.qa_analyst.generation.standardizer import standardize_test_case
from src.qa_analyst.models.improvement import (
    ImprovementItem,
    ImprovementReview,
    ImprovementReviewStatus,
    ProviderState,
)
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus


def make_case(row: int, scenario: str | None = None, *, case_id: str | None = "TC-1", screen: str = "Profile", data=None):
    original_data = data if data is not None else {
        "Test Case ID": case_id,
        "Module": "Accounts",
        "Screen Name": screen,
        "Test Scenario": scenario,
        "Preconditions": "Account exists",
        "Test Steps": "Open profile",
        "Expected Result": "Profile is shown",
        "Priority": "High",
    }
    return ImportedTestCase(
        test_case_id=case_id,
        test_scenario=_source_value(original_data, "Test Scenario", scenario),
        screen_name=_source_value(original_data, "Screen Name", screen),
        module=_source_value(original_data, "Module", "Accounts"),
        priority=_source_value(original_data, "Priority", "High"),
        test_steps=_source_value(original_data, "Test Steps", "Open profile"),
        expected_result=_source_value(original_data, "Expected Result", "Profile is shown"),
        source_filename="cases.xlsx",
        worksheet_name="Legacy",
        source_row_number=row,
        validation_status=ValidationStatus.NEEDS_REVIEW,
        validation_issues=(),
        original_data=original_data,
    )


def _source_value(data, key, fallback):
    value = data.get(key, fallback)
    return value if value is None or str(value).strip() else None


class ScreenProvider:
    model = "offline-test-model"

    def __init__(self, *, fail_screen=None, unsupported_screen=None, invalid_screen=None):
        self.calls = []
        self.fail_screen = fail_screen
        self.unsupported_screen = unsupported_screen
        self.invalid_screen = invalid_screen

    def generate_structured(self, prompt, response_schema):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        self.calls.append(payload["screen"])
        if payload["screen"] == self.fail_screen:
            raise RuntimeError("sanitized test provider failure")
        reference = payload["vague_scenarios"][0]["reference"]
        suggested = "Verify this carefully" if payload["screen"] == self.unsupported_screen else "Verify this"
        finding = {
            "finding_type": "scenario_improvement",
            "explanation": "The admin must have permission to complete this workflow.",
            "confidence": 0.8,
            "source_references": [reference],
            "screen_name": payload["screen"],
            "module_name": payload["module"],
            "improved_scenario": suggested,
            "review_status": "Pending Review",
        }
        if payload["screen"] == self.invalid_screen:
            finding["steps"] = ["fabricated step"]
        return json.dumps({"findings": [finding]})


def test_missing_fields_and_preconditions_create_clarifications_without_filling_content():
    case = make_case(2, None, case_id=None, data={
        "Test Case ID": "",
        "Module": "",
        "Screen Name": "Profile",
        "Test Scenario": "",
        "Preconditions": "",
        "Test Steps": "",
        "Expected Result": "",
        "Priority": "High",
    })
    original_snapshot = deepcopy(case.original_data)
    analysis = analyze_test_cases([case])

    result = improve_incomplete_cases([case], analysis)
    by_field = {item.suggestion.field_name: item.suggestion for item in result.suggestions}

    assert {"test_case_id", "module", "title", "preconditions", "test_steps", "expected_result"} <= set(by_field)
    assert all(suggestion.suggested_value is None for suggestion in by_field.values())
    assert all(item.review.status is ImprovementReviewStatus.PENDING_REVIEW for item in result.suggestions)
    assert by_field["preconditions"].explanation
    assert result.provider_state is ProviderState.NOT_CONFIGURED
    assert case.original_data == original_snapshot
    assert case.test_scenario is None


def test_absent_optional_preconditions_column_is_not_called_missing():
    case = make_case(3, "View profile", data={"Test Scenario": "View profile", "Screen Name": "Profile"})
    result = improve_incomplete_cases([case], analyze_test_cases([case]))
    assert all(item.suggestion.field_name != "preconditions" for item in result.suggestions)


def test_ambiguous_standardized_fields_create_clarification_recommendation():
    case = make_case(4, "View profile", data={
        "Test Scenario": "View profile",
        "Screen Name": "Profile",
        "Preconditions": "Account exists",
        "Precondition": "User is active",
    })
    standardized = standardize_test_case(case)
    result = improve_incomplete_cases([case], analyze_test_cases([case]), standardized_cases=[standardized])
    suggestions = [item.suggestion for item in result.suggestions]

    assert any(s.field_name == "preconditions" and s.suggested_value is None for s in suggestions)
    assert any("Multiple source columns" in s.explanation for s in suggestions)


def test_duplicate_ids_remain_distinct_by_source_row():
    one = make_case(10, None, case_id="DUP")
    two = make_case(11, None, case_id="DUP", screen="Settings")
    # Both rows have missing scenarios; ID is deliberately identical.
    one.original_data["Test Scenario"] = ""
    two.original_data["Test Scenario"] = ""
    result = improve_incomplete_cases([one, two], analyze_test_cases([one, two]))
    refs = [item.suggestion.source_reference for item in result.suggestions if item.suggestion.field_name == "title"]

    assert [reference.original_row_number for reference in refs] == [10, 11]
    assert [reference.original_test_case_id for reference in refs] == ["DUP", "DUP"]


def test_suggestion_content_is_immutable_and_review_state_is_separate():
    case = make_case(12, None)
    item = improve_incomplete_cases([case], analyze_test_cases([case])).suggestions[0]
    with pytest.raises(FrozenInstanceError):
        item.suggestion.explanation = "changed"  # type: ignore[misc]

    approved_item = ImprovementItem(
        item.suggestion,
        ImprovementReview(item.suggestion.suggestion_id, ImprovementReviewStatus.APPROVED),
    )
    assert approved_item.suggestion is item.suggestion
    assert approved_item.review.status is ImprovementReviewStatus.APPROVED
    assert item.review.status is ImprovementReviewStatus.PENDING_REVIEW


def test_phase4_vague_rewriter_is_reused_and_supported_proposal_is_pending():
    case = make_case(20, "Verify this.")
    provider = ScreenProvider()
    result = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=provider, external_processing_approved=True
    )

    assert provider.calls == ["Profile"]
    wording = [item for item in result.suggestions if item.suggestion.suggested_value]
    assert len(wording) == 1
    assert wording[0].suggestion.suggested_value == "Verify this"
    assert wording[0].suggestion.evidence == ("Verify this.",)
    assert "admin" not in wording[0].suggestion.explanation
    assert wording[0].review.status is ImprovementReviewStatus.PENDING_REVIEW
    assert result.provider_state is ProviderState.SUCCEEDED


def test_unsupported_ai_additions_are_rejected_and_provider_state_is_failed():
    case = make_case(21, "Verify this.")
    result = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=ScreenProvider(unsupported_screen="Profile"),
        external_processing_approved=True,
    )

    assert not [item for item in result.suggestions if item.suggestion.suggested_value]
    assert result.provider_state is ProviderState.FAILED
    assert result.provider_outcomes[0].source_reference.original_row_number == 21

    negated = make_case(23, "Do not verify this.")
    removal = improve_incomplete_cases(
        [negated], analyze_test_cases([negated]), provider=ScreenProvider(), external_processing_approved=True
    )
    assert not [item for item in removal.suggestions if item.suggestion.suggested_value]
    assert removal.provider_state is ProviderState.FAILED


def test_invalid_structured_response_fails_without_losing_deterministic_suggestions():
    case = make_case(22, "Verify this.", data={
        "Test Case ID": "TC-1", "Module": "Accounts", "Screen Name": "Profile",
        "Test Scenario": "Verify this.", "Preconditions": "", "Test Steps": "Open profile",
        "Expected Result": "Profile is shown", "Priority": "High",
    })
    result = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=ScreenProvider(invalid_screen="Profile"),
        external_processing_approved=True,
    )

    assert any(item.suggestion.field_name == "preconditions" for item in result.suggestions)
    assert not any(item.suggestion.suggested_value for item in result.suggestions)
    assert result.provider_state is ProviderState.FAILED
    assert result.provider_outcomes


def test_one_screen_failure_does_not_discard_other_screen_suggestions():
    bad = make_case(30, "Verify this.", screen="Bad screen")
    good = make_case(31, "Verify this.", screen="Good screen")
    provider = ScreenProvider(fail_screen="Bad screen")
    result = improve_incomplete_cases(
        [bad, good], analyze_test_cases([bad, good]), provider=provider, external_processing_approved=True
    )

    wording = [item.suggestion for item in result.suggestions if item.suggestion.suggested_value]
    assert [suggestion.source_reference.original_row_number for suggestion in wording] == [31]
    assert result.provider_state is ProviderState.SUCCEEDED
    assert len(result.provider_outcomes) == 1
    assert result.provider_outcomes[0].state is ProviderState.FAILED


def test_provider_states_distinguish_not_configured_and_success_without_suggestions():
    case = make_case(40, "A clear scenario checks profile display")
    analysis = analyze_test_cases([case])
    offline = improve_incomplete_cases([case], analysis)
    online = improve_incomplete_cases(
        [case], analysis, provider=ScreenProvider(), external_processing_approved=True
    )

    class EmptyResponseProvider(ScreenProvider):
        def generate_structured(self, prompt, response_schema):
            self.calls.append(json.loads(prompt.split("\n\n", 1)[1])["screen"])
            return '{"findings": []}'

    vague = make_case(42, "Verify this.")
    completed_empty_request = improve_incomplete_cases(
        [vague], analyze_test_cases([vague]), provider=EmptyResponseProvider(), external_processing_approved=True
    )

    assert offline.provider_state is ProviderState.NOT_CONFIGURED
    assert online.provider_state is ProviderState.NOT_REQUESTED
    assert completed_empty_request.provider_state is ProviderState.SUCCEEDED_NO_SUGGESTIONS


def test_gemini_unavailable_state_preserves_local_suggestions():
    case = make_case(41, "Verify this.", data={
        "Test Case ID": "TC-1", "Module": "Accounts", "Screen Name": "Profile",
        "Test Scenario": "Verify this.", "Preconditions": "", "Test Steps": "Open profile",
        "Expected Result": "Profile is shown", "Priority": "High",
    })

    class UnconfiguredProvider(ScreenProvider):
        def generate_structured(self, prompt, response_schema):
            from src.qa_analyst.ai.gemini_provider import GeminiErrorCategory, GeminiProviderError
            raise GeminiProviderError(GeminiErrorCategory.CONFIGURATION, "AI unavailable")

    result = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=UnconfiguredProvider(), external_processing_approved=True
    )
    assert any(item.suggestion.field_name == "preconditions" for item in result.suggestions)
    assert result.provider_state is ProviderState.UNAVAILABLE


def test_invalid_source_reference_and_malformed_json_are_rejected_without_dropping_local_results():
    case = make_case(50, "Verify this.", data={
        "Test Case ID": "TC-1", "Module": "Accounts", "Screen Name": "Profile",
        "Test Scenario": "Verify this.", "Preconditions": "", "Test Steps": "Open profile",
        "Expected Result": "Profile is shown", "Priority": "High",
    })

    class BadReferenceProvider(ScreenProvider):
        def generate_structured(self, prompt, response_schema):
            payload = json.loads(prompt.split("\n\n", 1)[1])
            reference = dict(payload["vague_scenarios"][0]["reference"])
            reference["original_row_number"] += 1000
            return json.dumps({"findings": [{
                "finding_type": "scenario_improvement", "explanation": "Rewrite", "confidence": 0.5,
                "source_references": [reference], "screen_name": payload["screen"],
                "module_name": payload["module"], "improved_scenario": "Verify this",
                "review_status": "Pending Review",
            }]})

    invalid_reference = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=BadReferenceProvider(), external_processing_approved=True
    )
    assert any(item.suggestion.field_name == "preconditions" for item in invalid_reference.suggestions)
    assert not any(item.suggestion.suggested_value for item in invalid_reference.suggestions)
    assert invalid_reference.provider_state is ProviderState.FAILED

    class MalformedProvider(ScreenProvider):
        def generate_structured(self, prompt, response_schema):
            return "{bad json"

    malformed = improve_incomplete_cases(
        [case], analyze_test_cases([case]), provider=MalformedProvider(), external_processing_approved=True
    )
    assert any(item.suggestion.field_name == "preconditions" for item in malformed.suggestions)
    assert malformed.provider_state is ProviderState.FAILED
