"""Streamlit shell and upload-page empty-state smoke tests."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.qa_analyst.ui.navigation import _THEME_CSS
from src.qa_analyst.ui.pages import PAGES
from src.qa_analyst.ui.workspace_page import render_workspace_page
from src.qa_analyst.ui.session_state import ANALYSIS_RESULT


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_streamlit_app_starts_with_navigation_without_runtime_errors():
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py")).run()

    assert app.exception == []
    assert any(title.value == "Excel Upload & Validation" for title in app.title)
    assert any(item.label == "Workflow stage" for item in app.radio)
    assert {page["page_name"] for page in app._registered_pages.values()} == {
        "AI QA Workspace", "Settings / Advanced Configuration", "About",
    }


def test_workspace_shows_five_stages_and_upload_is_the_initial_step():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
        "render_workspace_page()"
    ).run()

    assert app.exception == []
    assert app.radio[0].value == "Upload Test Cases"
    assert tuple(app.radio[0].options) == (
        "Upload Test Cases", "Analyse Test Cases", "Organise & Improve",
        "Review & Approve", "Generate Playwright Scripts",
    )
    assert [button.label for button in app.button] == [
        "Validate uploaded file", "Clear upload",
    ]


def test_workspace_renders_only_the_selected_stage_without_running_analysis():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
        "render_workspace_page()"
    ).run()
    app.radio[0].set_value("Analyse Test Cases").run()

    assert app.exception == []
    assert app.session_state[ANALYSIS_RESULT] is None
    assert any("Validate an upload" in (item.value or "") for item in app.info)
    assert not any(button.label == "Validate uploaded file" for button in app.button)
    app.run()
    assert app.radio[0].value == "Analyse Test Cases"


@pytest.mark.parametrize(
    "stage",
    (
        "Upload Test Cases", "Analyse Test Cases", "Organise & Improve",
        "Review & Approve", "Generate Playwright Scripts",
    ),
)
def test_all_workspace_stages_render_with_safe_prerequisite_states(stage):
    source = "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
    if stage == "Review & Approve":
        source += (
            "from src.qa_analyst.ui import review_page\n"
            "review_page.get_review_service = lambda: type('EmptyService', (), "
            "{'list_queue': lambda self, **kwargs: ()})()\n"
        )
    source += "render_workspace_page()"
    app = AppTest.from_string(
        source
    ).run()
    app.radio[0].set_value(stage).run()

    assert app.exception == []
    assert app.radio[0].value == stage
    if stage == "Generate Playwright Scripts":
        assert any(title.value == "Automation Studio" for title in app.title)
        assert any("configuration is optional" in (item.value or "").casefold() for item in app.info)
    elif stage == "Review & Approve":
        assert any(title.value == "Review & Approval" for title in app.title)
        assert any("queue is empty" in (item.value or "").casefold() for item in app.info)


@pytest.mark.parametrize(
    ("module", "renderer", "expected_title"),
    (
        ("src.qa_analyst.ui.settings_page", "render_settings_page", "Settings / Advanced Configuration"),
        ("src.qa_analyst.ui.about_page", "render_about_page", "About AI QA Workspace"),
    ),
)
def test_secondary_navigation_pages_render(module, renderer, expected_title):
    app = AppTest.from_string(f"from {module} import {renderer}\n{renderer}()").run()

    assert app.exception == []
    assert app.title[0].value == expected_title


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
