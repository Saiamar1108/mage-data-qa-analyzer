"""Offline controller and Streamlit tests for Phase 7.8."""

from dataclasses import replace
from io import BytesIO
import json

from streamlit.testing.v1 import AppTest

from src.qa_analyst.ai.review_store import ReviewStore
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
from src.qa_analyst.automation.models import (
    AutomationReadinessAssessment,
    AutomationReadinessResult,
    AutomationReadinessStatus,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
)
from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.review import ReviewCategory
from src.qa_analyst.ui.analysis_controller import run_analysis_for_active_upload
from src.qa_analyst.ui.automation_studio_controller import (
    AutomationStudioError,
    assess_for_state,
    current_studio_results,
    load_configuration_bytes,
    plan_for_state,
    require_studio_inputs,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_CONFIGURATION,
    AUTOMATION_MAPPINGS,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_READINESS_RESULT,
    AUTOMATION_SOURCE_FINGERPRINT,
    STANDARDIZED_CASES,
    SUGGESTION_SOURCE_FINGERPRINT,
    clear_upload_state,
    initialize_session_state,
    store_active_upload,
)
from src.qa_analyst.ui.suggestions_controller import standardize_for_active_upload
from src.qa_analyst.ui.review_controller import get_review_service
from src.qa_analyst.ui.upload_validation import validate_uploaded_file


CSV = (
    b"Test Case ID,Module,Screen Name,Test Scenario,Priority,Preconditions,Test Steps,Expected Result\n"
    b'DUP,Accounts,Login,Submit login credentials,P1,Login page is available,"Open sign-in page\nClick submit",Dashboard appears\n'
    b'DUP,Accounts,Login,Check login validation,P2,Login page is available,"Open sign-in page\nClick submit",Validation message appears\n'
)
VERIFIED = VerificationMetadata("synthetic-reviewer", "2026-12-02T10:00:00Z")


def _state(content=CSV, filename="automation.csv"):
    outcome = validate_uploaded_file(BytesIO(content), filename)
    assert outcome.is_readable
    state: dict = {}
    initialize_session_state(state)
    store_active_upload(state, filename=filename, content=content, validation=outcome)
    run_analysis_for_active_upload(state)
    standardized = standardize_for_active_upload(state)
    return state, standardized


def _configuration():
    profile = EnvironmentProfile(
        "synthetic-qa", "Synthetic QA", "SYNTHETIC_QA_URL",
        (AllowedHost("qa.synthetic.test"),),
    )
    page = PageDefinition(
        "synthetic-login", "Login", profile.environment_id, "/login",
        VerificationStatus.VERIFIED, VERIFIED,
    )
    locator = LocatorDefinition(
        "synthetic-submit", page.page_id, profile.environment_id,
        LocatorStrategy.CSS, "button[data-test='synthetic-submit']", VerificationStatus.VERIFIED, VERIFIED,
    )
    return AutomationConfiguration(1, (profile,), (page,), (locator,))


def _approved_service(tmp_path, cases):
    service = ReviewQueueService(ReviewStore(tmp_path / "automation-review.sqlite"))
    items = [service.add_standardized_case(case) for case in cases]
    for item in items:
        service.approve(item.review_item_id, reviewer="synthetic-reviewer")
    return service, items


def _mappings(cases):
    result = {}
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        source_steps = tuple(line for line in (case.test_steps or "").splitlines() if line.strip())
        result[identity] = {
            "page_id": "synthetic-login",
            "steps": (
                StepReadinessEvidence(1, source_steps[0], ReadinessAction.NAVIGATE),
                StepReadinessEvidence(2, source_steps[1], ReadinessAction.CLICK, locator_name="synthetic-submit"),
            ),
            "test_data_required": False,
            "test_data_reference_ids": (),
        }
    return result


