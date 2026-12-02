"""Thin upload adapter over the existing Excel reader and validator."""

from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from src.qa_analyst.ingestion.data_validator import (
    DataValidationResult,
    WorkbookPreview,
    build_preview,
    validate_workbook,
)
from src.qa_analyst.ingestion.excel_reader import ExcelReadError, read_source_file


SUPPORTED_UPLOAD_EXTENSIONS = frozenset({".xlsx", ".xls", ".csv"})


@dataclass(frozen=True)
class UploadValidationOutcome:
    """Read-only result used by the upload page and offline tests."""

    filename: str
    file_size_bytes: int
    worksheet_names: tuple[str, ...] = ()
    validation: DataValidationResult | None = None
    preview: WorkbookPreview | None = None
    warnings: tuple[str, ...] = ()
    error_code: str | None = None
    error_message: str | None = None

    @property
    def is_readable(self) -> bool:
        return self.validation is not None and self.preview is not None


def validate_uploaded_file(source: BinaryIO, filename: str) -> UploadValidationOutcome:
    """Validate a binary upload with the original filename and no disk writes."""
    file_size = _stream_size(source)
    extension = Path(filename).suffix.casefold()
    if extension not in SUPPORTED_UPLOAD_EXTENSIONS:
        return UploadValidationOutcome(
            filename=filename,
            file_size_bytes=file_size,
            error_code="unsupported_extension",
            error_message="Unsupported file type. Upload an .xlsx, .xls, or .csv file.",
        )
    if file_size == 0:
        return UploadValidationOutcome(
            filename=filename,
            file_size_bytes=0,
            error_code="empty_file",
            error_message="The uploaded file is empty.",
        )

    try:
        workbook = read_source_file(source, filename=filename)
        validation = validate_workbook(workbook)
        preview = build_preview(validation)
    except ExcelReadError as exc:
        # Do not echo parser exception details; some parsers include source data.
        detail = str(exc).casefold()
        if "empty" in detail:
            code, message = "empty_file", "The uploaded file is empty."
        else:
            code, message = "invalid_file", (
                "The file could not be read. Confirm it is a valid, unencrypted "
                "Excel workbook or CSV file."
            )
        return UploadValidationOutcome(filename, file_size, error_code=code, error_message=message)
    except Exception:
        # Keep untrusted parser/validation details and cell values out of the UI.
        return UploadValidationOutcome(
            filename, file_size, error_code="validation_error",
            error_message="The file could not be validated. Check its structure and try again.",
        )

    return UploadValidationOutcome(
        filename=filename,
        file_size_bytes=file_size,
        worksheet_names=tuple(sheet.name for sheet in workbook.worksheets),
        validation=validation,
        preview=preview,
        warnings=workbook.warnings,
    )


def _stream_size(source: BinaryIO) -> int:
    """Return a seekable stream's size while restoring its current position."""
    try:
        position = source.tell()
        source.seek(0, 2)
        size = source.tell()
        source.seek(position)
        return max(0, int(size))
    except (AttributeError, OSError, ValueError, TypeError):
        return 0
