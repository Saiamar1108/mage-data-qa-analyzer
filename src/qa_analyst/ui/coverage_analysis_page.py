"""Read-only coverage analysis workspace over Phase 3 results."""

from __future__ import annotations

from collections import defaultdict

import pandas as pd
import streamlit as st

from src.qa_analyst.analysis.results import CoverageFinding, CoverageStatus
from src.qa_analyst.ui.analysis_controller import (
    active_source_fingerprint,
    current_analysis_from_state,
    validated_cases_from_state,
)
from src.qa_analyst.ui.components.metrics import render_metrics
from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.safe_display import safe_display_text


_ALL = "All"
_UNSPECIFIED = "(Unspecified)"
_STATUS_ORDER = tuple(CoverageStatus)


def filter_coverage_findings(
    findings: tuple[CoverageFinding, ...],
    *,
    category: str | None = None,
    module: str | None = None,
    screen: str | None = None,
) -> tuple[CoverageFinding, ...]:
    """Filter existing classifications by exact category/module/screen labels."""
    return tuple(
        finding for finding in findings
        if (category is None or finding.status.value == category)
        and (module is None or _label(finding.module_name) == module)
        and (screen is None or _label(finding.screen_name) == screen)
    )


def coverage_summary(findings: tuple[CoverageFinding, ...]) -> tuple[dict[str, object], ...]:
    """Count actual finding statuses and show their share of the displayed set."""
    counts = {status: 0 for status in _STATUS_ORDER}
    for finding in findings:
        counts[finding.status] += 1
    total = len(findings)
    return tuple({
        "Coverage status": status.value,
        "Finding count": counts[status],
        "Percent of displayed findings": round(counts[status] * 100 / total, 1) if total else 0.0,
    } for status in _STATUS_ORDER)


def coverage_breakdown(findings: tuple[CoverageFinding, ...]) -> tuple[dict[str, object], ...]:
    """Aggregate report rows by their existing module and screen labels."""
    grouped: dict[tuple[str, str], dict[CoverageStatus, int]] = defaultdict(
        lambda: {status: 0 for status in _STATUS_ORDER}
    )
    for finding in findings:
        grouped[(_label(finding.module_name), _label(finding.screen_name))][finding.status] += 1
    rows = []
    for (module, screen), counts in sorted(grouped.items()):
        row: dict[str, object] = {"Module": module, "Screen": screen}
        row.update({status.value: counts[status] for status in _STATUS_ORDER})
        row["Total findings"] = sum(counts.values())
        rows.append(row)
    return tuple(rows)


def render_coverage_analysis_page() -> None:
    """Display only coverage output belonging to the validated active upload."""
    st.title("Coverage Analysis")
    st.caption("Explore Phase 3 coverage classifications and their source evidence.")

    if not validated_cases_from_state(st.session_state):
        st.info("Validate an upload containing test cases before viewing coverage analysis.")
        return
    result = current_analysis_from_state(st.session_state)
    if result is None:
        st.info("Coverage analysis is not available for this upload yet. Run Analysis on the Dashboard first.")
        return

    fingerprint = active_source_fingerprint(st.session_state) or "no-source"
    st.write(f"**Source:** {safe_display_text(st.session_state['qa_active_upload']['filename'])} · {result.total_test_cases:,} test cases")
    render_status("Analysis complete")

    findings = result.coverage_report
    modules = sorted({_label(finding.module_name) for finding in findings})
    module = st.selectbox("Filter module", [_ALL, *modules], key=f"qa_coverage_module_{fingerprint[:12]}")
    module_value = None if module == _ALL else module
    screens = sorted({
        _label(finding.screen_name) for finding in findings
        if module_value is None or _label(finding.module_name) == module_value
    })
    category_options = [_ALL, *(status.value for status in _STATUS_ORDER)]
    filter_columns = st.columns(2)
    category = filter_columns[0].selectbox(
        "Filter coverage category", category_options, key=f"qa_coverage_category_{fingerprint[:12]}"
    )
    screen = filter_columns[1].selectbox(
        "Filter screen", [_ALL, *screens], key=f"qa_coverage_screen_{fingerprint[:12]}"
    )
    selected = filter_coverage_findings(
        findings,
        category=None if category == _ALL else category,
        module=module_value,
        screen=None if screen == _ALL else screen,
    )

    _render_status_summary(selected)
    _render_breakdown(selected)
    _render_findings(selected, fingerprint)


