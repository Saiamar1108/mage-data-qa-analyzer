"""About page for the Mage Data QA analysis workspace."""

import streamlit as st


def render_about_page() -> None:
    """Explain the workspace scope and execution boundaries."""
    st.title("About AI QA Workspace")
    st.caption("A review-led workspace for analysing legacy QA test cases and preparing traceable automation artifacts.")
    st.markdown(
        "The workspace reuses the existing Excel ingestion, rule-based analysis, "
        "standardisation, suggestion, central review, coverage, automation planning, "
        "static validation, and safe export services."
    )
    st.info(
        "AI actions require explicit user selection and retain the existing external-processing disclosure. "
        "Generated scripts are statically validated for review and are not executed; no browser is launched."
    )
