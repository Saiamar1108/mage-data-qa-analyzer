"""Consistent, accessible status labels for workflow state."""

from html import escape

import streamlit as st


_COLORS = {
    "approved": ("#e7f4ee", "#216e4e"),
    "succeeded": ("#e7f4ee", "#216e4e"),
    "ready": ("#e7f4ee", "#216e4e"),
    "pending": ("#fff4d6", "#805b00"),
    "review": ("#fff4d6", "#805b00"),
    "partial": ("#fff4d6", "#805b00"),
    "failed": ("#fdebea", "#a12622"),
    "rejected": ("#fdebea", "#a12622"),
}


def render_status(label: str) -> None:
    """Render a text-only status pill; unrecognized states use neutral styling."""
    background, foreground = _COLORS.get(label.casefold(), ("#edf1f5", "#405064"))
    safe_label = escape(label)
    st.markdown(
        f'<span role="status" style="display:inline-block;padding:0.22rem 0.62rem;'
        f'border-radius:999px;background:{background};color:{foreground};'
        f'font-size:0.82rem;font-weight:600">{safe_label}</span>',
        unsafe_allow_html=True,
    )
