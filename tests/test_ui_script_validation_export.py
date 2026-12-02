"""Offline tests for script generation, static validation and export UI adapters."""

from dataclasses import replace
from io import BytesIO

from streamlit.testing.v1 import AppTest

from src.qa_analyst.automation import ScriptExportOrganization
from src.qa_analyst.ui.automation_studio_controller import assess_for_state, plan_for_state
from src.qa_analyst.ui.script_export_controller import (
    ScriptExportUIError,
    export_for_state,
    generate_for_state,
    require_script_inputs,
    validate_for_state,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_CONFIGURATION,
    SCRIPT_EXPORT_HISTORY,
    SCRIPT_GENERATION_RESULT,
    SCRIPT_LAST_EXPORT,
    SCRIPT_SOURCE_FINGERPRINT,
    SCRIPT_VALIDATION_REPORT,
    STANDARDIZED_CASES,
    store_active_upload,
)
from src.qa_analyst.ui.upload_validation import validate_uploaded_file
from tests.test_ui_automation_studio import (
    CSV,
    _approved_service,
    _configuration,
    _mappings,
    _state,
)


def _planned_state(tmp_path):
    state, cases = _state()
    config = _configuration()
    state[AUTOMATION_CONFIGURATION] = config
    service, items = _approved_service(tmp_path, cases[:1])
    mappings = _mappings(cases[:1])
    assess_for_state(
        state, service, environment_id="synthetic-qa", mappings=mappings,
        environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"},
    )
    planning = plan_for_state(
        state, service, environment_id="synthetic-qa",
        environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"},
    )
    return state, cases, service, config, items[0], planning


def test_generation_validates_approved_plan_and_preserves_source_traceability(tmp_path):
    state, cases, service, _config, _item, planning = _planned_state(tmp_path)
    result = generate_for_state(state, service)

    assert len(planning.plans) == 1
    assert len(result.scripts) == 1
    script = result.scripts[0]
    assert script.source_identity == planning.plans[0].source_identity
    assert script.source_identity == type(script.source_identity)(cases[0].source_filename, cases[0].worksheet_name, cases[0].excel_row_number)
    assert script.plan.source_reference.original_test_case_id == cases[0].test_case_id
    assert "SOURCE_TRACEABILITY" in script.content
    records = validate_for_state(state, service)
    assert len(records) == 1 and records[0].is_valid
    assert state[SCRIPT_SOURCE_FINGERPRINT]


def test_script_generation_rejects_configuration_fingerprint_changes(tmp_path):
    state, _cases, service, config, _item, planning = _planned_state(tmp_path)
    changed_page = replace(config.pages[0], route_reference="/changed-route")
    changed = replace(config, pages=(changed_page,))
    state[AUTOMATION_CONFIGURATION] = changed

    result = generate_for_state(state, service)
    assert result.scripts == ()
    assert any(item.code == "configuration_provenance_changed" for item in result.exclusions)


def test_revoked_approval_is_rejected_during_validation_and_export(tmp_path):
    state, _cases, service, _config, item, _planning = _planned_state(tmp_path)
    generated = generate_for_state(state, service)
    assert generated.scripts

    service.request_clarification(item.review_item_id, "Reconfirm synthetic approval")
    records = validate_for_state(state, service)
    assert records and not records[0].is_valid
    assert any(issue.code == "approval_not_current" for issue in records[0].provenance_issues)
    try:
        export_for_state(
            state, service, output_directory=tmp_path / "revoked-export",
            organization=ScriptExportOrganization.MODULE,
        )
    except ScriptExportUIError as exc:
        assert "centrally approved" in str(exc)
    else:
        raise AssertionError("Revoked script passed the UI export gate")
    assert not (tmp_path / "revoked-export").exists()


def test_revoked_approval_before_generation_and_mismatched_source_snapshot_fail_closed(tmp_path):
    state, _cases, service, _config, item, _planning = _planned_state(tmp_path)
    service.request_clarification(item.review_item_id, "Reconfirm before generation")
    try:
        generate_for_state(state, service)
    except ScriptExportUIError as exc:
        assert "centrally approved" in str(exc)
    else:
        raise AssertionError("A revoked plan generated scripts")

    state, cases, service, _config, _item, _planning = _planned_state(tmp_path / "snapshot")
    state[STANDARDIZED_CASES] = (replace(cases[0], title="Changed synthetic title"), *cases[1:])
    try:
        generate_for_state(state, service)
    except ScriptExportUIError as exc:
        assert "source row" in str(exc)
    else:
        raise AssertionError("A plan with a mismatched current snapshot generated scripts")


