"""Sidebar navigation and shared navy-and-white application styling."""

import streamlit as st

from src.qa_analyst.ui.about_page import render_about_page
from src.qa_analyst.ui.settings_page import render_settings_page
from src.qa_analyst.ui.workspace_page import render_workspace_page


_THEME_CSS = """
<style>
:root {
  --qa-navy: #102a43;
  --qa-navy-deep: #0b1f33;
  --qa-navy-hover: #1c466b;
  --qa-ink: #18324b;
  --qa-muted: #4b6075;
  --qa-line: #cbd5df;
  --qa-canvas: #f4f7fa;
  --qa-surface: #ffffff;
  --qa-accent: #176f7b;
  --qa-accent-hover: #105a65;
  --qa-focus: #62d4cf;
  --qa-info-bg: #e7f0ff;
  --qa-info-ink: #183b64;
  --qa-warning-bg: #fff1cc;
  --qa-warning-ink: #654600;
  --qa-error-bg: #fde8e7;
  --qa-error-ink: #7f1d1d;
  --qa-success-bg: #e5f4ea;
  --qa-success-ink: #1f5132;
}
.stApp, body, [data-testid="stAppViewContainer"], [data-testid="stMain"], .main {
  color-scheme: light;
  background: var(--qa-canvas) !important;
  color: var(--qa-ink) !important;
}
.stApp, .stApp p, .stApp label, .stApp li,
[data-testid="stMarkdownContainer"] { color: var(--qa-ink) !important; }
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

/* Streamlit alerts use a distinct content test id for each message type. */
[data-testid="stAlertContentInfo"] {
  color: var(--qa-info-ink) !important;
  background: var(--qa-info-bg) !important;
}
[data-testid="stAlertContentWarning"] {
  color: var(--qa-warning-ink) !important;
  background: var(--qa-warning-bg) !important;
}
[data-testid="stAlertContentError"] {
  color: var(--qa-error-ink) !important;
  background: var(--qa-error-bg) !important;
}
[data-testid="stAlertContentSuccess"] {
  color: var(--qa-success-ink) !important;
  background: var(--qa-success-bg) !important;
}
[data-testid^="stAlertContent"] p,
[data-testid^="stAlertContent"] span,
[data-testid^="stAlertContent"] svg { color: inherit !important; }

/* Keep expander headers and their content on a light, readable surface. */
[data-testid="stExpander"] {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
  border: 1px solid var(--qa-line) !important;
  border-radius: 0.55rem;
}
[data-testid="stExpander"] [aria-expanded],
[data-testid="stExpander"] [aria-expanded] span,
[data-testid="stExpander"] [aria-expanded] svg {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
}
[data-testid="stExpander"] [aria-expanded]:hover { background: #edf3f8 !important; }
[data-testid="stExpanderDetails"] {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
}
[data-testid="stExpanderDetails"] p,
[data-testid="stExpanderDetails"] label,
[data-testid="stExpanderDetails"] span { color: var(--qa-ink); }

/* File uploaders, buttons and input widgets use explicit light surfaces. */
[data-testid="stFileUploader"],
[data-testid="stFileUploaderDropzone"],
[data-testid="stFileUploaderDropzoneInstructions"] {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
}
[data-testid="stFileUploaderDropzone"] {
  border: 1px dashed #8395a8 !important;
}
[data-testid="stFileUploaderDropzone"]:hover {
  border-color: var(--qa-accent) !important;
  background: #f2f8fa !important;
}
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] textarea,
[data-testid="stNumberInput"] input,
[data-testid="stDateInput"] input,
[data-testid="stTimeInput"] input,
[data-testid="stSelectbox"] [data-baseweb="select"] > div,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
  border-color: #8395a8 !important;
}
[data-testid="stMultiSelect"] [data-baseweb="tag"] {
  color: var(--qa-ink) !important;
  background: #e3edf5 !important;
}
[role="listbox"], [role="option"] {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
}
[role="option"]:hover, [role="option"][aria-selected="true"] {
  color: var(--qa-ink) !important;
  background: #e7f0f6 !important;
}
[data-testid="stCheckbox"] label,
[data-testid="stRadio"] label,
[data-testid="stMultiSelect"] label,
[data-testid="stSelectbox"] label,
[data-testid="stTextInput"] label,
[data-testid="stTextArea"] label,
[data-testid="stNumberInput"] label { color: var(--qa-ink) !important; }
[data-testid="stTextInput"] input:disabled,
[data-testid="stTextArea"] textarea:disabled,
[data-testid="stNumberInput"] input:disabled {
  color: #526579 !important;
  background: #e4e9ef !important;
}
button:focus-visible,
input:focus-visible,
textarea:focus-visible,
[role="combobox"]:focus-visible {
  outline: 2px solid var(--qa-accent) !important;
  outline-offset: 2px;
}

/* Tables inherit the configured light Streamlit theme; keep their frame white. */
[data-testid="stDataFrame"] { color: var(--qa-ink); background: var(--qa-surface); }

hr { border-color: var(--qa-line); }
button[kind="primary"],
div.stButton > button[kind="primary"] {
  background: var(--qa-accent);
  border-color: var(--qa-accent);
  color: #ffffff;
}
button[kind="primary"]:hover,
div.stButton > button[kind="primary"]:hover {
  background: var(--qa-accent-hover) !important;
  border-color: var(--qa-accent-hover) !important;
  color: #ffffff !important;
}
button[kind="secondary"],
div.stButton > button[kind="secondary"] {
  color: var(--qa-ink) !important;
  background: var(--qa-surface) !important;
  border: 1px solid #8294a7 !important;
}
button[kind="secondary"]:hover,
div.stButton > button[kind="secondary"]:hover {
  color: var(--qa-navy) !important;
  background: #eaf1f6 !important;
  border-color: var(--qa-navy) !important;
}
button:disabled,
button[kind="primary"]:disabled,
button[kind="secondary"]:disabled {
  color: #526579 !important;
  background: #e4e9ef !important;
  border-color: #c3ccd6 !important;
  opacity: 1 !important;
}
</style>
"""


def render_navigation() -> None:
    """Build a minimal sidebar around the single multi-stage QA workspace."""
    st.markdown(_THEME_CSS, unsafe_allow_html=True)
    pages = [
        st.Page(
            render_workspace_page,
            title="AI QA Workspace",
            icon=":material/biotech:",
            url_path="workspace",
            default=True,
        ),
        st.Page(
            render_settings_page,
            title="Settings / Advanced Configuration",
            icon=":material/settings:",
            url_path="settings",
        ),
        st.Page(
            render_about_page,
            title="About",
            icon=":material/info:",
            url_path="about",
        ),
    ]

    with st.sidebar:
        st.markdown("# Mage Data")
        st.caption("QA Test Case Analyst")
        st.divider()

    navigation = st.navigation(pages, position="sidebar", expanded=True)
    navigation.run()


def _url_path(title: str) -> str:
    """Return a stable, readable route from a known navigation title."""
    return "-".join(title.casefold().replace("&", "and").split())
