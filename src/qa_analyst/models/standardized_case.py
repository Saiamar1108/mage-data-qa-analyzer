"""Domain records for standardized test cases and their provenance."""

from dataclasses import dataclass
from enum import Enum
from typing import Any

from src.qa_analyst.models.imported_case import ValidationStatus


class StandardizedFieldStatus(str, Enum):
    """Describe the source state of a standardized field."""

    PRESENT = "Present"
    MISSING = "Missing"
    NOT_APPLICABLE = "Not Applicable"
    NOT_PROVIDED = "Not Provided"
    AMBIGUOUS = "Ambiguous Source"


@dataclass(frozen=True)
class StandardizationChange:
    """One formatting-only change from a source value to a standardized value."""

    field_name: str
    original_value: Any
    standardized_value: str | None
    reason: str


@dataclass(frozen=True)
class StandardizedTestCase:
    """Canonical field values alongside untouched source values and traceability."""

    test_case_id: str | None
    module: str | None
    screen_name: str | None
    title: str | None
    preconditions: str | None
    test_steps: str | None
    expected_result: str | None
    priority: str | None
    source_filename: str
    worksheet_name: str
    excel_row_number: int
    original_test_case_id: Any
    original_scenario: Any
    original_values: dict[str, Any]
    original_data: dict[str, Any]
    unknown_columns: dict[str, Any]
    field_statuses: tuple[tuple[str, StandardizedFieldStatus], ...]
    changes: tuple[StandardizationChange, ...]
    source_validation_status: ValidationStatus
    source_validation_issues: tuple[str, ...]
    review_status: str = "Pending Review"

    @property
    def modified_fields(self) -> tuple[str, ...]:
        """Return fields changed in this standardized representation."""
        return tuple(dict.fromkeys(change.field_name for change in self.changes))

    @property
    def missing_fields(self) -> tuple[str, ...]:
        """Fields with a source column present but no value in that source row."""
        return self._fields_with_status(StandardizedFieldStatus.MISSING)

    @property
    def not_applicable_fields(self) -> tuple[str, ...]:
        """Fields explicitly marked not applicable in their source cells."""
        return self._fields_with_status(StandardizedFieldStatus.NOT_APPLICABLE)

    @property
    def not_provided_fields(self) -> tuple[str, ...]:
        """Fields whose source column was not supplied."""
        return self._fields_with_status(StandardizedFieldStatus.NOT_PROVIDED)

    @property
    def ambiguous_fields(self) -> tuple[str, ...]:
        """Fields with multiple possible source columns and no unique mapping."""
        return self._fields_with_status(StandardizedFieldStatus.AMBIGUOUS)

    @property
    def traceability(self) -> tuple[str, str, int]:
        """Stable source locator: filename, worksheet, and original Excel row."""
        return self.source_filename, self.worksheet_name, self.excel_row_number

    def status_for(self, field_name: str) -> StandardizedFieldStatus:
        """Return a field's source status, or NOT_PROVIDED for unknown names."""
        return dict(self.field_statuses).get(field_name, StandardizedFieldStatus.NOT_PROVIDED)

    def _fields_with_status(self, status: StandardizedFieldStatus) -> tuple[str, ...]:
        return tuple(name for name, value in self.field_statuses if value is status)
