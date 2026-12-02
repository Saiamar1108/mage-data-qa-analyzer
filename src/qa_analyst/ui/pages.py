"""Navigation-only page placeholders for the planned analyst workflows."""

from dataclasses import dataclass

import streamlit as st

from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.excel_upload_page import render_excel_upload


@dataclass(frozen=True)
class PageDefinition:
    title: str
    icon: str
    section: str
    description: str


PAGES: tuple[PageDefinition, ...] = (
    PageDefinition("Dashboard", ":material/dashboard:", "Workspace", "Overview of completed analysis runs and review activity."),
    PageDefinition("Excel Upload", ":material/upload_file:", "Workspace", "Upload a workbook and inspect its validation preview."),
    PageDefinition("Test Case Analysis", ":material/analytics:", "Workspace", "Explore test case quality findings and screen-level results."),
    PageDefinition("Duplicate Detection", ":material/content_copy:", "Workspace", "Review exact, similar, and overlapping scenario candidates."),
    PageDefinition("Standardisation & Improvements", ":material/auto_fix_high:", "Workspace", "Inspect standardized cases and proposed improvements."),
    PageDefinition("Review & Approval", ":material/rate_review:", "Workspace", "Review suggestions and record explicit decisions."),
    PageDefinition("Coverage Analysis", ":material/assessment:", "Workspace", "Inspect rule-based coverage results by screen."),
    PageDefinition("Automation Studio", ":material/precision_manufacturing:", "Automation", "Assess approved cases and prepare traceable action plans."),
    PageDefinition("Script Validation & Export", ":material/code:", "Automation", "Validate and export eligible Playwright scripts."),
    PageDefinition("Settings", ":material/settings:", "Configuration", "Review application and automation configuration."),
)


def render_placeholder(page: PageDefinition) -> None:
    """Display a truthful empty state until a page receives backend wiring."""
    st.title(page.title)
    st.caption(page.description)
    render_status("Foundation placeholder")
    st.divider()
    st.info(
        "This page is part of the navigation foundation. It is not connected to "
        "a workflow yet, so no results are shown."
    )
