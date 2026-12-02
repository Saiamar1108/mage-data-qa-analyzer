"""Traceable Excel export for imported cases, analysis, and reviewed proposals."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable, Iterator

from openpyxl import load_workbook

from src.qa_analyst.ai.review_store import ReviewEvent, ReviewStatus
from src.qa_analyst.analysis.results import AnalysisResult, CaseReference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.export import ExcelExportError, ExcelExportRequest, ExcelExportResult
from src.qa_analyst.models.imported_case import ImportedTestCase
from src.qa_analyst.models.review import ReviewCategory, ReviewSourceReference, UnifiedReviewItem
from src.qa_analyst.reporting.workbook_writer import WorkbookWriter


SUMMARY_HEADERS = ("Metric", "Value")
ORIGINAL_HEADERS = (
    "Source Filename", "Worksheet", "Excel Row Number", "Test Case ID", "Module",
    "Screen Name", "Test Scenario / Title", "Priority", "Test Steps", "Expected Result",
    "Validation Status", "Validation Issues", "Original Source Data (JSON)",
)
ANALYSIS_HEADERS = (
    "Finding Type", "Source Filename", "Worksheet", "Excel Row Number", "Test Case ID",
    "Screen", "Module", "Scenario", "Issue / Category", "Severity / Status",
    "Similarity Score", "Explanation", "Recommendation", "Manual Verification Required",
    "Related Source References (JSON)",
)
STANDARDIZED_HEADERS = (
    "Test Case ID", "Module", "Screen Name", "Title", "Preconditions", "Test Steps",
    "Expected Result", "Priority", "Source Filename", "Worksheet", "Excel Row Number",
    "Field Statuses (JSON)", "Modified Fields", "Changes (JSON)", "Original Values (JSON)",
    "Unknown Columns (JSON)", "Central Review Status",
)
SUGGESTION_HEADERS = (
    "Review Item ID", "Suggestion Category", "Source Filename", "Worksheet", "Excel Row Number",
    "Test Case ID", "Module", "Screen", "Suggestion Content (JSON)", "Reviewer",
    "Review Comment", "Created At", "Reviewed / Updated At",
)
HISTORY_HEADERS = (
    "Review Item ID", "Suggestion Category", "Event ID", "Action ID", "Event Type",
    "From Status", "To Status", "Reviewer", "Comment", "Reason", "Timestamp",
    "Source References (JSON)",
)
TRACE_HEADERS = (
    "Source Filename", "Worksheet", "Excel Row Number", "Test Case ID", "Scenario",
    "Module", "Screen", "Loaded Source Record", "Analysis Finding Types",
    "Review Item IDs", "Review Categories", "Review Statuses",
)

_APPROVED_CATEGORIES = (
    (ReviewCategory.IMPROVEMENT, "Approved Improvements"),
    (ReviewCategory.REWRITE, "Approved Rewrites"),
    (ReviewCategory.MISSING_SCENARIO, "Approved New Scenarios"),
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _source_key(ref: CaseReference | ReviewSourceReference) -> tuple[str, str, int]:
    return ref.source_filename, ref.worksheet_name, ref.original_row_number


def _review_source_dict(ref: ReviewSourceReference) -> dict[str, Any]:
    return {
        "source_filename": ref.source_filename,
        "worksheet_name": ref.worksheet_name,
        "original_row_number": ref.original_row_number,
        "original_test_case_id": ref.original_test_case_id,
        "original_scenario": ref.original_scenario,
    }


def _reference_dict(ref: CaseReference) -> dict[str, Any]:
    return {
        "source_filename": ref.source_filename,
        "worksheet_name": ref.worksheet_name,
        "original_row_number": ref.original_row_number,
        "original_test_case_id": ref.original_test_case_id,
        "original_scenario": ref.original_scenario,
    }


def _case_sort(case: ImportedTestCase) -> tuple[str, str, str, str, int]:
    return (case.module or "", case.screen_name or "", case.source_filename,
            case.worksheet_name, case.source_row_number)


def _item_sort(item: UnifiedReviewItem) -> tuple[str, str, str, int, str]:
    first = item.source_references[0] if item.source_references else None
    return (item.module_name or "", item.screen_name or "",
            first.source_filename if first else "", first.original_row_number if first else 0,
            item.review_item_id)


def _write_originals(writer: WorkbookWriter, cases: tuple[ImportedTestCase, ...]) -> int:
    raw_headers: list[str] = []
    for case in cases:
        for name in case.original_data:
            label = f"Original: {name}"
            if label not in raw_headers:
                raw_headers.append(label)
    headers = ORIGINAL_HEADERS + tuple(raw_headers)

    def rows() -> Iterator[tuple[Any, ...]]:
        for case in sorted(cases, key=_case_sort):
            base = (
                case.source_filename, case.worksheet_name, case.source_row_number,
                case.test_case_id, case.module, case.screen_name, case.test_scenario,
                case.priority, case.test_steps, case.expected_result,
                case.validation_status.value, _json(case.validation_issues), _json(case.original_data),
            )
            yield base + tuple(case.original_data.get(label.removeprefix("Original: ")) for label in raw_headers)

    _, count = writer.write_sheet("Original Test Cases", headers, rows())
    return count


def _analysis_rows(
    analysis: AnalysisResult | None,
    cases: tuple[ImportedTestCase, ...],
) -> Iterator[tuple[Any, ...]]:
    if analysis is None:
        return
    case_lookup = {
        (case.source_filename, case.worksheet_name, case.source_row_number): case
        for case in cases
    }
    for finding in analysis.incomplete_case_report:
        ref = finding.test_case_reference
        source_case = case_lookup.get(_source_key(ref))
        yield ("Incomplete Case", ref.source_filename, ref.worksheet_name, ref.original_row_number,
               ref.original_test_case_id, finding.screen_name,
               source_case.module if source_case else None, finding.scenario, finding.issue,
               finding.severity.value, None, finding.reason, None, None, _json([_reference_dict(ref)]))
    for finding in analysis.duplicate_report:
        first, second = finding.first_test_case_reference, finding.second_test_case_reference
        source_case = case_lookup.get(_source_key(first))
        yield ("Potential Duplicate", first.source_filename, first.worksheet_name, first.original_row_number,
               first.original_test_case_id, finding.screen_names[0],
               source_case.module if source_case else None, first.original_scenario,
               finding.match_category.value, finding.review_status, finding.similarity_score,
               finding.explanation, finding.review_recommendation, None,
               _json([_reference_dict(first), _reference_dict(second)]))
    for finding in analysis.coverage_report:
        refs = finding.matching_test_case_references
        first = refs[0] if refs else None
        yield ("Coverage", first.source_filename if first else None,
               first.worksheet_name if first else None, first.original_row_number if first else None,
               first.original_test_case_id if first else None, finding.screen_name, finding.module_name,
               first.original_scenario if first else None, finding.coverage_category, finding.status.value,
               None, finding.explanation, None, finding.manual_verification_required,
               _json([_reference_dict(ref) for ref in refs]))


def _standardized_rows(items: Iterable[UnifiedReviewItem]) -> Iterator[tuple[Any, ...]]:
    for item in sorted(items, key=_item_sort):
        if item.category is not ReviewCategory.STANDARDIZED_CASE:
            continue
        content = item.content
        yield (
            content.get("test_case_id"), content.get("module"), content.get("screen_name"),
            content.get("title"), content.get("preconditions"), content.get("test_steps"),
            content.get("expected_result"), content.get("priority"), content.get("source_filename"),
            content.get("worksheet_name"), content.get("excel_row_number"),
            _json(content.get("field_statuses", ())), _json(content.get("modified_fields", ())),
            _json(content.get("changes", ())), _json(content.get("original_values", {})),
            _json(content.get("unknown_columns", {})), item.status.value,
        )


def _suggestion_rows(items: Iterable[UnifiedReviewItem], category: ReviewCategory) -> Iterator[tuple[Any, ...]]:
    for item in sorted(items, key=_item_sort):
        if item.category is not category or item.status is not ReviewStatus.APPROVED:
            continue
        ref = item.source_references[0] if item.source_references else None
        content = item.content
        yield (
            item.review_item_id, item.category.value,
            ref.source_filename if ref else None, ref.worksheet_name if ref else None,
            ref.original_row_number if ref else None,
            ref.original_test_case_id if ref else content.get("test_case_id"),
            item.module_name, item.screen_name, item.content_json, item.reviewer, item.comment,
            item.created_at, item.updated_at,
        )


def _history_rows(items: tuple[UnifiedReviewItem, ...], service: ReviewQueueService) -> Iterator[tuple[Any, ...]]:
    events: list[tuple[UnifiedReviewItem, ReviewEvent]] = []
    for item in items:
        events.extend((item, event) for event in service.events(item.review_item_id))
    for item, event in sorted(events, key=lambda pair: (pair[1].created_at, pair[1].event_id)):
        yield (
            item.review_item_id, item.category.value, event.event_id, event.action_id,
            event.event_type, event.from_status.value if event.from_status else None,
            event.to_status.value if event.to_status else None, event.reviewer, event.comment,
            event.reason, event.created_at, _json([_review_source_dict(ref) for ref in item.source_references]),
        )


def _trace_rows(
    cases: tuple[ImportedTestCase, ...], items: tuple[UnifiedReviewItem, ...], analysis: AnalysisResult | None,
) -> Iterator[tuple[Any, ...]]:
    source_map: dict[tuple[str, str, int], list[ImportedTestCase]] = defaultdict(list)
    links: dict[tuple[str, str, int], dict[str, set[str]]] = defaultdict(
        lambda: {"finding_types": set(), "review_ids": set(), "categories": set(), "statuses": set()}
    )
    for case in cases:
        source_map[(case.source_filename, case.worksheet_name, case.source_row_number)].append(case)
    if analysis:
        for finding in analysis.incomplete_case_report:
            links[_source_key(finding.test_case_reference)]["finding_types"].add("Incomplete Case")
        for finding in analysis.duplicate_report:
            links[_source_key(finding.first_test_case_reference)]["finding_types"].add("Potential Duplicate")
            links[_source_key(finding.second_test_case_reference)]["finding_types"].add("Potential Duplicate")
        for finding in analysis.coverage_report:
            for ref in finding.matching_test_case_references:
                links[_source_key(ref)]["finding_types"].add("Coverage")
    for item in items:
        for ref in item.source_references:
            related = links[ref.key]
            related["review_ids"].add(item.review_item_id)
            related["categories"].add(item.category.value)
            related["statuses"].add(item.status.value)
    keys = set(source_map) | set(links)
    for key in sorted(keys):
        records = source_map.get(key, ())
        info = links.get(key, {"finding_types": set(), "review_ids": set(), "categories": set(), "statuses": set()})
        if records:
            for case in records:
                yield (
                    case.source_filename, case.worksheet_name, case.source_row_number, case.test_case_id,
                    case.test_scenario, case.module, case.screen_name, "Yes",
                    "; ".join(sorted(info["finding_types"])), "; ".join(sorted(info["review_ids"])),
                    "; ".join(sorted(info["categories"])), "; ".join(sorted(info["statuses"])),
                )
        else:
            yield (key[0], key[1], key[2], None, None, None, None, "No",
                   "; ".join(sorted(info["finding_types"])), "; ".join(sorted(info["review_ids"])),
                   "; ".join(sorted(info["categories"])), "; ".join(sorted(info["statuses"])))


def _summary_rows(
    cases: tuple[ImportedTestCase, ...], items: tuple[UnifiedReviewItem, ...],
    analysis: AnalysisResult | None, generated_at: str,
) -> Iterator[tuple[str, Any]]:
    yield ("Generated At (UTC)", generated_at)
    yield ("Imported Source Test Cases", len(cases))
    yield ("Distinct Modules", len({case.module for case in cases if case.module}))
    yield ("Distinct Screens", len({(case.module, case.screen_name) for case in cases if case.screen_name}))
    yield ("Analysis Included", "Yes" if analysis is not None else "No")
    if analysis is not None:
        yield ("Incomplete Case Findings", len(analysis.incomplete_case_report))
        yield ("Potential Duplicate Findings", len(analysis.duplicate_report))
        yield ("Coverage Findings", len(analysis.coverage_report))
    yield ("Central Review Items", len(items))
    for status in ReviewStatus:
        yield (f"Review Items — {status.value}", sum(item.status is status for item in items))
    for category, title in _APPROVED_CATEGORIES:
        yield (f"{title} Exported", sum(item.category is category and item.status is ReviewStatus.APPROVED for item in items))
    yield ("Standardized Cases in Review Queue", sum(item.category is ReviewCategory.STANDARDIZED_CASE for item in items))


def _validate_output_path(request: ExcelExportRequest, cases: tuple[ImportedTestCase, ...]) -> Path:
    destination = Path(request.output_path).expanduser().absolute()
    if destination.suffix.casefold() != ".xlsx":
        raise ExcelExportError("The output path must use the .xlsx extension.")
    if not destination.parent.is_dir():
        raise ExcelExportError("The output directory must already exist; choose an explicit existing directory.")
    source_names = {Path(case.source_filename).name.casefold() for case in cases if case.source_filename}
    source_names.update(Path(path).name.casefold() for path in request.source_workbook_paths)
    if destination.name.casefold() in source_names:
        raise ExcelExportError("Output filename matches a source workbook filename; choose a different report name.")
    resolved = destination.resolve(strict=False)
    for source_path in request.source_workbook_paths:
        if resolved == Path(source_path).expanduser().resolve(strict=False):
            raise ExcelExportError("The source workbook cannot be used as the export destination.")
    if destination.exists() and not request.overwrite:
        raise ExcelExportError("Output already exists; set overwrite=True to replace this non-source report.")
    return destination


def _verify_workbook(path: Path, expected_sheets: tuple[str, ...]) -> None:
    try:
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            if tuple(workbook.sheetnames) != expected_sheets:
                raise ExcelExportError("The generated workbook did not contain the expected worksheets.")
            for worksheet in workbook.worksheets:
                first_row = next(worksheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
                if not first_row or not any(value is not None for value in first_row):
                    raise ExcelExportError(f"Generated worksheet '{worksheet.title}' is missing its header row.")
        finally:
            workbook.close()
    except ExcelExportError:
        raise
    except Exception as exc:
        raise ExcelExportError("The generated workbook could not be reopened for validation.") from exc


def export_excel(request: ExcelExportRequest) -> ExcelExportResult:
    """Write a new traceable workbook and include suggestions only when approved.

    Source records and the review database are read-only inputs. Existing output
    is refused unless the caller explicitly opts to replace a non-source file.
    """
    if not isinstance(request, ExcelExportRequest):
        raise TypeError("request must be an ExcelExportRequest")
    cases = tuple(request.imported_cases or ())
    if request.imported_cases is None and request.analysis is not None:
        unique: dict[tuple[str, str, int], ImportedTestCase] = {}
        for screen in request.analysis.screen_analyses:
            for case in screen.test_cases:
                unique.setdefault((case.source_filename, case.worksheet_name, case.source_row_number), case)
        cases = tuple(unique.values())
    destination = _validate_output_path(request, cases)
    items = tuple(sorted(request.review_service.list_queue(), key=_item_sort))
    generated_at = datetime.now(timezone.utc).isoformat()
    writer = WorkbookWriter()
    counts: list[tuple[str, int]] = []
    counts.append(writer.write_sheet("Executive Summary", SUMMARY_HEADERS,
                                    _summary_rows(cases, items, request.analysis, generated_at)))
    original_count = _write_originals(writer, cases)
    counts.append(("Original Test Cases", original_count))
    counts.append(writer.write_sheet("Analysis Findings", ANALYSIS_HEADERS,
                                    _analysis_rows(request.analysis, cases)))
    standardized_count = sum(1 for item in items if item.category is ReviewCategory.STANDARDIZED_CASE)
    counts.append(writer.write_sheet("Standardised Cases", STANDARDIZED_HEADERS, _standardized_rows(items)))
    if counts[-1][1] != standardized_count:
        raise ExcelExportError("Standardized review queue could not be exported consistently.")
    for category, title in _APPROVED_CATEGORIES:
        count = sum(1 for item in items if item.category is category and item.status is ReviewStatus.APPROVED)
        counts.append(writer.write_sheet(title, SUGGESTION_HEADERS, _suggestion_rows(items, category)))
        if counts[-1][1] != count:
            raise ExcelExportError(f"Approved item count changed while exporting '{title}'.")
    counts.append(writer.write_sheet("Review History", HISTORY_HEADERS,
                                    _history_rows(items, request.review_service)))
    counts.append(writer.write_sheet("Source Traceability", TRACE_HEADERS,
                                    _trace_rows(cases, items, request.analysis)))
    expected_sheets = tuple(title for title, _ in counts)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".qa-export-", suffix=".xlsx", dir=destination.parent, delete=False) as temp:
            temp_path = Path(temp.name)
        writer.save(str(temp_path))
        _verify_workbook(temp_path, expected_sheets)
        if request.overwrite:
            os.replace(temp_path, destination)
        else:
            # Hard-link publication is atomic and will fail instead of clobbering
            # a file created after the initial existence check.
            os.link(temp_path, destination)
            temp_path.unlink()
        temp_path = None
    except ExcelExportError:
        raise
    except FileExistsError as exc:
        raise ExcelExportError("Output appeared during export; refusing to overwrite it.") from exc
    except OSError as exc:
        raise ExcelExportError("Could not safely publish the workbook at the requested output path.") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    warnings = []
    if writer.formula_like_values:
        warnings.append(f"{writer.formula_like_values} formula-like text values were exported as literal text.")
    if writer.invalid_xml_values:
        warnings.append(f"{writer.invalid_xml_values} invalid XML control characters were removed from text values.")
    return ExcelExportResult(destination, generated_at, tuple(counts), tuple(warnings))


__all__ = ["export_excel"]
