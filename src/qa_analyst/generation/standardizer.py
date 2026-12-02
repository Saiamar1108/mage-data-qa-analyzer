"""Deterministic, source-preserving test case standardization."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable

import pandas as pd

from src.qa_analyst.analysis.text_utils import source_columns
from src.qa_analyst.ingestion.column_detector import normalize_header
from src.qa_analyst.models.imported_case import ImportedTestCase
from src.qa_analyst.models.standardized_case import (
    StandardizationChange,
    StandardizedFieldStatus,
    StandardizedTestCase,
)


_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "test_case_id": ("test case id", "test case number", "test id", "case id", "scenario id", "id"),
    "module": ("module", "feature", "functional area"),
    "screen_name": ("screen name", "screen", "page name", "page", "screen module"),
    "test_scenario": (
        "test scenario", "test scenarios", "test scenario title", "test scenario / title", "scenario", "title", "test case",
        "test case name", "scenario name", "scenario description", "test description",
    ),
    "preconditions": ("preconditions", "precondition", "pre conditions", "pre condition", "prerequisites", "setup"),
    "test_steps": ("test steps", "steps", "test procedure", "procedure", "execution steps"),
    "expected_result": ("expected result", "expected results", "expected outcome", "result"),
    "priority": ("priority", "test priority", "severity", "priority level"),
}
_CANONICAL_FIELDS = tuple(_FIELD_ALIASES)
_CASE_ATTRIBUTES = {
    "test_case_id": "test_case_id",
    "module": "module",
    "screen_name": "screen_name",
    "test_scenario": "test_scenario",
    "test_steps": "test_steps",
    "expected_result": "expected_result",
    "priority": "priority",
}


@dataclass(frozen=True)
class StandardizationConfig:
    """Formatting rules that do not infer business meaning."""

    not_applicable_markers: tuple[str, ...] = ("N/A", "NA", "Not Applicable")

    def __post_init__(self) -> None:
        if not self.not_applicable_markers:
            raise ValueError("At least one not-applicable marker must be configured.")


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        # Phase 2 already converts spreadsheet nulls to None. Keep this safe for
        # direct callers that provide pandas/NumPy scalar nulls.
        missing = pd.isna(value)
        if getattr(missing, "ndim", 0) == 0:
            return bool(missing)
    except (TypeError, ValueError):
        return False
    return False


def _values_differ(original: Any, standardized: str | None) -> bool:
    try:
        equal = original == standardized
        if getattr(equal, "ndim", 0) == 0:
            return not bool(equal)
    except (TypeError, ValueError):
        return True
    return True


def _find_source_value(case: ImportedTestCase, field_name: str) -> tuple[Any, str | None, bool]:
    """Return raw cell value, source column, and whether the mapping is ambiguous."""
    columns = case.original_data or {}
    aliases = {normalize_header(alias) for alias in _FIELD_ALIASES[field_name]}
    matched_columns = [column for column in columns if normalize_header(str(column)) in aliases]

    if len(matched_columns) > 1:
        return None, None, True
    if len(matched_columns) == 1:
        column = matched_columns[0]
        return columns[column], column, False

    # Preserve Phase 2's unique/manual canonical mapping when available.
    detected = source_columns(case).get(field_name)
    if detected in columns:
        return columns[detected], detected, False

    attribute = _CASE_ATTRIBUTES.get(field_name)
    fallback = getattr(case, attribute, None) if attribute else None
    return fallback, None, False


def _normalized_marker(value: str) -> str:
    return normalize_header(value)


def _normalize_inline(value: Any) -> str | None:
    if _is_empty(value):
        return None
    text = str(value).replace("\u00a0", " ").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    normalized = " ".join(text.split())
    return normalized or None


def _normalize_multiline(value: Any) -> str | None:
    if _is_empty(value):
        return None
    text = str(value).replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    output: list[str] = []
    blank_pending = False
    for line in text.split("\n"):
        normalized_line = " ".join(line.split())
        if not normalized_line:
            blank_pending = bool(output)
            continue
        if blank_pending and output:
            output.append("")
        output.append(normalized_line)
        blank_pending = False
    normalized = "\n".join(output).strip()
    return normalized or None


def _format_value(field_name: str, value: Any) -> str | None:
    if field_name in {"preconditions", "test_steps", "expected_result"}:
        return _normalize_multiline(value)
    return _normalize_inline(value)


def _change_reason(field_name: str, original: Any, standardized: str | None, is_na: bool) -> str:
    if is_na:
        return "Recognized an explicit not-applicable marker; retained its original value separately."
    if standardized is None:
        return "Removed whitespace-only content while retaining the original source value."
    if not isinstance(original, str):
        return "Converted the source cell to text for the canonical representation; no content was generated."
    if field_name == "test_scenario":
        return "Trimmed and collapsed title whitespace; wording, capitalization, and punctuation were preserved."
    if field_name in {"preconditions", "test_steps", "expected_result"}:
        return "Normalized line endings and whitespace without adding or removing instructions."
    return "Trimmed and collapsed whitespace without changing the field's wording."


def _status_for(
    raw_value: Any,
    source_column: str | None,
    ambiguous: bool,
    *,
    not_applicable_markers: set[str],
) -> StandardizedFieldStatus:
    if ambiguous:
        return StandardizedFieldStatus.AMBIGUOUS
    if _is_empty(raw_value):
        return StandardizedFieldStatus.MISSING if source_column is not None else StandardizedFieldStatus.NOT_PROVIDED
    if isinstance(raw_value, str) and _normalized_marker(raw_value.strip(" .\t\r\n")) in not_applicable_markers:
        return StandardizedFieldStatus.NOT_APPLICABLE
    return StandardizedFieldStatus.PRESENT


def standardize_test_case(
    case: ImportedTestCase,
    config: StandardizationConfig | None = None,
) -> StandardizedTestCase:
    """Create a formatting-only canonical view without mutating the imported row."""
    selected_config = config or StandardizationConfig()
    markers = {_normalized_marker(marker) for marker in selected_config.not_applicable_markers}
    originals: dict[str, Any] = {}
    values: dict[str, str | None] = {}
    statuses: list[tuple[str, StandardizedFieldStatus]] = []
    changes: list[StandardizationChange] = []
    for field_name in _CANONICAL_FIELDS:
        raw, source_column, ambiguous = _find_source_value(case, field_name)
        originals[field_name] = raw
        status = _status_for(raw, source_column, ambiguous, not_applicable_markers=markers)
        statuses.append((field_name, status))
        value = None if status is StandardizedFieldStatus.NOT_APPLICABLE else _format_value(field_name, raw)
        values[field_name] = value
        if _values_differ(raw, value) and not _is_empty(raw):
            changes.append(StandardizationChange(
                field_name=field_name,
                original_value=raw,
                standardized_value=value,
                reason=_change_reason(field_name, raw, value, status is StandardizedFieldStatus.NOT_APPLICABLE),
            ))
        elif isinstance(raw, str) and raw and not raw.strip():
            changes.append(StandardizationChange(
                field_name=field_name,
                original_value=raw,
                standardized_value=None,
                reason=_change_reason(field_name, raw, None, False),
            ))

    recognized_headers = {
        normalize_header(alias)
        for aliases in _FIELD_ALIASES.values()
        for alias in aliases
    }
    unknown_columns = {
        key: deepcopy(value)
        for key, value in (case.original_data or {}).items()
        if normalize_header(str(key)) not in recognized_headers
    }
    original_data = deepcopy(case.original_data or {})
    original_scenario = originals["test_scenario"]
    original_test_case_id = originals["test_case_id"]

    return StandardizedTestCase(
        test_case_id=values["test_case_id"],
        module=values["module"],
        screen_name=values["screen_name"],
        title=values["test_scenario"],
        preconditions=values["preconditions"],
        test_steps=values["test_steps"],
        expected_result=values["expected_result"],
        priority=values["priority"],
        source_filename=case.source_filename,
        worksheet_name=case.worksheet_name,
        excel_row_number=case.source_row_number,
        original_test_case_id=original_test_case_id,
        original_scenario=original_scenario,
        original_values=deepcopy(originals),
        original_data=original_data,
        unknown_columns=unknown_columns,
        field_statuses=tuple(statuses),
        changes=tuple(changes),
        source_validation_status=case.validation_status,
        source_validation_issues=tuple(case.validation_issues),
    )


def standardize_test_cases(
    cases: Iterable[ImportedTestCase],
    config: StandardizationConfig | None = None,
) -> tuple[StandardizedTestCase, ...]:
    """Standardize a collection independently while preserving order and duplicates."""
    return tuple(standardize_test_case(case, config) for case in cases)