def test_configuration_load_is_bounded_validated_and_does_not_expose_values():
    empty = load_configuration_bytes(b'{"schema_version":1,"environments":[],"pages":[],"locators":[]}')
    assert empty.environments == () and empty.locators == ()

    raw = json.dumps({
        "schema_version": 1,
        "environments": [{
            "environment_id": "synthetic", "name": "Synthetic", "base_url_environment_variable": "SYNTHETIC_URL",
            "allowed_hosts": [{"hostname": "qa.synthetic.test"}], "browser": "chromium",
        }],
        "pages": [], "locators": [],
    }).encode()
    config = load_configuration_bytes(raw)
    assert config.environments[0].environment_id == "synthetic"

    secret_sentinel = "SYNTHETIC_SECRET_SENTINEL_91a7"
    try:
        load_configuration_bytes(("{\"schema_version\":1,\"" + secret_sentinel + "\":\"x\"}").encode())
    except AutomationStudioError as exc:
        assert secret_sentinel not in str(exc)
    else:
        raise AssertionError("Unknown configuration keys were accepted")
    try:
        load_configuration_bytes(b"x" * (2 * 1024 * 1024 + 1))
    except AutomationStudioError as exc:
        assert "size limit" in str(exc)
    else:
        raise AssertionError("Oversized configuration was accepted")


