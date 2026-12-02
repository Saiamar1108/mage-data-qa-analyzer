"""Interactive Streamlit dashboard for Phase 3 rule-based analysis results."""

from __future__ import annotations

from collections import Counter, defaultdict, deque

import pandas as pd
import streamlit as st

from src.qa_analyst.analysis.results import AnalysisResult, CaseReference, DuplicateFinding
from src.qa_analyst.ui.analysis_controller import (
    AnalysisUIError,
    current_analysis_from_state,
    run_analysis_for_active_upload,
    validated_cases_from_state,
)
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.session_state import ACTIVE_UPLOAD, ANALYSIS_ERROR


_ALL = "All"
_ISSUE_FIELDS = {
    "missing_scenario": "Test Scenario / Title",
    "missing_screen": "Screen Name",
    "missing_priority": "Priority",
    "missing_test_steps": "Test Steps",
    "missing_expected_result": "Expected Result",
}


def render_analysis_dashboard() -> None:
    """Run and explore Phase 3 analysis for the current validated upload."""
    st.title("QA Analysis Dashboard")
    st.caption("Rule-based completeness, duplicate, coverage, module, and screen analysis.")

    upload = st.session_state.get(ACTIVE_UPLOAD)
    cases = validated_cases_from_state(st.session_state)
    if not cases:
        st.info("Validate an upload containing test cases before running analysis.")
        return

    st.write(f"**Source:** {safe_display_text(upload['filename'])} · {len(cases):,} imported test cases")
    run_clicked = st.button("Run Analysis", type="primary", key="qa_run_analysis")
    if run_clicked:
        try:
            with st.spinner("Analyzing test cases…"):
                run_analysis_for_active_upload(st.session_state)
        except AnalysisUIError as exc:
            st.error(str(exc))

    error_message = st.session_state.get(ANALYSIS_ERROR)
    if error_message:
        st.error(error_message)
    result = current_analysis_from_state(st.session_state)
    if result is None:
        st.info("Analysis has not been run for this validated upload yet. Select Run Analysis to begin.")
        return

    render_status("Analysis complete")
    _render_metrics(result)
    _render_filters_and_sections(result)


def _render_metrics(result: AnalysisResult) -> None:
    complete = sum(item.valid_test_cases for item in result.module_statistics)
    incomplete = sum(item.incomplete_test_cases for item in result.module_statistics)
    duplicate_groups, _ = _duplicate_group_rows(result)
    coverage_counts = Counter(item.status.value for item in result.coverage_report)
    potential_gaps = coverage_counts.get("Not Evident", 0) + coverage_counts.get("Possibly Covered", 0)
    render_metrics((
        ("Total test cases", result.total_test_cases),
        ("Complete test cases", complete),
        ("Incomplete test cases", incomplete),
        ("Duplicate groups", duplicate_groups),
    ))
    render_metrics((
        ("Coverage categories", len(result.coverage_report)),
        ("Covered categories", coverage_counts.get("Covered", 0)),
        ("Potential coverage gaps", potential_gaps),
        ("Modules / screens", f"{len(result.module_statistics)} / {len(result.screen_analyses)}"),
    ))


def _render_filters_and_sections(result: AnalysisResult) -> None:
    context = _case_context(result)
    modules = sorted({item.module_name for item in result.module_statistics})
    module_options = [_ALL, *modules]
    selected_module = st.selectbox("Filter module", module_options, key="qa_analysis_module_filter")
    screens = sorted({
        (item.module_name, item.screen_name)
        for item in result.screen_analyses
        if selected_module == _ALL or item.module_name == selected_module
    })
    screen_options: list[tuple[str, str] | None] = [None, *screens]
    selected_screen = st.selectbox(
        "Filter screen",
        screen_options,
        format_func=lambda value: _ALL if value is None else f"{value[0]} · {value[1]}",
        key="qa_analysis_screen_filter",
    )

    incomplete_tab, duplicate_tab, coverage_tab, distribution_tab = st.tabs((
        "Incomplete Test Cases", "Duplicate Detection", "Coverage Analysis", "Module & Screen Statistics",
    ))
    with incomplete_tab:
        _render_incomplete(result, context, selected_module, selected_screen)
    with duplicate_tab:
        _render_duplicates(result, context, selected_module, selected_screen)
    with coverage_tab:
        _render_coverage(result, selected_module, selected_screen)
    with distribution_tab:
        _render_distribution(result, selected_module, selected_screen)


