"""Read Excel and CSV sources without changing their original contents."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import openpyxl
import pandas as pd

from src.qa_analyst.ingestion.column_detector import canonical_header_matches


SUPPORTED_EXTENSIONS = {".xlsx", ".xls", ".csv"}
LARGE_FILE_WARNING_BYTES = 100 * 1024 * 1024
MAX_HEADER_SEARCH_ROWS = 30


class ExcelReadError(ValueError):
    """Raised when the source cannot be read as a supported workbook."""


@dataclass(frozen=True)
class WorksheetData:
    """Parsed source rows and traceability metadata for one worksheet."""

    name: str
    frame: pd.DataFrame | None
    source_row_numbers: tuple[int, ...]
    header_row_number: int | None
    original_columns: tuple[str, ...]
    empty_row_numbers: tuple[int, ...]
    error: str | None = None
    # (Excel row, column label) cells whose value came from a vertical merge.
    merged_cell_fills: tuple[tuple[int, str], ...] = ()

    @property
    def available(self) -> bool:
        return self.frame is not None and self.error is None


@dataclass(frozen=True)
class WorkbookData:
    """All worksheet results, including recoverable worksheet errors."""

    source_filename: str
    worksheets: tuple[WorksheetData, ...]
    warnings: tuple[str, ...] = ()


def _source_name(source: str | Path | BinaryIO, filename: str | None) -> str:
    if filename:
        return Path(filename).name
    if isinstance(source, (str, Path)):
        return Path(source).name
    return Path(getattr(source, "name", "upload.xlsx")).name


def _read_source_bytes(source: str | Path | BinaryIO) -> bytes:
    if isinstance(source, (str, Path)):
        try:
            return Path(source).read_bytes()
        except OSError as exc:
            raise ExcelReadError(f"Could not read source file: {exc}") from exc

    try:
        old_position = source.tell()
    except (AttributeError, OSError):
        old_position = None
    try:
        if old_position is not None:
            source.seek(0)
        data = source.read()
    except (OSError, ValueError) as exc:
        raise ExcelReadError(f"Could not read uploaded file: {exc}") from exc
    finally:
        if old_position is not None:
            try:
                source.seek(old_position)
            except (AttributeError, OSError, ValueError):
                pass

    if isinstance(data, str):
        return data.encode("utf-8")
    if not isinstance(data, bytes):
        raise ExcelReadError("Uploaded source must provide bytes.")
    return data


def _cell_is_blank(value: object) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and not value.strip()


def _find_header_row(raw: pd.DataFrame) -> int | None:
    best_row: int | None = None
    best_score = 0
    search_end = min(len(raw), MAX_HEADER_SEARCH_ROWS)
    for row_index in range(search_end):
        values = [value for value in raw.iloc[row_index].tolist() if not _cell_is_blank(value)]
        score = sum(bool(canonical_header_matches(str(value))) for value in values)
        if score > best_score:
            best_row, best_score = row_index, score
    return best_row


def _safe_column_names(values: list[object]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    original: list[str] = []
    safe: list[str] = []
    seen: dict[str, int] = {}
    used_safe_names: set[str] = set()
    for index, value in enumerate(values):
        label = "" if _cell_is_blank(value) else str(value).strip()
        if not label:
            label = f"Unnamed: {index}"
        original.append(label)
        key = label.casefold()
        seen[key] = seen.get(key, 0) + 1
        candidate = label if seen[key] == 1 else f"{label}__{seen[key]}"
        suffix = 2
        while candidate.casefold() in used_safe_names:
            candidate = f"{label}__{suffix}"
            suffix += 1
        safe.append(candidate)
        used_safe_names.add(candidate.casefold())
    return tuple(original), tuple(safe)


MergedRange = tuple[int, int, int, int]  # 1-based min_row, min_col, max_row, max_col


def _merged_ranges(content: bytes) -> dict[str, tuple[MergedRange, ...]]:
    """Read merged-cell ranges per worksheet; failures simply disable filling."""
    if len(content) > LARGE_FILE_WARNING_BYTES:
        return {}
    try:
        workbook = openpyxl.load_workbook(BytesIO(content), data_only=True)
    except Exception:
        return {}
    try:
        return {
            sheet.title: tuple(
                (item.min_row, item.min_col, item.max_row, item.max_col)
                for item in sheet.merged_cells.ranges
            )
            for sheet in workbook.worksheets
        }
    finally:
        workbook.close()


def _fill_merged_cells(
    raw: pd.DataFrame, header_index: int, merges: tuple[MergedRange, ...],
) -> list[tuple[int, int]]:
    """Copy a merged range's value into data rows it visually covers.

    Only rows below the header that contain at least one value of their own are
    filled, so blank spacer rows inside a merge stay empty and are not turned
    into invented records. Returns the filled (row index, column index) cells.
    """
    covered: dict[tuple[int, int], object] = {}
    for min_row, min_col, max_row, max_col in merges:
        top, left = min_row - 1, min_col - 1
        if top <= header_index or top >= len(raw) or left >= raw.shape[1]:
            continue
        value = raw.iat[top, left]
        if _cell_is_blank(value):
            continue
        for row in range(top, min(max_row, len(raw))):
            for column in range(left, min(max_col, raw.shape[1])):
                if (row, column) != (top, left):
                    covered[(row, column)] = value
    rows_with_own_values = {
        row for row in {cell[0] for cell in covered}
        if any(
            (row, column) not in covered and not _cell_is_blank(raw.iat[row, column])
            for column in range(raw.shape[1])
        )
    }
    filled: list[tuple[int, int]] = []
    for (row, column), value in sorted(covered.items()):
        if row in rows_with_own_values and _cell_is_blank(raw.iat[row, column]):
            raw.iat[row, column] = value
            filled.append((row, column))
    return filled


def _parse_sheet(name: str, raw: pd.DataFrame, merges: tuple[MergedRange, ...] = ()) -> WorksheetData:
    if raw.empty or not any(not _cell_is_blank(v) for v in raw.to_numpy().ravel()):
        return WorksheetData(name, None, (), None, (), (), "Worksheet is empty.")

    header_index = _find_header_row(raw)
    if header_index is None:
        return WorksheetData(name, None, (), None, (), (), "No recognizable header row was found in the first 30 rows.")

    original_columns, safe_columns = _safe_column_names(raw.iloc[header_index].tolist())
    raw = raw.copy()
    filled_cells = _fill_merged_cells(raw, header_index, merges)
    rows = raw.iloc[header_index + 1 :].copy()
    rows.columns = list(safe_columns)
    keep_indices: list[int] = []
    empty_rows: list[int] = []
    for row_index, values in zip(rows.index.tolist(), rows.to_numpy().tolist()):
        source_row_number = int(row_index) + 1
        if all(_cell_is_blank(value) for value in values):
            empty_rows.append(source_row_number)
        else:
            keep_indices.append(row_index)

    data = rows.loc[keep_indices].reset_index(drop=True)
    source_rows = tuple(int(index) + 1 for index in keep_indices)
    return WorksheetData(
        name=name,
        frame=data,
        source_row_numbers=source_rows,
        header_row_number=header_index + 1,
        original_columns=original_columns,
        empty_row_numbers=tuple(empty_rows),
        merged_cell_fills=tuple((row + 1, original_columns[column]) for row, column in filled_cells),
    )


def _read_csv(content: bytes) -> pd.DataFrame:
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return pd.read_csv(
                BytesIO(content),
                header=None,
                dtype=object,
                sep=None,
                engine="python",
                encoding=encoding,
                skip_blank_lines=False,
            )
        except UnicodeDecodeError as exc:
            last_error = exc
        except pd.errors.EmptyDataError as exc:
            raise ExcelReadError("CSV file is empty.") from exc
        except (pd.errors.ParserError, ValueError) as exc:
            raise ExcelReadError(f"Could not parse CSV file: {exc}") from exc
    raise ExcelReadError("CSV encoding is not supported.") from last_error


def read_source_file(source: str | Path | BinaryIO, filename: str | None = None) -> WorkbookData:
    """Read a supported source and retain each worksheet's original row numbers.

    Excel worksheets with errors are returned with an error field so valid sheets
    in the same workbook remain available to downstream processing.
    """
    source_filename = _source_name(source, filename)
    extension = Path(source_filename).suffix.casefold()
    if extension not in SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ExcelReadError(f"Unsupported file extension '{extension or '(none)'}'. Supported formats: {allowed}.")

    content = _read_source_bytes(source)
    if not content:
        raise ExcelReadError("Source file is empty.")

    warnings: list[str] = []
    if len(content) > LARGE_FILE_WARNING_BYTES:
        warnings.append("Source exceeds 100 MiB; workbook parsing may require substantial memory.")

    if extension == ".csv":
        raw = _read_csv(content)
        sheets = (_parse_sheet("CSV", raw),)
    else:
        try:
            engine = "calamine" if extension == ".xls" else "openpyxl"
            merges = _merged_ranges(content) if extension == ".xlsx" else {}
            with pd.ExcelFile(BytesIO(content), engine=engine) as workbook:
                if not workbook.sheet_names:
                    raise ExcelReadError("Workbook contains no worksheets.")
                sheets_list: list[WorksheetData] = []
                for sheet_name in workbook.sheet_names:
                    try:
                        raw = pd.read_excel(workbook, sheet_name=sheet_name, header=None, dtype=object)
                        sheets_list.append(_parse_sheet(sheet_name, raw, merges.get(sheet_name, ())))
                    except Exception as exc:  # keep processing other worksheets
                        sheets_list.append(WorksheetData(sheet_name, None, (), None, (), (), f"Could not read worksheet: {exc}"))
                sheets = tuple(sheets_list)
        except ExcelReadError:
            raise
        except Exception as exc:
            raise ExcelReadError(f"Could not open {extension[1:].upper()} workbook: {exc}") from exc

    for sheet in sheets:
        if sheet.merged_cell_fills:
            warnings.append(
                f"Worksheet '{sheet.name}': {len(sheet.merged_cell_fills)} blank cell(s) inside merged ranges "
                "took the merged value shown in Excel. Spacer rows with no values of their own were left empty."
            )
    return WorkbookData(source_filename=source_filename, worksheets=sheets, warnings=tuple(warnings))
