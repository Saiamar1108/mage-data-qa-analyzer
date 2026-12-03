"""Session-bound adapter for explicit rule-based analysis runs."""

from __future__ import annotations

import hashlib
from collections.abc import MutableMapping
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from src.qa_analyst.analysis.results import AnalysisResult, DuplicateMatchCategory
from src.qa_analyst.analysis.organisation_engine import (
    MANDATORY,
    NO_SCREEN_LABEL,
    OPTIONAL,
    UNCATEGORISED,
    DuplicateKind,
    OrganisationResult,
    assist_categories_with_provider,
    build_organisation,
    priority_class,
    screen_group_key,
)
from src.qa_analyst.analysis.rules import AnalysisConfig, DuplicateRules
from src.qa_analyst.analysis.text_utils import normalize_group_label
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



ORGANISATION_RESULT = "qa_organisation_result"
ORGANISATION_DECISIONS = "qa_organisation_decisions"
DUPLICATE_DECISIONS = ("Unreviewed", "Confirmed duplicate", "Not a duplicate")
_REQUIRED_FIELD_ISSUES = {
    "missing_scenario": "Test Scenarios",
    "missing_screen": "Screen Name",
}
_KIND_RANK = {kind: rank for rank, kind in enumerate((
    DuplicateKind.EXACT, DuplicateKind.NEAR, DuplicateKind.SEMANTIC, DuplicateKind.RELATED,
))}


def build_organisation_for_active_upload(state: MutableMapping[str, Any], analysis: AnalysisResult) -> OrganisationResult:
    """Deterministic organisation; review decisions reset for each new result."""
    cases = validated_cases_from_state(state)
    result = build_organisation(cases, analysis)
    state[ORGANISATION_RESULT] = result
    state[ORGANISATION_DECISIONS] = {"screens": {}, "titles": {}, "duplicates": {}}
    return result


def categorise_with_ai_for_active_upload(state: MutableMapping[str, Any]) -> int:
    """Optional Gemini help for rule-uncategorised rows (explicit opt-in only)."""
    from src.qa_analyst.ui.suggestions_controller import _provider_for_explicit_request

    result = state.get(ORGANISATION_RESULT)
    if not isinstance(result, OrganisationResult):
        return 0
    categories, accepted = assist_categories_with_provider(
        validated_cases_from_state(state), result.categories, _provider_for_explicit_request(),
    )
    state[ORGANISATION_RESULT] = replace(result, categories=categories, ai_categorised=accepted)
    return accepted


