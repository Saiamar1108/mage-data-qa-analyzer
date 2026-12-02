"""Streamlit shell and upload-page empty-state smoke tests."""

from pathlib import Path

from streamlit.testing.v1 import AppTest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_streamlit_app_starts_with_navigation_without_runtime_errors():
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py")).run()

    assert app.exception == []
    assert any(title.value == "QA Analysis Dashboard" for title in app.title)


def test_upload_page_shows_explicit_empty_state_and_validate_controls():
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.excel_upload_page import render_excel_upload\n"
        "render_excel_upload()"
    ).run()

    assert app.exception == []
    assert len(app.file_uploader) == 1
    assert [button.label for button in app.button] == [
        "Validate uploaded file", "Clear upload",
    ]
    assert any("No file has been validated" in (item.value or "") for item in app.info)
