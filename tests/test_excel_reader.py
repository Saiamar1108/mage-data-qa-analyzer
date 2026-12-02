"""Offline tests for supported source file parsing and traceability."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from src.qa_analyst.ingestion.excel_reader import ExcelReadError, read_source_file


def xlsx_bytes(sheets):
    workbook = Workbook()
    first = True
    for name, rows in sheets.items():
        worksheet = workbook.active if first else workbook.create_sheet()
        first = False
        worksheet.title = name
        for row in rows:
            worksheet.append(row)
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def test_reads_valid_xlsx_and_preserves_row_numbers_and_source_bytes(tmp_path):
    path = tmp_path / "cases.xlsx"
    original = xlsx_bytes({"Users": [["Test Scenarios", "Screen Name", "Priority"], ["Login", "User", "P"], [None, None, None], ["Logout", "User", "P2"]]})
    path.write_bytes(original)

    result = read_source_file(path)

    sheet = result.worksheets[0]
    assert result.source_filename == "cases.xlsx"
    assert sheet.name == "Users"
    assert sheet.header_row_number == 1
    assert sheet.source_row_numbers == (2, 4)
    assert sheet.empty_row_numbers == (3,)
    assert path.read_bytes() == original


def test_reads_entire_seekable_upload_and_restores_original_position():
    content = xlsx_bytes({"Cases": [["Scenario", "Screen", "Priority"], ["Login", "Users", "P1"]]})
    stream = BytesIO(content)
    stream.seek(len(content))

    result = read_source_file(stream, "upload.xlsx")

    assert result.worksheets[0].frame.iloc[0, 0] == "Login"
    assert stream.tell() == len(content)


def test_reads_all_worksheets_and_continues_after_invalid_sheet():
    source = xlsx_bytes({
        "Valid": [["Scenario", "Screen", "Priority"], ["Login", "Users", "P1"]],
        "Empty": [],
        "No header": [["alpha", "beta"], ["one", "two"]],
    })

    result = read_source_file(BytesIO(source), "multi.xlsx")

    assert [sheet.name for sheet in result.worksheets] == ["Valid", "Empty", "No header"]
    assert result.worksheets[0].available
    assert "empty" in result.worksheets[1].error.lower()
    assert "header" in result.worksheets[2].error.lower()


def test_empty_file_and_corrupted_workbook_have_clear_errors():
    with pytest.raises(ExcelReadError, match="empty"):
        read_source_file(BytesIO(b""), "empty.xlsx")
    with pytest.raises(ExcelReadError, match="Could not open XLSX"):
        read_source_file(BytesIO(b"not an xlsx"), "corrupt.xlsx")


def test_workbook_with_no_worksheets_has_clear_error(monkeypatch):
    from src.qa_analyst.ingestion import excel_reader

    class NoSheets:
        sheet_names = []

        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(excel_reader.pd, "ExcelFile", NoSheets)
    with pytest.raises(ExcelReadError, match="no worksheets"):
        read_source_file(BytesIO(b"non-empty"), "no-sheets.xlsx")


def test_rejects_unsupported_extension():
    with pytest.raises(ExcelReadError, match="Unsupported file extension"):
        read_source_file(BytesIO(b"data"), "cases.xlsm")


def test_reads_csv_and_handles_non_utf8_bytes():
    content = "Test Scenario,Screen Name,Priority\r\nCafé,Users,P1\r\n".encode("cp1252")

    result = read_source_file(BytesIO(content), "cases.csv")

    assert result.worksheets[0].name == "CSV"
    assert result.worksheets[0].frame.iloc[0, 0] == "Café"
    assert result.worksheets[0].source_row_numbers == (2,)


def test_duplicate_headers_are_made_unique_without_losing_original_names():
    result = read_source_file(
        BytesIO(xlsx_bytes({"Sheet": [["Test Scenario", "Test Scenario"], ["First", "Second"]]})),
        "dupes.xlsx",
    )

    sheet = result.worksheets[0]
    assert tuple(sheet.frame.columns) == ("Test Scenario", "Test Scenario__2")
    assert sheet.original_columns == ("Test Scenario", "Test Scenario")


def test_header_row_can_follow_title_rows():
    result = read_source_file(
        BytesIO(xlsx_bytes({"Sheet": [["Legacy test inventory"], [None], ["Scenario", "Screen", "Priority"], ["Login", "Users", "P1"]]})),
        "title.xlsx",
    )
    assert result.worksheets[0].header_row_number == 3
    assert result.worksheets[0].source_row_numbers == (4,)


def test_reports_source_filename_and_large_file_warning(monkeypatch):
    from src.qa_analyst.ingestion import excel_reader

    monkeypatch.setattr(excel_reader, "LARGE_FILE_WARNING_BYTES", 1)
    result = read_source_file(BytesIO(b"Scenario,Screen,Priority\nOne,Users,P1\n"), "large.csv")
    assert result.source_filename == "large.csv"
    assert "substantial memory" in result.warnings[0]


def test_missing_header_and_mixed_invalid_sheet_do_not_discard_valid_sheet():
    data = xlsx_bytes({
        "Valid": [["Test Scenario", "Screen", "Priority"], ["A", "Users", "P1"]],
        "Invalid": [["x", "y"], ["A", "B"]],
    })
    result = read_source_file(BytesIO(data), "mixed.xlsx")
    assert result.worksheets[0].available
    assert result.worksheets[1].error is not None


def test_xls_reader_works_with_calamine_engine():
    xlwt = pytest.importorskip("xlwt")
    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("Legacy")
    for row_index, row in enumerate((("Test Scenario", "Screen Name", "Priority"), ("Login", "Users", "P"))):
        for col_index, value in enumerate(row):
            sheet.write(row_index, col_index, value)
    stream = BytesIO()
    workbook.save(stream)

    result = read_source_file(BytesIO(stream.getvalue()), "legacy.xls")

    assert result.worksheets[0].name == "Legacy"
    assert result.worksheets[0].frame.iloc[0, 0] == "Login"


def test_handles_more_than_the_supplied_scenario_count():
    rows = [["Test Scenario", "Screen", "Priority"]]
    rows.extend([[f"Scenario {index}", "Users", "P1"] for index in range(1000)])
    result = read_source_file(BytesIO(xlsx_bytes({"Large": rows})), "large.xlsx")
    assert len(result.worksheets[0].frame) == 1000
    assert result.worksheets[0].source_row_numbers[-1] == 1001
