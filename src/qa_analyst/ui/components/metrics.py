"""Metric cards for displaying values supplied by real workflow results."""

from collections.abc import Sequence

import streamlit as st


def render_metrics(items: Sequence[tuple[str, str | int | float]]) -> None:
    """Render labeled metrics; callers must supply actual values, not samples."""
    if not items:
        return
    columns = st.columns(min(len(items), 4))
    for index, (label, value) in enumerate(items):
        with columns[index % len(columns)]:
            st.metric(label=label, value=value)
