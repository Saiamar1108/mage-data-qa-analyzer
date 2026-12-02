"""Sidebar navigation and shared neutral application styling."""

from functools import partial

import streamlit as st

from src.qa_analyst.ui.pages import PAGES, render_excel_upload, render_placeholder
from src.qa_analyst.ui.analysis_dashboard_page import render_analysis_dashboard
from src.qa_analyst.ui.standardisation_page import render_standardisation_page
from src.qa_analyst.ui.review_page import render_review_page
from src.qa_analyst.ui.coverage_analysis_page import render_coverage_analysis_page
from src.qa_analyst.ui.automation_studio_page import render_automation_studio_page
from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page


_THEME_CSS = """
<style>
:root {
  --qa-ink: #172b4d;
  --qa-muted: #5f6f82;
  --qa-line: #e4e9ef;
  --qa-canvas: #f7f9fb;
  --qa-accent: #287d86;
}
.stApp { background: var(--qa-canvas); color: var(--qa-ink); }
[data-testid="stSidebar"] { background: #ffffff; border-right: 1px solid var(--qa-line); }
[data-testid="stSidebar"] h1 { color: var(--qa-ink); letter-spacing: -0.02em; }
.block-container { padding-top: 2rem; padding-bottom: 2.5rem; max-width: 1500px; }
h1, h2, h3 { color: var(--qa-ink); letter-spacing: -0.018em; }
[data-testid="stMetric"] { background: #ffffff; border: 1px solid var(--qa-line); padding: 1rem; border-radius: 0.75rem; }
div.stButton > button[kind="primary"] { background: var(--qa-accent); border-color: var(--qa-accent); }
</style>
"""


def render_navigation() -> None:
    """Build the navigation shell using Streamlit's native multipage API."""
    st.markdown(_THEME_CSS, unsafe_allow_html=True)
    grouped: dict[str, list[st.Page]] = {}
    for definition in PAGES:
        page_renderer = (
            render_analysis_dashboard if definition.title == "Dashboard"
            else render_excel_upload if definition.title == "Excel Upload"
            else render_standardisation_page if definition.title == "Standardisation & Improvements"
            else render_review_page if definition.title == "Review & Approval"
            else render_coverage_analysis_page if definition.title == "Coverage Analysis"
            else render_automation_studio_page if definition.title == "Automation Studio"
            else render_script_validation_export_page if definition.title == "Script Validation & Export"
            else partial(render_placeholder, definition)
        )
        page = st.Page(
            page_renderer,
            title=definition.title,
            icon=definition.icon,
            url_path=_url_path(definition.title),
            default=definition.title == "Dashboard",
        )
        grouped.setdefault(definition.section, []).append(page)

    with st.sidebar:
        st.markdown("# Mage Data")
        st.caption("QA Test Case Analyst")
        st.divider()

    navigation = st.navigation(grouped, position="sidebar", expanded=True)
    navigation.run()


def _url_path(title: str) -> str:
    """Return a stable, readable route from a known navigation title."""
    return "-".join(title.casefold().replace("&", "and").split())
