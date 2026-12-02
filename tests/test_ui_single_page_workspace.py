"""Offline orchestration, URL policy and single-page workflow regressions."""

from io import BytesIO

from openpyxl import Workbook

from src.qa_analyst.ai.review_store import ReviewStatus, ReviewStore
from src.qa_analyst.automation.configuration_models import (
    AllowedHost,
    AutomationConfiguration,
    EnvironmentProfile,
    LocatorDefinition,
    LocatorStrategy,
    PageDefinition,
    VerificationMetadata,
    VerificationStatus,
)
from src.qa_analyst.automation.mapping_suggestions import suggest_step_action
from src.qa_analyst.automation.models import ReadinessAction
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    AUTOMATION_MAPPING_APPROVALS,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_READINESS_RESULT,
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
from src.qa_analyst.ui.mapping_controller import (
    approve_selected_mapping_groups,
    build_mapping_groups,
    suggest_locator_id,
)
from src.qa_analyst.ui.workspace_page import (
    _current_url_context,
    _refresh_readiness_if_changed,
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
    assert _current_url_context(configuration, "synthetic", state=state)["environ"] == {
        "SYNTHETIC_BASE_URL": "https://example.test",
    }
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


def test_step_action_suggestions_are_explicit_and_do_not_invent_data_or_locators():
    assert suggest_step_action("Navigate to the Login page").action is ReadinessAction.NAVIGATE
    assert suggest_step_action("Click the Login button").action is ReadinessAction.CLICK
    assert suggest_step_action("Enter the approved username").action is ReadinessAction.FILL
    unknown = suggest_step_action("Complete account setup")
    assert unknown.action is None
    assert "No workflow is inferred" in unknown.explanation


def test_step_mapping_groups_reuse_exact_steps_and_preserve_each_source_row():
    state, _ = _state_for_upload()
    from src.qa_analyst.generation.standardizer import standardize_test_cases

    cases = standardize_test_cases(state[UPLOAD_VALIDATION].validation.cases)
    metadata = VerificationMetadata("synthetic-reviewer", "2025-01-01T00:00:00+00:00")
    profile = EnvironmentProfile(
        "synthetic", "Synthetic", "SYNTHETIC_BASE_URL",
        (AllowedHost("example.test", 443),),
    )
    page = PageDefinition("login", "Login", "synthetic", "/", VerificationStatus.VERIFIED, metadata)
    locator = LocatorDefinition(
        "username", "login", "synthetic", LocatorStrategy.ROLE, "textbox",
        VerificationStatus.VERIFIED, metadata, accessible_name="approved credentials",
    )
    config = AutomationConfiguration(1, (profile,), (page,), (locator,))

    screens, groups = build_mapping_groups(
        cases, configuration=config, environment_id="synthetic",
        source_fingerprint="source-fingerprint", url_fingerprint="url-fingerprint",
    )

    enter_group = next(group for group in groups if "enter approved credentials" in group.normalized_step)
    assert enter_group.action_suggestion.action is ReadinessAction.FILL
    assert len(enter_group.occurrences) == 2
    assert {item.identity.excel_row_number for item in enter_group.occurrences} == {2, 3}
    assert len(screens) == 1
    assert screens[0].page_ids == ("login",)
    assert suggest_locator_id(
        enter_group.occurrences[0].source_step, config,
        page_id="login", environment_id="synthetic",
    ) == "username"

    unverified = AutomationConfiguration(
        1, (profile,), (page,),
        (LocatorDefinition("username", "login", "synthetic", LocatorStrategy.ROLE,
                           "textbox", VerificationStatus.UNVERIFIED),),
    )
    assert suggest_locator_id(
        enter_group.occurrences[0].source_step, unverified,
        page_id="login", environment_id="synthetic",
    ) is None


def test_bulk_mapping_approval_ignores_invalid_groups_and_binds_signature():
    state = {}
    groups = {
        "valid": {"valid": True, "approved": False, "signature": "current-signature"},
        "invalid": {"valid": False, "approved": False, "signature": "bad-signature"},
    }

    count = approve_selected_mapping_groups(state, groups, ("valid", "invalid", "missing"))

    assert count == 1
    assert state[AUTOMATION_MAPPING_APPROVALS] == {"valid": "current-signature"}


def test_readiness_recalculates_when_mapping_signature_changes_but_not_on_plain_rerun():
    from streamlit.testing.v1 import AppTest

    source = (
        "import streamlit as st\n"
        "import src.qa_analyst.ui.workspace_page as page\n"
        "from src.qa_analyst.ui.session_state import AUTOMATION_READINESS_RESULT\n"
        "calls = []\n"
        "def fake_assess(*args, **kwargs):\n"
        "    calls.append(kwargs)\n"
        "    result = len(calls)\n"
        "    st.session_state[AUTOMATION_READINESS_RESULT] = result\n"
        "    return result\n"
        "page.assess_for_state = fake_assess\n"
        "ctx = {'environ': {}}\n"
        "page._refresh_readiness_if_changed({}, 'map-a', None, 'synthetic', ctx)\n"
        "page._refresh_readiness_if_changed({}, 'map-a', None, 'synthetic', ctx)\n"
        "page._refresh_readiness_if_changed({}, 'map-b', None, 'synthetic', ctx)\n"
        "st.session_state['test_recalculation_count'] = len(calls)\n"
    )
    app = AppTest.from_string(source).run()

    assert app.exception == []
    assert app.session_state["test_recalculation_count"] == 2
    assert app.session_state[AUTOMATION_READINESS_RESULT] == 2


def test_three_step_workspace_exposes_codegen_without_manual_locator_controls():
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_string(
        "import streamlit as st\n"
        "from tests.test_ui_single_page_workspace import _state_for_upload\n"
        "from src.qa_analyst.ui.workspace_page import render_workspace_page\n"
        "initial, _ = _state_for_upload()\n"
        "for key, value in initial.items(): st.session_state[key] = value\n"
        "render_workspace_page()"
    ).run()

    headers = " ".join(item.value for item in app.header)
    labels = " ".join(item.label for item in app.text_input)
    buttons = " ".join(item.label for item in app.button)
    assert app.exception == []
    assert "Upload Excel" in headers
    assert "Enter Website URL" in headers
    assert "Generate Automation Code with Playwright Codegen" in headers
    assert labels.count("Website URL") == 1
    assert "Continue" in buttons
    assert "Verified locator" not in " ".join(item.label for item in app.selectbox)


def test_shared_registry_shows_reusable_reference_ids_without_values():
    from streamlit.testing.v1 import AppTest

    source = """
import streamlit as st
from src.qa_analyst.automation.configuration_models import (
    AllowedHost, AutomationConfiguration, EnvironmentProfile, LocatorDefinition,
    LocatorStrategy, PageDefinition, TestDataReference, TestDataReferenceType,
    VerificationMetadata, VerificationStatus,
)
from src.qa_analyst.ui.automation_studio_page import render_automation_configuration_panel
from src.qa_analyst.ui.session_state import AUTOMATION_CONFIGURATION, initialize_session_state
initialize_session_state(st.session_state)
metadata = VerificationMetadata('synthetic reviewer', '2025-01-01T00:00:00+00:00')
environment = EnvironmentProfile('synthetic', 'Synthetic', 'SYNTHETIC_BASE_URL', (AllowedHost('example.test', 443),))
page = PageDefinition('login', 'Login', 'synthetic', '/', VerificationStatus.VERIFIED, metadata)
locator = LocatorDefinition('login-button', 'login', 'synthetic', LocatorStrategy.ROLE, 'secret-selector-value', VerificationStatus.VERIFIED, metadata)
data = TestDataReference('approved-user', 'synthetic', TestDataReferenceType.ENVIRONMENT_VARIABLE, 'secret-data-pointer', True, metadata)
st.session_state[AUTOMATION_CONFIGURATION] = AutomationConfiguration(1, (environment,), (page,), (locator,), (data,))
render_automation_configuration_panel(show_heading=False, expanded=True)
"""
    app = AppTest.from_string(source).run()

    assert app.exception == []
    visible = " ".join(
        str(item.value)
        for collection in (app.markdown, app.caption, app.metric, app.dataframe)
        for item in collection
    )
    assert "approved-user" in visible
    assert "login-button" in visible
    assert "secret-selector-value" not in visible
    assert "secret-data-pointer" not in visible
