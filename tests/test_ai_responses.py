"""Offline schema and source-reference checks for Gemini responses."""

import json

import pytest

from src.qa_analyst.ai.responses import AIResponseError, validate_and_verify_response
from tests.test_analysis_engine import make_case


def payload(reference=None):
    finding = {
        "finding_type": "missing_scenario",
        "explanation": "The set contains no scenario for this observed boundary behavior.",
        "confidence": 0.82,
        "source_references": [reference] if reference else [],
        "screen_name": "Users",
        "module_name": "Admin",
        "suggested_scenario": "Reject a username that exceeds its documented length.",
        "review_status": "Pending Review",
    }
    return json.dumps({"findings": [finding]})


def source_ref(row=2, case_id="TC-2"):
    return {
        "source_filename": "synthetic.xlsx",
        "worksheet_name": "Cases",
        "original_row_number": row,
        "original_test_case_id": case_id,
    }


def test_valid_structured_response_has_authoritative_source_reference():
    result = validate_and_verify_response(payload(source_ref()), [make_case(2, "Create user")])

    assert result.response.findings[0].suggested_scenario.startswith("Reject a username")
    reference = result.references_for(0)[0]
    assert reference.source_filename == "synthetic.xlsx"
    assert reference.worksheet_name == "Cases"
    assert reference.original_row_number == 2
    assert reference.original_test_case_id == "TC-2"
    assert reference.original_scenario == "Create user"


@pytest.mark.parametrize("raw", ["", "not JSON", "{broken", '{"unexpected": true}'])
def test_empty_malformed_and_wrong_envelope_responses_fail_safely(raw):
    with pytest.raises(AIResponseError):
        validate_and_verify_response(raw, [make_case(2, "Create user")])


@pytest.mark.parametrize(
    "reference",
    [source_ref(row=99), source_ref(case_id="WRONG-ID"), {**source_ref(), "unexpected": "field"}],
)
def test_unknown_rows_mismatched_ids_and_extra_reference_fields_are_rejected(reference):
    with pytest.raises(AIResponseError):
        validate_and_verify_response(payload(reference), [make_case(2, "Create user")])


def test_invalid_confidence_and_untrusted_extra_fields_are_rejected():
    data = json.loads(payload())
    data["findings"][0]["confidence"] = 1.2
    with pytest.raises(AIResponseError, match="required schema"):
        validate_and_verify_response(json.dumps(data), [make_case(2, "Create user")])

    data = json.loads(payload())
    data["findings"][0]["generated_steps"] = ["Invented step"]
    with pytest.raises(AIResponseError):
        validate_and_verify_response(json.dumps(data), [make_case(2, "Create user")])


def test_duplicate_case_references_and_empty_reference_lists_are_handled():
    valid = validate_and_verify_response(payload(), [make_case(2, "Create user")])
    assert valid.references_for(0) == ()

    duplicated = payload(source_ref())
    data = json.loads(duplicated)
    data["findings"][0]["source_references"].append(source_ref())
    result = validate_and_verify_response(json.dumps(data), [make_case(2, "Create user")])
    assert len(result.references_for(0)) == 1
