"""Optional advanced configuration page for the QA workspace."""

import streamlit as st

from src.qa_analyst.ui.automation_studio_page import render_automation_configuration_panel


def render_settings_page() -> None:
    """Allow optional automation JSON configuration through existing validation."""
    st.title("Settings / Advanced Configuration")
    st.caption("Automation configuration is optional and only affects website automation eligibility.")
    st.info("Upload, analysis, standardisation, suggestions, review, and coverage do not require this configuration.")
    render_automation_configuration_panel()
