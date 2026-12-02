"""Single-page workspace shell and accessible-theme smoke tests."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.qa_analyst.ui.navigation import _THEME_CSS
from src.qa_analyst.ui.workspace_page import render_workspace_page


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_streamlit_app_starts_with_single_page_upload_workspace():
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py")).run()

    assert app.exception == []
    assert any(title.value == "AI QA Test Case Analyst" for title in app.title)
    assert any(item.label == "Choose an Excel or CSV file" for item in app.file_uploader)
    assert any(item.label == "Validate uploaded file" for item in app.button)
    assert any(item.label == "Clear upload" for item in app.button)
    assert not app.radio
    assert len(app._registered_pages) == 1


def test_workspace_has_one_upload_area_and_no_wizard_controls():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
        "render_workspace_page()"
    ).run()

    assert app.exception == []
    assert len(app.file_uploader) == 1
    assert not app.radio
    assert not app.selectbox
    assert any("Complete organisation and central review" in (item.value or "") for item in app.info)


def test_single_page_sections_use_plain_workflow_language():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
        "render_workspace_page()"
    ).run()

    text = " ".join(item.value for item in app.header)
    assert "Upload Excel" in text
    assert "Organise Test Cases" in text
    assert not any("stage" in (item.label or "").casefold() for item in app.radio)


def test_theme_defines_accessible_navy_white_and_alert_colours():
    assert "--qa-navy: #102a43" in _THEME_CSS
    assert "--qa-canvas: #f4f7fa" in _THEME_CSS
    assert "--qa-info-bg: #e7f0ff" in _THEME_CSS
    assert "--qa-warning-bg: #fff1cc" in _THEME_CSS
    assert "--qa-error-bg: #fde8e7" in _THEME_CSS
    assert "--qa-success-bg: #e5f4ea" in _THEME_CSS
