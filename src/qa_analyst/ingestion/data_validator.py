"""Validate imported test cases and create workbook preview summaries."""

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Mapping

import pandas as pd

from src.qa_analyst.ingestion.column_detector import CANONICAL_LABELS, ColumnDetection, detect_columns
from src.qa_analyst.ingestion.excel_reader import WorkbookData
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationIssue, ValidationStatus


_VALID_PRIORITIES = {
    "p", "p0", "p1", "p2", "p3", "p4", "high", "medium", "low", "critical",
    "blocker", "urgent", "h", "m", "l",
}


@dataclass(frozen=True)
class WorkbookPreview:
    total_worksheets: int
    total_records: int
    total_valid_records: int
    total_incomplete_records: int
    total_needs_review_records: int
    available_columns: tuple[str, ...]
    detected_column_mappings: dict[str, dict[str, str]]
    ambiguous_column_suggestions: dict[str, dict[str, tuple[str, ...]]]
    screen_names: tuple[str, ...]
    priority_distribution: dict[str, int]
    missing_value_summary: dict[str, int]
    empty_row_count: int
    worksheet_errors: tuple[ValidationIssue, ...]


@dataclass(frozen=True)
class DataValidationResult:
    source_filename: str
    cases: tuple[ImportedTestCase, ...]
    column_detections: dict[str, ColumnDetection]
    issues: tuple[ValidationIssue, ...]
    total_worksheets: int
    empty_row_count: int

    def preview(self) -> WorkbookPreview:
        """Return counts and distributions for a future dashboard preview."""
        valid = sum(case.validation_status is ValidationStatus.VALID for case in self.cases)
        incomplete = sum(case.validation_status is ValidationStatus.INCOMPLETE for case in self.cases)
        review = sum(case.validation_status is ValidationStatus.NEEDS_REVIEW for case in self.cases)
        columns = sorted(
            {column for detection in self.column_detections.values() for column in detection.unmapped_columns}
            | {column for detection in self.column_detections.values() for column in detection.mapping.values()}
            | {
                column
                for detection in self.column_detections.values()
                for choices in detection.suggestions.values()
                for column in choices
            }
        )
        mappings = {name: detection.mapping for name, detection in self.column_detections.items()}
        suggestions = {
            name: detection.suggestions
            for name, detection in self.column_detections.items()
            if detection.suggestions
        }
        screens = tuple(sorted({case.screen_name for case in self.cases if case.screen_name}))
        priorities = dict(Counter(case.priority for case in self.cases if case.priority))
        missing: Counter[str] = Counter()
        for case in self.cases:
            for field_name, value in (
                ("test_case_id", case.test_case_id),
                ("test_scenario", case.test_scenario),
                ("screen_name", case.screen_name),
                ("module", case.module),
                ("priority", case.priority),
                ("test_steps", case.test_steps),
                ("expected_result", case.expected_result),
            ):
                is_required = field_name in {"test_scenario", "screen_name", "priority"}
                if value is None and (
                    is_required
                    or any(field_name in detection.mapping for detection in self.column_detections.values())
                ):
                    missing[field_name] += 1
        return WorkbookPreview(
            total_worksheets=self.total_worksheets,
            total_records=len(self.cases),
            total_valid_records=valid,
            total_incomplete_records=incomplete,
            total_needs_review_records=review,
            available_columns=tuple(columns),
            detected_column_mappings=mappings,
            ambiguous_column_suggestions=suggestions,
            screen_names=screens,
            priority_distribution=priorities,
            missing_value_summary=dict(missing),
            empty_row_count=self.empty_row_count,
            worksheet_errors=tuple(issue for issue in self.issues if issue.code == "worksheet_error"),
        )


def _missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and not value.strip()


def _text(value: Any) -> str | None:
    if _missing(value):
        return None
    return str(value).strip()


def _original_value(value: Any) -> Any:
    return None if _missing(value) else value


