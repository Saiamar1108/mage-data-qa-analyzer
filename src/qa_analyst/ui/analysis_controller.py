"""Session-bound adapter for explicit rule-based analysis runs."""

from __future__ import annotations

import hashlib
from collections.abc import MutableMapping
from typing import Any

from src.qa_analyst.analysis.results import AnalysisResult, DuplicateMatchCategory
from src.qa_analyst.analysis.rules import AnalysisConfig, DuplicateRules
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases

# Duplicates are reported within and across screens; findings are review-only.
WORKSPACE_ANALYSIS_CONFIG = AnalysisConfig(duplicates=DuplicateRules(compare_across_screens=True))
from src.qa_analyst.ingestion.data_validator import DataValidationResult
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    ANALYSIS_ERROR,
    ANALYSIS_RESULT,
    ANALYSIS_SOURCE_FINGERPRINT,
    UPLOAD_VALIDATION,
)
from src.qa_analyst.ui.upload_validation import UploadValidationOutcome


class AnalysisUIError(ValueError):
    """Safe message suitable for display in the dashboard."""


def validated_cases_from_state(state: MutableMapping[str, Any]) -> tuple:
    """Return cases only when the current session upload validated successfully."""
    upload = state.get(ACTIVE_UPLOAD)
    outcome = state.get(UPLOAD_VALIDATION)
    if (not isinstance(upload, dict) or not isinstance(upload.get("content"), bytes)
            or not isinstance(outcome, UploadValidationOutcome)
            or outcome.error_message is not None
            or not outcome.is_readable
            or outcome.filename != upload.get("filename")
            or outcome.validation is None
            or outcome.validation.source_filename != upload.get("filename")):
        return ()
    return outcome.validation.cases


def active_source_fingerprint(state: MutableMapping[str, Any]) -> str | None:
    """Fingerprint the in-memory validated upload without exposing its contents."""
    upload = state.get(ACTIVE_UPLOAD)
    if not isinstance(upload, dict):
        return None
    filename, content = upload.get("filename"), upload.get("content")
    if not isinstance(filename, str) or not isinstance(content, bytes):
        return None
    return hashlib.sha256(filename.encode("utf-8") + b"\0" + content).hexdigest()


def run_analysis_for_active_upload(state: MutableMapping[str, Any]) -> AnalysisResult:
    """Analyze the current validated upload and cache results for this source."""
    cases = validated_cases_from_state(state)
    if not cases:
        raise AnalysisUIError("A successfully validated upload with test cases is required before analysis.")

    fingerprint = active_source_fingerprint(state)
    if fingerprint is None:
        raise AnalysisUIError("The active upload is unavailable. Validate the file again before analysis.")
    try:
        result = analyze_test_cases(cases, WORKSPACE_ANALYSIS_CONFIG)
    except Exception as exc:
        # Avoid exposing source rows, cell contents, or implementation details.
        state[ANALYSIS_ERROR] = "Analysis could not be completed. Retry the analysis or validate the upload again."
        raise AnalysisUIError(state[ANALYSIS_ERROR]) from exc

    state[ANALYSIS_RESULT] = result
    state[ANALYSIS_SOURCE_FINGERPRINT] = fingerprint
    state[ANALYSIS_ERROR] = None
    return result


def current_analysis_from_state(state: MutableMapping[str, Any]) -> AnalysisResult | None:
    """Return cached output only when it still belongs to the active upload."""
    result = state.get(ANALYSIS_RESULT)
    if not isinstance(result, AnalysisResult):
        return None
    current_fingerprint = active_source_fingerprint(state)
    if (current_fingerprint is None
            or state.get(ANALYSIS_SOURCE_FINGERPRINT) != current_fingerprint
            or result.total_test_cases != len(validated_cases_from_state(state))):
        return None
    return result


_REQUIRED_FIELD_ISSUES = {
    "missing_scenario": "Test Scenarios",
    "missing_screen": "Screen Name",
    "missing_priority": "Priority",
}
NO_SCREEN_LABEL = "(No screen name)"


def organisation_summary(analysis: AnalysisResult, cases) -> dict[str, Any]:
    """Summarise organisation results by screen without changing source rows.

    Each row stays keyed by (filename, worksheet, Excel row). Unique cases are
    rows that appear in no exact or near-duplicate finding.
    """
    def key(reference) -> tuple[str, str, int]:
        return (reference.source_filename, reference.worksheet_name, reference.original_row_number)

    exact = [item for item in analysis.duplicate_report if item.match_category is DuplicateMatchCategory.EXACT_DUPLICATE]
    potential = [item for item in analysis.duplicate_report if item.match_category is not DuplicateMatchCategory.EXACT_DUPLICATE]
    duplicate_status: dict[tuple[str, str, int], str] = {}
    for label, findings in (("Potential duplicate", potential), ("Exact duplicate", exact)):
        for item in findings:
            for reference in (item.first_test_case_reference, item.second_test_case_reference):
                duplicate_status[key(reference)] = label
    missing_by_field = {label: 0 for label in _REQUIRED_FIELD_ISSUES.values()}
    missing_rows: dict[tuple[str, str, int], list[str]] = {}
    for item in analysis.incomplete_case_report:
        label = _REQUIRED_FIELD_ISSUES.get(item.issue_code)
        if label:
            missing_by_field[label] += 1
            missing_rows.setdefault(key(item.test_case_reference), []).append(label)

    groups: dict[str, list[dict[str, Any]]] = {}
    labels: dict[str, str] = {}
    for case in cases:
        screen = (case.screen_name or "").strip()
        group_key = " ".join(screen.split()).casefold()
        labels.setdefault(group_key, screen or NO_SCREEN_LABEL)
        row_key = (case.source_filename, case.worksheet_name, case.source_row_number)
        groups.setdefault(group_key, []).append({
            "Source filename": case.source_filename,
            "Worksheet": case.worksheet_name,
            "Excel row": case.source_row_number,
            "Test Scenarios": case.test_scenario or "",
            "Screen Name": case.screen_name or "",
            "Priority": case.priority or "",
            "Duplicate status": duplicate_status.get(row_key, "Unique"),
            "Missing required fields": ", ".join(missing_rows.get(row_key, ())),
        })
    ordered = sorted(groups, key=lambda item: (item == "", labels[item].casefold()))
    return {
        "total": len(cases),
        "screens": sum(1 for item in groups if item),
        "has_blank_screen": "" in groups,
        "exact_duplicates": len(exact),
        "potential_duplicates": len(potential),
        "unique": sum(1 for rows in groups.values() for row in rows if row["Duplicate status"] == "Unique"),
        "missing_required_rows": len(missing_rows),
        "missing_by_field": missing_by_field,
        "groups": tuple((labels[item], tuple(groups[item])) for item in ordered),
    }
