"""Shared text normalization and source-traceability helpers."""

from collections.abc import Mapping
from functools import lru_cache
import re
import unicodedata
from typing import Any

from src.qa_analyst.ingestion.column_detector import detect_columns
from src.qa_analyst.models.imported_case import ImportedTestCase
from src.qa_analyst.analysis.results import CaseReference


def normalize_group_label(value: str | None) -> str:
    """Normalize only whitespace and casing; preserve distinct wording."""
    return " ".join((value or "").split()).casefold()


def normalize_scenario_text(value: str | None) -> str:
    """Normalize casing, Unicode form, whitespace, and punctuation."""
    text = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in text).split())


def source_field_value(case: ImportedTestCase, canonical_field: str) -> Any:
    """Read the original cell for a canonical field when its source header exists."""
    if not case.original_data:
        return getattr(case, canonical_field, None)
    imported = getattr(case, canonical_field, None)
    source_column = source_columns(case).get(canonical_field)
    if source_column is None:
        return imported
    original = case.original_data.get(source_column)
    # Header auto-detection ignores manual column choices; only trust the
    # re-detected column when it agrees with the value actually imported.
    if imported is not None and (original is None or str(original).strip() != str(imported).strip()):
        return imported
    return original


def original_field_text(case: ImportedTestCase, canonical_field: str) -> str | None:
    """Return a source cell as text, retaining its original spacing when present."""
    value = source_field_value(case, canonical_field)
    if value is None or not str(value).strip():
        value = getattr(case, canonical_field, None)
    return str(value) if value is not None and str(value).strip() else None


def case_reference(case: ImportedTestCase) -> CaseReference:
    """Build a stable reference using the source row and original cell text."""
    scenario = original_field_text(case, "test_scenario")
    raw_id = source_field_value(case, "test_case_id")
    test_case_id = str(raw_id) if raw_id is not None and str(raw_id).strip() else case.test_case_id
    return CaseReference(
        source_filename=case.source_filename,
        worksheet_name=case.worksheet_name,
        original_row_number=case.source_row_number,
        original_test_case_id=test_case_id,
        original_scenario=scenario,
    )


def source_columns(case: ImportedTestCase) -> Mapping[str, str]:
    """Return detected canonical-to-source column names for one imported row."""
    if not case.original_data:
        return {}
    return dict(_cached_source_columns(tuple(case.original_data.keys())))


@lru_cache(maxsize=512)
def _cached_source_columns(headers: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    return tuple(detect_columns(headers).mapping.items())