def _render_incomplete(result: AnalysisResult, context: dict, selected_module: str, selected_screen) -> None:
    severities = sorted({finding.severity.value for finding in result.incomplete_case_report})
    selected_severity = st.selectbox(
        "Filter severity", [_ALL, *severities], key="qa_analysis_severity_filter",
    )
    rows = []
    for finding in result.incomplete_case_report:
        reference = finding.test_case_reference
        if not _reference_matches(reference, context, selected_module, selected_screen):
            continue
        if selected_severity != _ALL and finding.severity.value != selected_severity:
            continue
        rows.append({
            "Severity": finding.severity.value,
            "Issue": finding.issue,
            "Issue code": finding.issue_code,
            "Missing / affected field": _ISSUE_FIELDS.get(finding.issue_code, "Not a missing-field issue"),
            "Scenario": finding.scenario or "",
            "Screen": finding.screen_name or "",
            "Explanation": finding.reason,
            "Source": _reference_label(reference),
        })
    render_table(rows, empty_message="No incomplete-case findings match the selected filters.")


def _render_duplicates(result: AnalysisResult, context: dict, selected_module: str, selected_screen) -> None:
    group_count, rows = _duplicate_group_rows(result)
    filtered = []
    for row in rows:
        first_key = row["_first_key"]
        second_key = row["_second_key"]
        first_context = context.get(first_key, (None, None))
        second_context = context.get(second_key, (None, None))
        if selected_module != _ALL and selected_module not in first_context + second_context:
            continue
        if selected_screen is not None and selected_screen not in (first_context, second_context):
            continue
        filtered.append({key: value for key, value in row.items() if not key.startswith("_")})
    st.caption(f"{group_count} duplicate group(s) found before filters; individual matching pairs are shown below.")
    if result.duplicate_candidate_limit_reached:
        st.warning("The configured duplicate-candidate limit was reached; the report may be partial.")
    render_table(filtered, empty_message="No duplicate findings match the selected filters.")


def _render_coverage(result: AnalysisResult, selected_module: str, selected_screen) -> None:
    findings = [
        item for item in result.coverage_report
        if (selected_module == _ALL or item.module_name == selected_module)
        and (selected_screen is None or (item.module_name, item.screen_name) == selected_screen)
    ]
    counts = Counter(item.status.value for item in findings)
    coverage_rows = [{"Coverage status": status, "Category count": count}
                     for status, count in sorted(counts.items())]
    left, right = st.columns((1, 2))
    with left:
        render_table(coverage_rows, empty_message="No coverage categories match the selected filters.")
    with right:
        if coverage_rows:
            chart_data = pd.DataFrame(
                {"Count": [row["Category count"] for row in coverage_rows]},
                index=[row["Coverage status"] for row in coverage_rows],
            )
            st.bar_chart(chart_data)
        else:
            st.info("Coverage chart will appear after analysis results are available.")

    rows = [{
        "Module": item.module_name or "",
        "Screen": item.screen_name or "",
        "Category": item.coverage_category,
        "Status": item.status.value,
        "Matching source rows": "; ".join(_reference_label(ref) for ref in item.matching_test_case_references) or "None found",
        "Explanation": item.explanation,
        "Manual verification required": item.manual_verification_required,
    } for item in findings]
    render_table(rows, empty_message="No coverage findings match the selected filters.")