def organisation_summary(
    analysis: AnalysisResult,
    cases,
    organisation: OrganisationResult | None = None,
    decisions: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Summarise organisation results; nothing here changes source rows.

    Rows stay keyed by (filename, worksheet, Excel row). Approved screen merges
    only change display grouping. Unique rows appear in no exact, near or
    semantic duplicate pair ("related but different" pairs do not count).
    """
    cases = tuple(cases)
    organisation = organisation or build_organisation(cases, analysis)
    decisions = decisions or {}
    screen_decisions = decisions.get("screens", {})
    title_decisions = decisions.get("titles", {})
    duplicate_decisions = decisions.get("duplicates", {})

    def key(reference) -> tuple[str, str, int]:
        return (reference.source_filename, reference.worksheet_name, reference.original_row_number)

    approved_merges = [item for item in organisation.screen_suggestions if screen_decisions.get(item.suggestion_id)]
    category_by_row = {key(item.reference): item for item in organisation.categories}
    title_by_row = {key(item.reference): item for item in organisation.title_suggestions}
    strongest: dict[tuple[str, str, int], DuplicateKind] = {}
    partners: dict[tuple[str, str, int], list[str]] = {}
    for item in organisation.duplicates:
        for own, other in ((item.first, item.second), (item.second, item.first)):
            current = strongest.get(key(own))
            if current is None or _KIND_RANK[item.kind] < _KIND_RANK[current]:
                strongest[key(own)] = item.kind
            partners.setdefault(key(own), []).append(f"row {other.original_row_number} ({item.kind.value})")

    missing_by_field = {label: 0 for label in _REQUIRED_FIELD_ISSUES.values()}
    missing_rows: dict[tuple[str, str, int], list[str]] = {}
    for item in analysis.incomplete_case_report:
        label = _REQUIRED_FIELD_ISSUES.get(item.issue_code)
        if label:
            missing_by_field[label] += 1
            missing_rows.setdefault(key(item.test_case_reference), []).append(label)

    screens: dict[str, dict[str, list[dict[str, Any]]]] = {}
    labels: dict[str, str] = {}
    for case in cases:
        row_key = (case.source_filename, case.worksheet_name, case.source_row_number)
        group = screen_group_key(case.screen_name, approved_merges)
        merged_into = next((item.proposed_name for item in approved_merges
                            if normalize_group_label(item.proposed_name) == group), None)
        labels.setdefault(group, merged_into or " ".join((case.screen_name or "").split()) or NO_SCREEN_LABEL)
        category = category_by_row.get(row_key)
        title = title_by_row.get(row_key)
        kind = strongest.get(row_key)
        screens.setdefault(group, {}).setdefault(category.category if category else UNCATEGORISED, []).append({
            "Source filename": case.source_filename,
            "Worksheet": case.worksheet_name,
            "Excel row": case.source_row_number,
            "Original scenario": case.test_scenario or "",
            "Proposed title": title.proposed_title if title else "",
            "Title approved": bool(title and title_decisions.get(title.suggestion_id)),
            "Screen Name (original)": case.screen_name or "",
            "Priority (original)": case.priority or "",
            "Priority meaning": priority_class(case.priority),
            "Group evidence": (
                f"{category.source}: {', '.join(category.matched_terms)} ({category.evidence_field})"
                if category and category.matched_terms else (category.source if category else "")
            ),
            "Duplicate status": kind.value if kind else "Unique",
            "Matches": "; ".join(partners.get(row_key, ())),
            "Missing required fields": ", ".join(missing_rows.get(row_key, ())),
        })

    order = sorted(screens, key=lambda item: (item == "", labels[item].casefold()))
    counts = {kind: sum(1 for item in organisation.duplicates if item.kind is kind) for kind in DuplicateKind}
    duplicate_kinds = {DuplicateKind.EXACT, DuplicateKind.NEAR, DuplicateKind.SEMANTIC}
    return {
        "total": len(cases),
        "screens": sum(1 for item in screens if item),
        "has_blank_screen": "" in screens,
        "scenario_groups": sum(len(groups) for groups in screens.values()),
        "exact_duplicates": counts[DuplicateKind.EXACT],
        "potential_duplicates": counts[DuplicateKind.NEAR],
        "semantic_duplicates": counts[DuplicateKind.SEMANTIC],
        "related_pairs": counts[DuplicateKind.RELATED],
        "unique": sum(1 for case in cases if strongest.get(
            (case.source_filename, case.worksheet_name, case.source_row_number)) not in duplicate_kinds),
        "mandatory": sum(1 for case in cases if priority_class(case.priority) == MANDATORY),
        "optional": sum(1 for case in cases if priority_class(case.priority) == OPTIONAL),
        "missing_required_rows": len(missing_rows),
        "missing_by_field": missing_by_field,
        "groups": tuple(
            (labels[item], tuple((name, tuple(rows)) for name, rows in sorted(
                screens[item].items(), key=lambda entry: (entry[0] == UNCATEGORISED, entry[0]))))
            for item in order
        ),
        "screen_suggestions": tuple({
            "id": item.suggestion_id,
            "Approve merge": bool(screen_decisions.get(item.suggestion_id)),
            "Proposed screen name": item.proposed_name,
            "Variants (rows)": ", ".join(f"{name} ({count})" for name, count in item.variants),
            "Reason": item.reason,
        } for item in organisation.screen_suggestions),
        "title_suggestions": tuple({
            "id": item.suggestion_id,
            "Approve": bool(title_decisions.get(item.suggestion_id)),
            "Source": f"{item.reference.worksheet_name} · row {item.reference.original_row_number}",
            "Original title": item.original_title,
            "Proposed title": item.proposed_title,
            "Changes": ", ".join(item.changes),
        } for item in organisation.title_suggestions),
        "duplicates": tuple({
            "id": item.finding_id,
            "Decision": duplicate_decisions.get(item.finding_id, DUPLICATE_DECISIONS[0]),
            "Type": item.kind.value,
            "First": f"{item.first.worksheet_name} · row {item.first.original_row_number}",
            "First scenario": item.first.original_scenario or "",
            "Second": f"{item.second.worksheet_name} · row {item.second.original_row_number}",
            "Second scenario": item.second.original_scenario or "",
            "Screens": " / ".join(name or "(none)" for name in item.screens),
            "Title score": f"{item.title_score:.0%}",
            "Steps score": "" if item.steps_score is None else f"{item.steps_score:.0%}",
            "Expected score": "" if item.expected_score is None else f"{item.expected_score:.0%}",
            "Reason": item.reason,
        } for item in organisation.duplicates),
    }
