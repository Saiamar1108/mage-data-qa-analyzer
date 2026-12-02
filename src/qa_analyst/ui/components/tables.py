"""Reusable data-table rendering without fabricating empty rows."""

from collections.abc import Sequence
from typing import Any

import streamlit as st

from src.qa_analyst.ui.safe_display import safe_display_value


def render_table(
    data: Any,
    *,
    empty_message: str = "No records are available.",
    height: int | None = 520,
) -> None:
    """Render real tabular output, or an explicit empty-state message."""
    if data is None or _is_empty(data):
        st.info(empty_message)
        return
    dataframe_options = {"use_container_width": True, "hide_index": True}
    if height is not None:
        dataframe_options["height"] = height
    st.dataframe(_safe_table_data(data), **dataframe_options)


def _safe_table_data(data: Any) -> Any:
    """Redact table cells on a copy, leaving backend and session values intact."""
    if isinstance(data, Sequence) and not isinstance(data, (str, bytes, bytearray)):
        return [
            {str(key): safe_display_value(value, field_name=str(key)) for key, value in row.items()}
            if isinstance(row, dict) else safe_display_value(row)
            for row in data
        ]
    if hasattr(data, "columns") and hasattr(data, "copy"):
        safe = data.copy(deep=True)
        for column in safe.columns:
            safe[column] = safe[column].map(
                lambda value: safe_display_value(value, field_name=str(column))
            )
        return safe
    return safe_display_value(data)


def _is_empty(data: Any) -> bool:
    if isinstance(data, Sequence) and not isinstance(data, (str, bytes, bytearray)):
        return len(data) == 0
    empty = getattr(data, "empty", None)
    return empty is True