def validate_workbook(
    workbook: WorkbookData,
    manual_mappings: Mapping[str, Mapping[str, str]] | None = None,
) -> DataValidationResult:
    """Normalize and validate rows, retaining their original source values."""
    known_sheet_names = {sheet.name for sheet in workbook.worksheets}
    unknown_sheets = set(manual_mappings or {}) - known_sheet_names
    if unknown_sheets:
        raise ValueError(f"Manual mappings reference unknown worksheets: {', '.join(sorted(unknown_sheets))}.")

    detections: dict[str, ColumnDetection] = {}
    issues: list[ValidationIssue] = []
    drafts: list[ImportedTestCase] = []
    empty_row_count = sum(len(sheet.empty_row_numbers) for sheet in workbook.worksheets)

    for sheet in workbook.worksheets:
        if sheet.error:
            issues.append(ValidationIssue("worksheet_error", sheet.error, sheet.name))
            continue
        if sheet.frame is None:
            continue

        manual = (manual_mappings or {}).get(sheet.name)
        detection = detect_columns(tuple(sheet.frame.columns), manual)
        detections[sheet.name] = detection
        for canonical, candidates in detection.suggestions.items():
            issues.append(ValidationIssue(
                "ambiguous_column_mapping",
                f"Multiple columns may map to {CANONICAL_LABELS[canonical]}: {', '.join(candidates)}. Select one manually.",
                sheet.name,
            ))

        for row_position, (_, row) in enumerate(sheet.frame.iterrows()):
            original_data = {str(column): _original_value(value) for column, value in row.items()}
            normalized = {
                canonical: _text(row.get(source_column))
                for canonical, source_column in detection.mapping.items()
            }
            row_number = sheet.source_row_numbers[row_position]
            row_issues: list[str] = []
            incomplete = False
            needs_review = False

            if "test_scenario" not in detection.mapping:
                row_issues.append("Test scenario column was not detected.")
                incomplete = True
            elif normalized.get("test_scenario") is None:
                row_issues.append("Test scenario is missing.")
                incomplete = True

            for field_name, label in (("screen_name", "Screen name"), ("priority", "Priority")):
                if field_name not in detection.mapping:
                    row_issues.append(f"{label} column was not detected.")
                    incomplete = True
                elif normalized.get(field_name) is None and field_name != "priority":
                    # Blank Priority means "optional" (P means mandatory); it is
                    # a valid value, not a missing one.
                    row_issues.append(f"{label} is missing.")
                    incomplete = True

            for field_name, label in (("test_steps", "Test steps"), ("expected_result", "Expected result")):
                if field_name in detection.mapping and normalized.get(field_name) is None:
                    row_issues.append(f"{label} is missing.")
                    incomplete = True

            priority = normalized.get("priority")
            if priority and priority.casefold() not in _VALID_PRIORITIES:
                row_issues.append(f"Priority value '{priority}' is not a recognized priority label.")
                needs_review = True

            for field_name, label in (
                ("test_scenario", "Test scenario"),
                ("screen_name", "Screen name"),
                ("module", "Module"),
                ("test_steps", "Test steps"),
                ("expected_result", "Expected result"),
            ):
                if field_name in detection.mapping:
                    raw_value = row.get(detection.mapping[field_name])
                    if not _missing(raw_value) and not isinstance(raw_value, str):
                        row_issues.append(f"{label} has an unexpected non-text value.")
                        needs_review = True

            status = ValidationStatus.NEEDS_REVIEW if needs_review else (
                ValidationStatus.INCOMPLETE if incomplete else ValidationStatus.VALID
            )
            drafts.append(ImportedTestCase(
                test_case_id=normalized.get("test_case_id"),
                test_scenario=normalized.get("test_scenario"),
                screen_name=normalized.get("screen_name"),
                module=normalized.get("module"),
                priority=priority,
                test_steps=normalized.get("test_steps"),
                expected_result=normalized.get("expected_result"),
                source_filename=workbook.source_filename,
                worksheet_name=sheet.name,
                source_row_number=row_number,
                validation_status=status,
                validation_issues=tuple(row_issues),
                original_data=original_data,
            ))

    id_counts = Counter(case.test_case_id.strip().casefold() for case in drafts if case.test_case_id)
    cases: list[ImportedTestCase] = []
    for case in drafts:
        if case.test_case_id and id_counts[case.test_case_id.strip().casefold()] > 1:
            duplicate_issue = f"Test case ID '{case.test_case_id}' is duplicated in this workbook."
            case = replace(
                case,
                validation_status=ValidationStatus.NEEDS_REVIEW,
                validation_issues=case.validation_issues + (duplicate_issue,),
            )
            issues.append(ValidationIssue("duplicate_test_case_id", duplicate_issue, case.worksheet_name, case.source_row_number))
        cases.append(case)

    return DataValidationResult(
        source_filename=workbook.source_filename,
        cases=tuple(cases),
        column_detections=detections,
        issues=tuple(issues),
        total_worksheets=len(workbook.worksheets),
        empty_row_count=empty_row_count,
    )


def build_preview(result: DataValidationResult) -> WorkbookPreview:
    """Public convenience function for dashboard-ready workbook statistics."""
    return result.preview()
