"""OpenPyXL-only workbook formatting, streaming, and cell safety utilities."""

from collections.abc import Iterable, Sequence
from datetime import date, datetime
from enum import Enum
import json
import math
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.qa_analyst.models.export import ExcelExportError


MAX_EXCEL_ROWS = 1_048_576
MAX_EXCEL_COLUMNS = 16_384
_INVALID_TITLE_CHARS = re.compile(r"[\[\]:*?/\\]")
_INVALID_XML_CHARS = re.compile("[\\x00-\\x08\\x0B\\x0C\\x0E-\\x1F\\uFFFE\\uFFFF]")
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def sanitize_worksheet_title(title: str, existing_titles: Iterable[str] = ()) -> str:
    """Return a unique, Excel-safe worksheet title of at most 31 characters."""
    base = _INVALID_TITLE_CHARS.sub("_", str(title)).strip().strip("'") or "Sheet"
    base = base[:31]
    existing = {name.casefold() for name in existing_titles}
    if base.casefold() not in existing:
        return base
    suffix_number = 2
    while True:
        suffix = f" ({suffix_number})"
        candidate = f"{base[:31 - len(suffix)]}{suffix}"
        if candidate.casefold() not in existing:
            return candidate
        suffix_number += 1


def _plain_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, (str, int, float)) or value is None:
        return value if not isinstance(value, float) or math.isfinite(value) else None
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=isinstance(value, dict))
    if hasattr(value, "item"):
        try:
            return _plain_value(value.item())
        except (TypeError, ValueError):
            pass
    return str(value)


class WorkbookWriter:
    """Stream styled records into a new workbook without accumulating worksheet rows."""

    def __init__(self) -> None:
        self.workbook = Workbook(write_only=True)
        self.workbook.properties.creator = "Mage Data QA Test Case Analyst"
        self.workbook.properties.title = "QA Test Case Analysis and Review"
        self._titles: list[str] = []
        self.formula_like_values = 0
        self.invalid_xml_values = 0

    def _cell(self, worksheet, value: Any, *, header: bool = False, striped: bool = False):
        normalized = _plain_value(value)
        if isinstance(normalized, str):
            sanitized = _INVALID_XML_CHARS.sub("", normalized)
            if sanitized != normalized:
                self.invalid_xml_values += 1
            normalized = sanitized
            if normalized.lstrip().startswith(_FORMULA_PREFIXES):
                self.formula_like_values += 1
        cell = WriteOnlyCell(worksheet, value=normalized)
        if isinstance(normalized, str):
            # Explicit string typing prevents formula-like source text from
            # being serialized as an executable worksheet formula.
            cell.data_type = "s"
        if header:
            cell.font = Font(name="Aptos", size=10, bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(bottom=Side(style="medium", color="17365D"))
        else:
            cell.font = Font(name="Aptos", size=10, color="202124")
            if striped:
                cell.fill = PatternFill("solid", fgColor="F2F6FA")
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        return cell

    def write_sheet(
        self,
        title: str,
        headers: Sequence[str],
        rows: Iterable[Sequence[Any]],
    ) -> tuple[str, int]:
        """Write one headered sheet; return its final safe title and row count."""
        if not headers:
            raise ExcelExportError("Every export worksheet must define at least one column.")
        if len(headers) > MAX_EXCEL_COLUMNS:
            raise ExcelExportError("A worksheet exceeds Excel's maximum column count.")
        safe_title = sanitize_worksheet_title(title, self._titles)
        self._titles.append(safe_title)
        worksheet = self.workbook.create_sheet(safe_title)
        worksheet.sheet_view.showGridLines = False
        worksheet.freeze_panes = "A2"
        width_lengths = [min(max(len(str(header)), 12), 60) for header in headers]
        worksheet.append([self._cell(worksheet, header, header=True) for header in headers])
        count = 0
        for values in rows:
            if len(values) != len(headers):
                raise ExcelExportError(f"A row for '{safe_title}' has {len(values)} values; expected {len(headers)}.")
            if count + 2 > MAX_EXCEL_ROWS:
                raise ExcelExportError(f"Worksheet '{safe_title}' exceeds Excel's maximum row count.")
            count += 1
            cells = []
            for index, value in enumerate(values):
                plain = _plain_value(value)
                display = str(plain) if plain is not None else ""
                width_lengths[index] = min(max(width_lengths[index], min(max((len(line) for line in display.splitlines()), default=0), 60) + 2), 62)
                cells.append(self._cell(worksheet, value, striped=count % 2 == 0))
            worksheet.append(cells)
        for index, width in enumerate(width_lengths, start=1):
            worksheet.column_dimensions[get_column_letter(index)].width = width
        worksheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(count + 1, 1)}"
        worksheet.sheet_properties.pageSetUpPr.fitToPage = True
        worksheet.page_setup.fitToWidth = 1
        worksheet.page_setup.fitToHeight = 0
        return safe_title, count

    def save(self, path: str) -> None:
        if not self._titles:
            raise ExcelExportError("Cannot write a workbook without worksheets.")
        self.workbook.save(path)
