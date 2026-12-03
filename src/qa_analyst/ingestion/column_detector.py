"""Detect canonical test case fields from inconsistent source headers."""

from dataclasses import dataclass, field
import re
from typing import Mapping, Sequence


ALIASES: dict[str, tuple[str, ...]] = {
    "test_case_id": (
        "test case id", "test case number", "test case no", "test id", "case id", "scenario id", "id",
        "tc id", "tc no", "tc number",
    ),
    "test_scenario": (
        "test scenarios", "test scenario", "test scenario(s)", "scenario", "test case", "test case name",
        "scenario name", "scenario description", "test description", "test case description",
    ),
    "screen_name": ("screen name", "screen", "page name", "page", "screen/module", "screen module"),
    "module": ("module", "feature", "functional area"),
    "priority": ("priority", "test priority", "severity", "priority level"),
    "expected_result": ("expected result", "expected results", "expected outcome", "result"),
    "test_steps": ("test steps", "steps", "test procedure", "procedure", "execution steps"),
}

CANONICAL_LABELS: dict[str, str] = {
    "test_case_id": "Test Case ID",
    "test_scenario": "Test Scenario",
    "screen_name": "Screen Name",
    "module": "Module",
    "priority": "Priority",
    "expected_result": "Expected Result",
    "test_steps": "Test Steps",
}


def normalize_header(value: str) -> str:
    """Normalize case, whitespace, punctuation, and duplicate-name suffixes."""
    label = re.sub(r"__\d+$", "", str(value)).strip().casefold()
    return re.sub(r"[^a-z0-9]+", "", label)


_ALIAS_LOOKUP = {
    normalize_header(alias): canonical
    for canonical, aliases in ALIASES.items()
    for alias in aliases
}


def canonical_header_matches(value: str) -> tuple[str, ...]:
    """Return canonical fields matched by a header string."""
    canonical = _ALIAS_LOOKUP.get(normalize_header(value))
    return (canonical,) if canonical else ()


@dataclass(frozen=True)
class ColumnDetection:
    """Unambiguous mapping plus candidate lists for ambiguous fields."""

    mapping: dict[str, str] = field(default_factory=dict)
    suggestions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unmapped_columns: tuple[str, ...] = ()


class ColumnMappingError(ValueError):
    """Raised when a manual mapping references an unknown field or column."""


def detect_columns(
    columns: Sequence[str], manual_mapping: Mapping[str, str] | None = None
) -> ColumnDetection:
    """Map known source headers and report ambiguity instead of guessing.

    Manual mappings use canonical field names as keys and exact displayed source
    column labels as values. They override automatic matches for those fields.
    """
    available = tuple(str(column) for column in columns)
    candidates: dict[str, list[str]] = {field_name: [] for field_name in ALIASES}
    matched_columns: set[str] = set()
    for column in available:
        matches = canonical_header_matches(column)
        if matches:
            candidates[matches[0]].append(column)
            matched_columns.add(column)

    mapping = {key: values[0] for key, values in candidates.items() if len(values) == 1}
    suggestions = {key: tuple(values) for key, values in candidates.items() if len(values) > 1}

    if manual_mapping:
        for canonical, source_column in manual_mapping.items():
            if canonical not in ALIASES:
                raise ColumnMappingError(f"Unknown canonical field '{canonical}'.")
            if source_column not in available:
                raise ColumnMappingError(f"Source column '{source_column}' does not exist.")
            mapping[canonical] = source_column
            suggestions.pop(canonical, None)
            matched_columns.add(source_column)

    unmapped = tuple(column for column in available if column not in matched_columns)
    return ColumnDetection(mapping=mapping, suggestions=suggestions, unmapped_columns=unmapped)