def _render_distribution(result: AnalysisResult, selected_module: str, selected_screen) -> None:
    modules = [item for item in result.module_statistics
               if selected_module == _ALL or item.module_name == selected_module]
    screens = [item for item in result.screen_analyses
               if (selected_module == _ALL or item.module_name == selected_module)
               and (selected_screen is None or (item.module_name, item.screen_name) == selected_screen)]
    module_rows = [{
        "Module": item.module_name,
        "Test cases": item.total_test_cases,
        "Complete": item.valid_test_cases,
        "Incomplete": item.incomplete_test_cases,
        "Screens": item.screen_count,
    } for item in modules]
    screen_rows = [{
        "Module": item.module_name,
        "Screen": item.screen_name,
        "Test cases": item.total_test_cases,
        "Complete": item.valid_test_cases,
        "Incomplete": item.incomplete_test_cases,
        "Potential duplicates": item.potential_duplicates,
    } for item in screens]
    left, right = st.columns(2)
    with left:
        st.subheader("Test cases by module")
        render_table(module_rows, empty_message="No module statistics match the selected filters.")
    with right:
        st.subheader("Test cases by screen")
        render_table(screen_rows, empty_message="No screen statistics match the selected filters.")
    if module_rows:
        chart = pd.DataFrame(
            {"Test cases": [item["Test cases"] for item in module_rows]},
            index=[item["Module"] for item in module_rows],
        )
        st.bar_chart(chart)


def _case_context(result: AnalysisResult) -> dict[tuple[str, str, int], tuple[str, str]]:
    return {
        (case.source_filename, case.worksheet_name, case.source_row_number):
        (stat.module_name, stat.screen_name)
        for stat in result.screen_analyses
        for case in stat.test_cases
    }


def _reference_matches(reference: CaseReference, context, selected_module: str, selected_screen) -> bool:
    case_context = context.get(reference.key, (None, None))
    if selected_module != _ALL and case_context[0] != selected_module:
        return False
    return selected_screen is None or case_context == selected_screen


def _reference_label(reference: CaseReference) -> str:
    case_id = f" · ID {reference.original_test_case_id}" if reference.original_test_case_id else ""
    scenario = f" · {reference.original_scenario}" if reference.original_scenario else ""
    return (f"{reference.source_filename} · {reference.worksheet_name} · "
            f"row {reference.original_row_number}{case_id}{scenario}")


def _duplicate_group_rows(result: AnalysisResult) -> tuple[int, list[dict[str, object]]]:
    """Group backend duplicate pairs into connected source-row components."""
    findings: tuple[DuplicateFinding, ...] = result.duplicate_report
    adjacency: dict[tuple[str, str, int], set[tuple[str, str, int]]] = defaultdict(set)
    references: dict[tuple[str, str, int], CaseReference] = {}
    for finding in findings:
        first, second = finding.first_test_case_reference, finding.second_test_case_reference
        adjacency[first.key].add(second.key)
        adjacency[second.key].add(first.key)
        references[first.key] = first
        references[second.key] = second

    component_by_key: dict[tuple[str, str, int], int] = {}
    component_number = 0
    for root in sorted(adjacency):
        if root in component_by_key:
            continue
        component_number += 1
        component_by_key[root] = component_number
        queue = deque([root])
        while queue:
            current = queue.popleft()
            for neighbor in sorted(adjacency[current]):
                if neighbor not in component_by_key:
                    component_by_key[neighbor] = component_number
                    queue.append(neighbor)

    rows = []
    for finding in findings:
        first, second = finding.first_test_case_reference, finding.second_test_case_reference
        rows.append({
            "Group": component_by_key[first.key],
            "First case": _reference_label(first),
            "Matching case": _reference_label(second),
            "Similarity": f"{finding.similarity_score:.3f}",
            "Match type": finding.match_category.value,
            "Screens": " · ".join(name or "(Unspecified screen)" for name in finding.screen_names),
            "Evidence": finding.explanation,
            "Recommendation": finding.review_recommendation,
            "_first_key": first.key,
            "_second_key": second.key,
        })
    return component_number, rows
