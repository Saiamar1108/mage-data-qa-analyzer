"""Tests for alias detection, ambiguity, and manual column mapping."""

import pytest

from src.qa_analyst.ingestion.column_detector import ColumnMappingError, detect_columns


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (["Test Scenarios", "Screen Name", "Priority"], {"test_scenario": "Test Scenarios", "screen_name": "Screen Name", "priority": "Priority"}),
        ([" test   scenario ", "SCREEN", "Expected-Result"], {"test_scenario": " test   scenario ", "screen_name": "SCREEN", "expected_result": "Expected-Result"}),
        (["Scenario Description", "Module", "Test Steps"], {"test_scenario": "Scenario Description", "module": "Module", "test_steps": "Test Steps"}),
    ],
)
def test_detects_common_header_variations(headers, expected):
    assert detect_columns(headers).mapping == expected


def test_ambiguous_matches_are_suggestions_until_manually_resolved():
    result = detect_columns(["Test Scenario", "Scenario", "Screen"])
    assert "test_scenario" not in result.mapping
    assert result.suggestions["test_scenario"] == ("Test Scenario", "Scenario")

    resolved = detect_columns(
        ["Test Scenario", "Scenario", "Screen"],
        manual_mapping={"test_scenario": "Scenario"},
    )
    assert resolved.mapping["test_scenario"] == "Scenario"
    assert "test_scenario" not in resolved.suggestions


def test_manual_mapping_rejects_unknown_fields_and_columns():
    with pytest.raises(ColumnMappingError, match="Unknown canonical"):
        detect_columns(["Description"], {"unknown": "Description"})
    with pytest.raises(ColumnMappingError, match="does not exist"):
        detect_columns(["Description"], {"test_scenario": "Missing"})
