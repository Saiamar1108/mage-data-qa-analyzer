"""Ambiguous column resolution, common ID aliases and manual-mapping traceability."""

from io import BytesIO

from src.qa_analyst.analysis.text_utils import case_reference, original_field_text
from src.qa_analyst.ingestion.column_detector import detect_columns
from src.qa_analyst.ui.upload_validation import validate_uploaded_file


CSV = (
    "TC ID,Scenario,Test Case,Steps,Steps,Expected Result,Priority,Screen\n"
    "TC_1,Login works,Login case,Open page,Click login,Dashboard,High,Login\n"
).encode()


def test_common_tc_id_headers_are_detected():
    for header in ("TC ID", "TC_No", "Tc Number", "Test Case No"):
        assert detect_columns((header, "Test Scenario")).mapping["test_case_id"] == header


def test_ambiguous_columns_block_until_manually_resolved():
    outcome = validate_uploaded_file(BytesIO(CSV), "cases.csv")
    detection = outcome.validation.column_detections["CSV"]
    assert set(detection.suggestions) == {"test_scenario", "test_steps"}
    assert outcome.validation.cases[0].test_scenario is None

    mappings = {"CSV": {"test_scenario": "Test Case", "test_steps": "Steps__2"}}
    resolved = validate_uploaded_file(BytesIO(CSV), "cases.csv", mappings)
    case = resolved.validation.cases[0]
    assert resolved.manual_mappings == mappings
    assert resolved.validation.column_detections["CSV"].suggestions == {}
    assert (case.test_case_id, case.test_scenario, case.test_steps) == ("TC_1", "Login case", "Click login")
    assert case.source_row_number == 2
    assert not any(i.code == "ambiguous_column_mapping" for i in resolved.validation.issues)


def test_manual_override_is_respected_by_source_traceability():
    data = b"Test Scenario,Description,Priority,Screen\nAuto value,Chosen value,High,Login\n"
    outcome = validate_uploaded_file(
        BytesIO(data), "cases.csv", {"CSV": {"test_scenario": "Description"}},
    )
    case = outcome.validation.cases[0]
    assert case.test_scenario == "Chosen value"
    assert original_field_text(case, "test_scenario") == "Chosen value"
    assert case_reference(case).original_scenario == "Chosen value"


def test_unknown_manual_mapping_worksheet_fails_safely():
    outcome = validate_uploaded_file(BytesIO(CSV), "cases.csv", {"Nope": {"test_scenario": "Scenario"}})
    assert outcome.error_code == "validation_error"


def test_upload_page_resolves_ambiguous_columns_through_form():
    from streamlit.testing.v1 import AppTest

    source = (
        "from io import BytesIO\n"
        "import streamlit as st\n"
        "from src.qa_analyst.ui.excel_upload_page import render_excel_upload\n"
        "from src.qa_analyst.ui.session_state import store_active_upload\n"
        "from src.qa_analyst.ui.upload_validation import validate_uploaded_file\n"
        f"CSV = {CSV!r}\n"
        "if 'seeded' not in st.session_state:\n"
        "    st.session_state['seeded'] = True\n"
        "    store_active_upload(st.session_state, filename='cases.csv', content=CSV,\n"
        "        validation=validate_uploaded_file(BytesIO(CSV), 'cases.csv'))\n"
        "render_excel_upload(show_title=False)\n"
    )
    app = AppTest.from_string(source).run()
    assert len(app.selectbox) == 2
    app.selectbox(key="column_mapping::CSV::test_scenario").set_value("Test Case")
    app.selectbox(key="column_mapping::CSV::test_steps").set_value("Steps__2")
    app.button[-1].click().run()
    outcome = app.session_state["qa_upload_validation"]
    case = outcome.validation.cases[0]
    assert (case.test_scenario, case.test_steps) == ("Login case", "Click login")
    assert len(app.selectbox) == 0