def _render_status_summary(findings: tuple[CoverageFinding, ...]) -> None:
    summary = coverage_summary(findings)
    counts = {row["Coverage status"]: row["Finding count"] for row in summary}
    render_metrics((
        ("Displayed findings", len(findings)),
        ("Covered", counts[CoverageStatus.COVERED.value]),
        ("Possibly Covered", counts[CoverageStatus.POSSIBLY_COVERED.value]),
        ("Not Evident", counts[CoverageStatus.NOT_EVIDENT.value]),
    ))
    left, right = st.columns((1, 2))
    with left:
        render_table(summary, empty_message="No coverage findings match the selected filters.")
    with right:
        if findings:
            chart = pd.DataFrame(
                {"Findings": [row["Finding count"] for row in summary]},
                index=[row["Coverage status"] for row in summary],
            )
            st.bar_chart(chart)
        else:
            st.info("Coverage chart will appear when matching findings are available.")
    st.caption(
        "Covered indicates matching source scenarios. Possibly Covered needs review. Not Evident is a potential gap, "
        "not proof that functionality is missing. Not Applicable is a rule classification; Needs Review signals uncertainty."
    )


def _render_breakdown(findings: tuple[CoverageFinding, ...]) -> None:
    st.subheader("Coverage by module and screen")
    render_table(
        coverage_breakdown(findings),
        empty_message="No module/screen coverage findings match the selected filters.",
    )


def _render_findings(findings: tuple[CoverageFinding, ...], fingerprint: str) -> None:
    st.subheader("Coverage findings")
    rows = [_finding_row(finding) for finding in findings]
    render_table(rows, empty_message="No coverage findings match the selected filters.")
    if not findings:
        return

    labels = [_finding_label(index, finding) for index, finding in enumerate(findings)]
    choice = st.selectbox(
        "Select a finding for evidence", labels,
        key=f"qa_coverage_finding_detail_{fingerprint[:12]}",
    )
    finding = findings[labels.index(choice)]
    with st.expander("Finding evidence and related source cases", expanded=True):
        st.markdown(f"**Supporting evidence:** {safe_display_text(finding.explanation)}")
        st.markdown(f"**Manual verification required:** {'Yes' if finding.manual_verification_required else 'No'}")
        references = finding.matching_test_case_references
        render_table([{
            "Source filename": reference.source_filename,
            "Worksheet": reference.worksheet_name,
            "Original Excel row": reference.original_row_number,
            "Test Case ID": reference.original_test_case_id or "",
            "Scenario / requirement": reference.original_scenario or "",
        } for reference in references], empty_message="No matching test case references were reported.")


def _finding_row(finding: CoverageFinding) -> dict[str, object]:
    references = finding.matching_test_case_references
    scenarios = tuple(dict.fromkeys(
        reference.original_scenario for reference in references if reference.original_scenario
    ))
    return {
        "Module": _label(finding.module_name),
        "Screen": _label(finding.screen_name),
        "Scenario / requirement": "; ".join(scenarios),
        "Coverage category": finding.coverage_category,
        "Status": finding.status.value,
        "Supporting evidence": finding.explanation,
        "Related test cases": "; ".join(_case_label(reference) for reference in references) or "None found",
        "Source filename(s)": "; ".join(dict.fromkeys(reference.source_filename for reference in references)),
        "Worksheet(s)": "; ".join(dict.fromkeys(reference.worksheet_name for reference in references)),
        "Original Excel row(s)": "; ".join(str(reference.original_row_number) for reference in references),
        "Manual verification required": finding.manual_verification_required,
    }


def _finding_label(index: int, finding: CoverageFinding) -> str:
    return f"{index + 1}. {_label(finding.module_name)} · {_label(finding.screen_name)} · {finding.coverage_category} · {finding.status.value}"


def _case_label(reference) -> str:
    case_id = f" · ID {reference.original_test_case_id}" if reference.original_test_case_id else ""
    return f"{reference.source_filename} · {reference.worksheet_name} · row {reference.original_row_number}{case_id}"


def _label(value: str | None) -> str:
    return value if value else _UNSPECIFIED
