"""Structured representation of one imported legacy test case."""

from dataclasses import dataclass
from enum import Enum
from typing import Any


class ValidationStatus(str, Enum):
    VALID = "Valid"
    INCOMPLETE = "Incomplete"
    NEEDS_REVIEW = "Needs Review"


@dataclass(frozen=True)
class ImportedTestCase:
    """A normalized case that retains its original workbook row and values."""

    test_case_id: str | None
    test_scenario: str | None
    screen_name: str | None
    module: str | None
    priority: str | None
    test_steps: str | None
    expected_result: str | None
    source_filename: str
    worksheet_name: str
    source_row_number: int
    validation_status: ValidationStatus
    validation_issues: tuple[str, ...]
    original_data: dict[str, Any]


@dataclass(frozen=True)
class ValidationIssue:
    """An issue tied to an imported test case or source worksheet."""

    code: str
    message: str
    worksheet_name: str | None = None
    source_row_number: int | None = None
