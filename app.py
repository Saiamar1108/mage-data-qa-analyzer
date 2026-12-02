"""Streamlit entry point for the QA Test Case Analyst Agent."""

import streamlit as st

from src.qa_analyst.ui.navigation import render_navigation
from src.qa_analyst.ui.session_state import initialize_session_state
from src.qa_analyst.ui.workspace_page import render_workspace_page


def main() -> None:
    """Configure the shared application shell and display the selected page."""
    st.set_page_config(
        page_title="Mage Data QA Test Case Analyst",
        page_icon="🧪",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    initialize_session_state(st.session_state)
    render_navigation()
    render_workspace_page()


if __name__ == "__main__":
    main()
