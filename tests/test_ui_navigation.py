"""Streamlit shell and upload-page empty-state smoke tests."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.qa_analyst.ui.navigation import _THEME_CSS
from src.qa_analyst.ui.pages import PAGES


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


def test_theme_defines_high_contrast_sidebar_navigation_and_active_state():
    assert "--qa-navy: #102a43" in _THEME_CSS
    assert '[data-testid="stSidebarNavLink"]' in _THEME_CSS
    assert '[aria-current="page"]' in _THEME_CSS
    assert ":focus-visible" in _THEME_CSS
    assert "color: #ffffff !important" in _THEME_CSS
    assert "--qa-muted: #4b6075" in _THEME_CSS


@pytest.mark.parametrize("page_index", (2, 3, 9), ids=("test-case-analysis", "duplicate-detection", "settings"))
def test_placeholder_navigation_pages_render_without_runtime_errors(page_index):
    app = AppTest.from_string(
        "from src.qa_analyst.ui.pages import PAGES, render_placeholder\n"
        f"render_placeholder(PAGES[{page_index}])"
    ).run()

    assert app.exception == []
    assert app.title[0].value == PAGES[page_index].title