def test_safe_export_reuses_collision_and_path_protections_and_records_history(tmp_path):
    state, _cases, service, _config, _item, _planning = _planned_state(tmp_path)
    generate_for_state(state, service)
    assert all(record.is_valid for record in validate_for_state(state, service))
    output = tmp_path / "validated-scripts"
    first = export_for_state(
        state, service, output_directory=output,
        organization=ScriptExportOrganization.TEST_CASE,
    )
    assert len(first.exported_entries) == 1
    relative_path = first.exported_entries[0].relative_path
    assert (output / relative_path).is_file()
    assert state[SCRIPT_EXPORT_HISTORY][-1] is first
    assert state[SCRIPT_LAST_EXPORT] is None

    collision = export_for_state(
        state, service, output_directory=output,
        organization=ScriptExportOrganization.TEST_CASE,
    )
    assert not collision.exported_entries
    assert collision.entries[0].export_issue.code == "destination_exists"

    unsafe = export_for_state(
        state, service, output_directory=tmp_path / ".." / "escape",
        organization=ScriptExportOrganization.MODULE,
    )
    assert not unsafe.exported_entries
    assert unsafe.entries[0].export_issue.code == "unsafe_output_path"
    try:
        export_for_state(
            state, service, output_directory="  ",
            organization=ScriptExportOrganization.MODULE,
        )
    except ScriptExportUIError as exc:
        assert "Choose an export directory" in str(exc)
    else:
        raise AssertionError("Blank export directory was accepted")


def test_upload_replacement_invalidates_generated_and_validated_scripts(tmp_path):
    state, _cases, service, _config, _item, _planning = _planned_state(tmp_path)
    generate_for_state(state, service)
    validate_for_state(state, service)
    assert state[SCRIPT_GENERATION_RESULT] is not None
    assert state[SCRIPT_VALIDATION_REPORT] is not None

    replacement = b"Test Scenario,Screen Name,Priority\nA new synthetic case,New Screen,P2\n"
    outcome = validate_uploaded_file(BytesIO(replacement), "replacement.csv")
    store_active_upload(state, filename="replacement.csv", content=replacement, validation=outcome)
    assert state[SCRIPT_GENERATION_RESULT] is None
    assert state[SCRIPT_VALIDATION_REPORT] is None
    assert state[SCRIPT_SOURCE_FINGERPRINT] is None
    try:
        require_script_inputs(state)
    except ScriptExportUIError:
        pass
    else:
        raise AssertionError("Script page accepted results from an earlier upload")


def test_script_page_requires_current_automation_plan_and_displays_code(monkeypatch, tmp_path):
    from src.qa_analyst.ui import script_validation_export_page

    state, _cases, service, _config, _item, _planning = _planned_state(tmp_path)
    generate_for_state(state, service)
    validate_for_state(state, service)
    monkeypatch.setattr(script_validation_export_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page\n"
        "render_script_validation_export_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert any("Static validation and provenance" in item.value for item in app.subheader)
    assert app.code
    assert any(button.label == "Export Validated Scripts" for button in app.button)
    destination = tmp_path / "ui-selected-output"
    app.session_state["qa_script_export_directory"] = str(destination)
    next(button for button in app.button if button.label == "Export Validated Scripts").click().run()
    assert app.exception == []
    assert any("Exported 1 script" in item.value for item in app.success)
    assert state[SCRIPT_EXPORT_HISTORY] == ()  # AppTest owns a detached session copy.
    assert app.session_state[SCRIPT_EXPORT_HISTORY]
    assert any(destination.rglob("*.py"))


def test_script_page_shows_precondition_empty_state():
    from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page

    app = AppTest.from_string(
        "from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page\n"
        "render_script_validation_export_page()"
    )
    app.run()
    assert app.exception == []
    assert any("active upload" in item.value for item in app.info)


def test_script_page_hides_code_and_export_when_approval_is_revoked(monkeypatch, tmp_path):
    from src.qa_analyst.ui import script_validation_export_page

    state, _cases, service, _config, item, _planning = _planned_state(tmp_path)
    generate_for_state(state, service)
    service.request_clarification(item.review_item_id, "Reconfirm before display")
    monkeypatch.setattr(script_validation_export_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "from src.qa_analyst.ui.script_validation_export_page import render_script_validation_export_page\n"
        "render_script_validation_export_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert not app.code
    assert not any(button.label == "Export Validated Scripts" for button in app.button)
    assert any("stale or invalid" in item.value for item in app.warning)
