from src.qa_analyst.ui.safe_display import (
    REDACTED,
    safe_display_json,
    safe_display_text,
    safe_display_value,
)
from src.qa_analyst.ui.components.tables import _safe_table_data


def test_sensitive_source_fields_are_redacted_by_field_name():
    assert safe_display_value("synthetic-password", field_name="Password") == REDACTED
    assert safe_display_value("synthetic-token", field_name="API Token") == REDACTED
    assert safe_display_value("Synthetic Person", field_name="Author") == "Synthetic Person"


def test_common_inline_credentials_are_redacted_without_mutating_input():
    source = "Login with password: syntheticPass123 and Bearer syntheticBearerToken123"
    displayed = safe_display_text(source)
    assert "syntheticPass123" not in displayed
    assert "syntheticBearerToken123" not in displayed
    assert source == "Login with password: syntheticPass123 and Bearer syntheticBearerToken123"


def test_nested_unknown_source_columns_are_redacted_in_ui_snapshot():
    source = {
        "unknown_columns": {"Customer Password": "synthetic-secret"},
        "scenario": "Use token=syntheticTokenValue",
    }
    displayed = safe_display_json(source)
    assert "synthetic-secret" not in displayed
    assert "syntheticTokenValue" not in displayed
    assert "[REDACTED]" in displayed
    assert source["unknown_columns"]["Customer Password"] == "synthetic-secret"


def test_table_display_redacts_credentials_and_preserves_other_cells():
    source = [{
        "Scenario": "Authenticate using password: syntheticPasswordValue",
        "Password Value": "syntheticPasswordValue",
        "Excel row": 17,
    }]
    displayed = _safe_table_data(source)
    assert "syntheticPasswordValue" not in str(displayed)
    assert displayed[0]["Password Value"] == REDACTED
    assert displayed[0]["Excel row"] == 17
    assert "syntheticPasswordValue" in source[0]["Scenario"]
