"""Offline orchestration, URL policy and single-page workflow regressions."""

from io import BytesIO

from openpyxl import Workbook

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.automation.configuration_models import (
    AllowedHost,
    AutomationConfiguration,
    EnvironmentProfile,
)
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    AUTOMATION_PLANNING_RESULT,
    IMPROVEMENT_RESULT,
    ORGANIZATION_SOURCE_FINGERPRINT,
    REWRITE_RESULT,
    SCENARIO_RESULT,
    STANDARDIZED_CASES,
    UPLOAD_VALIDATION,
    WEBSITE_URL_CONTEXT,
    WEBSITE_URL_WIDGET,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.single_page_controller import organize_active_upload
from src.qa_analyst.ui.upload_validation import validate_uploaded_file
from src.qa_analyst.ui.workspace_page import (
    _current_url_context,
    _validate_url_and_store,
)


def _workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Login"
    sheet.append(("Test Case ID", "Module", "Screen Name", "Test Scenario", "Priority", "Test Steps", "Expected Result"))
    sheet.append(("DUP-1", "Account", "Login", "Submit valid credentials", "P1", "Enter approved credentials\nSubmit form", "Dashboard appears"))
    sheet.append(("DUP-1", "Account", "Login", "Submit valid credentials", "P1", "Enter approved credentials\nSubmit form", "Dashboard appears"))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _state_for_upload() -> tuple[dict, bytes]:
    content = _workbook_bytes()
    outcome = validate_uploaded_file(BytesIO(content), "synthetic.xlsx")
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename="synthetic.xlsx", content=content, validation=outcome)
    return state, content


def test_organise_button_service_flow_is_deterministic_and_preserves_source(tmp_path):
    state, original_bytes = _state_for_upload()
    service = ReviewQueueService(ReviewStore(tmp_path / "workspace-reviews.sqlite"))

    messages = organize_active_upload(state, review_service=service)

    assert messages == ()
    assert state[ACTIVE_UPLOAD]["content"] == original_bytes
    assert state[UPLOAD_VALIDATION].validation.cases[0].original_data["Test Case ID"] == "DUP-1"
    assert len(state[STANDARDIZED_CASES]) == 2
    assert state[ORGANIZATION_SOURCE_FINGERPRINT] == active_source_fingerprint(state)
    assert state[IMPROVEMENT_RESULT] is not None
    assert state[REWRITE_RESULT] is None
    assert state[SCENARIO_RESULT] is None
    rows = service.list_queue(category=ReviewCategory.STANDARDIZED_CASE)
    assert len(rows) == 2
    assert all(item.status is ReviewStatus.PENDING_REVIEW for item in rows)
    assert [(item.source_references[0].original_row_number) for item in rows] == [2, 3]


def test_url_without_registry_is_syntax_only_and_does_not_enable_automation():
    state = {WEBSITE_URL_WIDGET: "https://example.test"}
    empty = AutomationConfiguration()

    assert _validate_url_and_store(state[WEBSITE_URL_WIDGET], empty, None, state=state) is None
    context = _current_url_context(empty, None, state=state)
    assert context is not None
    assert context["automation_allowed"] is False
    assert context["environ"] == {}


def test_url_must_match_exact_configured_host_and_changed_url_invalidates_continue():
    profile = EnvironmentProfile(
        environment_id="synthetic", name="Synthetic", base_url_environment_variable="SYNTHETIC_BASE_URL",
        allowed_hosts=(AllowedHost("example.test", 443),),
    )
    configuration = AutomationConfiguration(environments=(profile,))
    state = {WEBSITE_URL_WIDGET: "https://example.test"}

    assert _validate_url_and_store(state[WEBSITE_URL_WIDGET], configuration, "synthetic", state=state) is None
    assert _current_url_context(configuration, "synthetic", state=state)["automation_allowed"] is True
    state[AUTOMATION_PLANNING_RESULT] = object()
    assert _validate_url_and_store("https://example.test.attacker.invalid", configuration, "synthetic", state=state)
    assert state[WEBSITE_URL_CONTEXT] is None
    assert state[AUTOMATION_PLANNING_RESULT] is None

    assert _validate_url_and_store("https://example.test", configuration, "synthetic", state=state) is None
    state[WEBSITE_URL_WIDGET] = "https://other.test"
    assert _current_url_context(configuration, "synthetic", state=state) is None


def test_url_credentials_malformed_url_and_query_are_rejected_without_echoing_value():
    sentinel = "synthetic-url-secret-sentinel"
    state = {WEBSITE_URL_WIDGET: ""}
    for candidate in (
        f"https://{sentinel}@example.test",
        "file:///tmp/sample",
        "https://example.test/?token=x",
        "https://example.test:invalid",
    ):
        message = _validate_url_and_store(candidate, AutomationConfiguration(), None, state=state)
        assert message
        assert sentinel not in message
        assert state[WEBSITE_URL_CONTEXT] is None