def test_only_centrally_approved_cases_are_assessed_and_planned(tmp_path):
    state, cases = _state()
    state[AUTOMATION_CONFIGURATION] = _configuration()
    service = ReviewQueueService(ReviewStore(tmp_path / "approval-filter.sqlite"))
    pending = service.add_standardized_case(cases[0])
    identities = _mappings(cases)
    result = assess_for_state(state, service, environment_id="synthetic-qa", mappings=identities,
                              environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert not result.assessments
    assert any(item.status.value == "Not Approved" for item in result.ineligible_cases)
    pending_plan = plan_for_state(state, service, environment_id="synthetic-qa",
                                  environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert pending_plan.plans == ()

    service.approve(pending.review_item_id, reviewer="synthetic-reviewer")
    result = assess_for_state(state, service, environment_id="synthetic-qa", mappings=identities,
                              environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.invalid"})
    assert len(result.assessments) == 1
    assert result.assessments[0].source_reference.key == (cases[0].source_filename, cases[0].worksheet_name, cases[0].excel_row_number)
    planned = plan_for_state(state, service, environment_id="synthetic-qa",
                             environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert len(planned.plans) == 1
    assert planned.plans[0].source_identity == SourceIdentity(cases[0].source_filename, cases[0].worksheet_name, cases[0].excel_row_number)
    assert all(action.source_step for action in planned.plans[0].actions)
    assert all(action.data_reference_binding_id is None for action in planned.plans[0].actions)


def test_revoked_approval_is_rechecked_before_action_planning(tmp_path):
    state, cases = _state()
    state[AUTOMATION_CONFIGURATION] = _configuration()
    service, items = _approved_service(tmp_path, cases[:1])
    mappings = _mappings(cases[:1])
    assess_for_state(state, service, environment_id="synthetic-qa", mappings=mappings,
                     environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    first = plan_for_state(state, service, environment_id="synthetic-qa",
                           environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert len(first.plans) == 1

    service.request_clarification(items[0].review_item_id, "Reconfirm approval")
    after_revoke = plan_for_state(state, service, environment_id="synthetic-qa",
                                  environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert after_revoke.plans == ()
    assert any(item.eligibility_status is not None for item in after_revoke.exclusions)


def test_upload_replacement_clears_studio_results_and_requires_current_standardization(tmp_path):
    state, cases = _state()
    state[AUTOMATION_CONFIGURATION] = _configuration()
    service, _items = _approved_service(tmp_path, cases)
    mappings = _mappings(cases)
    assess_for_state(state, service, environment_id="synthetic-qa", mappings=mappings,
                     environ={"SYNTHETIC_QA_URL": "https://qa.synthetic.test"})
    assert current_studio_results(state, environment_id="synthetic-qa") is not None

    replacement = b"Test Scenario,Screen Name,Priority\nAnother case,Profile,P2\n"
    outcome = validate_uploaded_file(BytesIO(replacement), "replacement.csv")
    store_active_upload(state, filename="replacement.csv", content=replacement, validation=outcome)
    assert state[AUTOMATION_READINESS_RESULT] is None
    assert state[AUTOMATION_PLANNING_RESULT] is None
    assert current_studio_results(state, environment_id="synthetic-qa") is None
    run_analysis_for_active_upload(state)
    try:
        require_studio_inputs(state)
    except AutomationStudioError as exc:
        assert "standardisation" in str(exc)
    else:
        raise AssertionError("Old standardized cases were reused for a replacement upload")


def test_automation_studio_page_shows_empty_registry_without_running_backend(monkeypatch):
    from src.qa_analyst.ui import automation_studio_page

    state, _cases = _state()
    state[STANDARDIZED_CASES] = None
    monkeypatch.setattr(automation_studio_page, "get_review_service", lambda: (_ for _ in ()).throw(AssertionError("review called without standardization")))
    app = AppTest.from_string(
        "from src.qa_analyst.ui.automation_studio_page import render_automation_studio_page\n"
        "render_automation_studio_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert any("Run standardisation" in item.value for item in app.info)


def test_automation_studio_assesses_approved_cases_without_configuration(monkeypatch, tmp_path):
    from src.qa_analyst.ui import automation_studio_page

    state, cases = _state()
    service, _items = _approved_service(tmp_path, cases)
    monkeypatch.setattr(automation_studio_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "from src.qa_analyst.ui.automation_studio_page import render_automation_studio_page\n"
        "render_automation_studio_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    assert any("Automation configuration is optional" in item.value for item in app.info)
    assert any(button.label == "Assess Readiness Without Configuration" for button in app.button)

    next(button for button in app.button if button.label == "Assess Readiness Without Configuration").click().run()
    assert app.exception == []
    assert any(metric.label == AutomationReadinessStatus.NEEDS_CONFIGURATION.value for metric in app.metric)
    assert not any(button.label == "Plan Actions for Ready Cases" for button in app.button)
    assert any("No URLs, locators, or test data have been inferred" in item.value for item in app.info)


def test_configuration_and_page_never_render_selector_or_url_values(monkeypatch, tmp_path):
    from src.qa_analyst.ui import automation_studio_page

    state, cases = _state()
    config = _configuration()
    # Rebuild with recognizable synthetic-only values that must remain private.
    profile = replace(config.environments[0], base_url_environment_variable="SYNTHETIC_PRIVATE_URL")
    page = replace(config.pages[0], route_reference="/synthetic-private-route")
    locator = replace(config.locators[0], value="SYNTHETIC_PRIVATE_SELECTOR")
    config = AutomationConfiguration(1, (profile,), (page,), (locator,))
    state[AUTOMATION_CONFIGURATION] = config
    service = ReviewQueueService(ReviewStore(tmp_path / "display-safe.sqlite"))
    monkeypatch.setattr(automation_studio_page, "get_review_service", lambda: service)
    app = AppTest.from_string(
        "from src.qa_analyst.ui.automation_studio_page import render_automation_studio_page\n"
        "render_automation_studio_page()"
    )
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert app.exception == []
    visible = " ".join(item.value for item in app.markdown) + " ".join(item.value for item in app.text)
    assert "SYNTHETIC_PRIVATE_SELECTOR" not in visible
    assert "/synthetic-private-route" not in visible
    assert "SYNTHETIC_PRIVATE_URL" not in visible


def test_readiness_display_includes_all_five_backend_statuses():
    from src.qa_analyst.ui.automation_studio_page import _render_readiness

    assessments = tuple(
        AutomationReadinessAssessment(
            CaseReference("synthetic.csv", "Cases", row, f"ID-{row}", f"Scenario {row}"),
            status, (), 1, 0, 0,
        )
        for row, status in enumerate(AutomationReadinessStatus, start=2)
    )
    result = AutomationReadinessResult(assessments, ())
    app = AppTest.from_string(
        "import streamlit as st\n"
        "from src.qa_analyst.ui.automation_studio_page import _render_readiness\n"
        "_render_readiness(st.session_state['readiness'], st.session_state['readiness'])"
    )
    app.session_state["readiness"] = result
    app.run()
    assert app.exception == []
    assert {metric.label for metric in app.metric} >= {status.value for status in AutomationReadinessStatus}
