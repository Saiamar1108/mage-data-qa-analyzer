"""Sidebar navigation and shared navy-and-white application styling."""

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
  --qa-navy: #102a43;
  --qa-navy-deep: #0b1f33;
  --qa-navy-hover: #1c466b;
  --qa-ink: #18324b;
  --qa-muted: #4b6075;
  --qa-line: #cbd5df;
  --qa-canvas: #f5f8fb;
  --qa-accent: #176f7b;
  --qa-focus: #62d4cf;
}
.stApp { background: var(--qa-canvas); color: var(--qa-ink); }
.stApp, .stApp p, .stApp label, .stApp li,
[data-testid="stMarkdownContainer"] { color: var(--qa-ink); }
[data-testid="stCaptionContainer"] p,
.stCaption, small { color: var(--qa-muted) !important; }
[data-testid="stSidebar"] {
  background: var(--qa-navy);
  border-right: 1px solid var(--qa-navy-deep);
  color: #ffffff;
}
[data-testid="stSidebar"] h1,
[data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3,
[data-testid="stSidebar"] p,
[data-testid="stSidebar"] label,
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {
  color: #ffffff !important;
}
[data-testid="stSidebar"] h1 { letter-spacing: -0.02em; }
[data-testid="stSidebar"] hr { border-color: #526b82; }
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"] {
  color: #ffffff !important;
  opacity: 1 !important;
  border-radius: 0.45rem;
  font-weight: 600;
}
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"] span,
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"] svg {
  color: #ffffff !important;
  fill: currentColor;
  opacity: 1 !important;
}
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"]:hover {
  background: var(--qa-navy-hover) !important;
  color: #ffffff !important;
}
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"][aria-current="page"] {
  background: var(--qa-navy-hover) !important;
  color: #ffffff !important;
  box-shadow: inset 4px 0 var(--qa-focus);
  font-weight: 700;
}
[data-testid="stSidebarNav"] [data-testid="stSidebarNavLink"]:focus-visible {
  outline: 2px solid var(--qa-focus) !important;
  outline-offset: 2px;
}
[data-testid="stSidebarNav"] p {
  color: #dbe7f1 !important;
  font-weight: 700;
  letter-spacing: 0.035em;
}
.block-container { padding-top: 2rem; padding-bottom: 2.5rem; max-width: 1500px; }
h1, h2, h3 { color: var(--qa-ink); letter-spacing: -0.018em; }
[data-testid="stMetric"] {
  background: #ffffff;
  border: 1px solid var(--qa-line);
  padding: 1rem;
  border-radius: 0.75rem;
}
[data-testid="stMetricLabel"] { color: var(--qa-muted) !important; }
[data-testid="stMetricValue"] { color: var(--qa-ink) !important; }
hr { border-color: var(--qa-line); }
div.stButton > button[kind="primary"] {
  background: var(--qa-accent);
  border-color: var(--qa-accent);
  color: #ffffff;
}
div.stButton > button[kind="primary"]:hover {
  background: #105a65;
  border-color: #105a65;
  color: #ffffff;
}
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
