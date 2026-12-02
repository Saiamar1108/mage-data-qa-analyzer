"""Integration tests for the verified registry to Phase 6.1 readiness adapter."""

from copy import deepcopy
from dataclasses import replace

import pytest

from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    validate_automation_configuration,
)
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
    AutomationReadinessStatus,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
)
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.automation.readiness_adapter import (
    build_readiness_context,
    build_readiness_contexts,
)
from tests.test_automation_configuration import VERIFIED
from tests.test_automation_readiness import _standardized_case, _approved_queue


def _configuration(*, locator_status=VerificationStatus.VERIFIED, page_screen="Users"):
    profile = EnvironmentProfile(
        "qa", "Synthetic QA", "QA_BASE_URL", (AllowedHost("qa.synthetic.test"),),
    )
    page = PageDefinition(
        "users-page", page_screen, "qa", "/synthetic-users", VerificationStatus.VERIFIED, VERIFIED,
    )
    user_locator = LocatorDefinition(
        "username-input", "users-page", "qa", LocatorStrategy.LABEL, "Synthetic username",
        locator_status, VERIFIED if locator_status is VerificationStatus.VERIFIED else None,
    )
    button_locator = LocatorDefinition(
        "login-button", "users-page", "qa", LocatorStrategy.CSS, "button[data-test='synthetic-login']",
        locator_status, VERIFIED if locator_status is VerificationStatus.VERIFIED else None,
    )
    return AutomationConfiguration(1, (profile,), (page,), (user_locator, button_locator))


def _steps():
    return (
        StepReadinessEvidence(1, "1. Open sign-in page", ReadinessAction.NAVIGATE),
        StepReadinessEvidence(2, "2. Enter username", ReadinessAction.FILL,
                              locator_name="username-input", locator_verified=False),
        StepReadinessEvidence(3, "3. Select Sign in", ReadinessAction.CLICK,
                              locator_name="login-button", locator_verified=False),
    )


def _env():
    return {"QA_BASE_URL": "https://qa.synthetic.test/app"}


def test_verified_registry_builds_safe_phase61_context_and_ready_result(tmp_path):
    case = _standardized_case()
    before_values = deepcopy(case.original_values)
    before_data = deepcopy(case.original_data)
    context = build_readiness_context(
        case, _configuration(), environment_id="qa", page_id="users-page",
        step_evidence=_steps(), test_data_required=False, environ=_env(),
    )
    queue, _items = _approved_queue(tmp_path, [case])
    identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)

    result = assess_automation_readiness([case], queue, contexts={identity: context})

    assert result.assessments[0].status is AutomationReadinessStatus.READY
    assert [step.locator_verified for step in context.step_evidence] == [None, True, True]
    assert "https://qa.synthetic.test/app" not in repr(result.assessments[0].findings)
    assert "https://qa.synthetic.test/app" not in repr(context)
    assert case.original_values == before_values
    assert case.original_data == before_data


def test_unverified_registry_locator_overrides_caller_claim_and_blocks_readiness(tmp_path):
    case = _standardized_case()
    context = build_readiness_context(
        case, _configuration(locator_status=VerificationStatus.UNVERIFIED),
        environment_id="qa", page_id="users-page", step_evidence=_steps(),
        test_data_required=False, environ=_env(),
    )
    queue, _items = _approved_queue(tmp_path, [case])
    identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)

    result = assess_automation_readiness([case], queue, contexts={identity: context})

    assert context.step_evidence[1].locator_verified is False
    assert result.assessments[0].status is AutomationReadinessStatus.NEEDS_CONFIGURATION
    assert {item.code for item in result.assessments[0].blockers} >= {"locator_unverified"}


def test_environment_page_and_screen_mismatches_are_rejected_safely():
    case = _standardized_case()
    with pytest.raises(AutomationConfigurationError) as error:
        build_readiness_context(
            case, _configuration(), environment_id="other", page_id="users-page",
            step_evidence=_steps(), test_data_required=False, environ=_env(),
        )
    assert "qa.synthetic.test" not in str(error.value)

    with pytest.raises(AutomationConfigurationError) as mismatch:
        build_readiness_context(
            case, _configuration(page_screen="Different Screen"), environment_id="qa",
            page_id="users-page", step_evidence=_steps(), test_data_required=False, environ=_env(),
        )
    assert mismatch.value.issues[0].code == "screen_mismatch"
    assert "Different Screen" not in str(mismatch.value)


def test_unverified_page_is_not_accepted_by_readiness_adapter():
    case = _standardized_case()
    config = _configuration()
    config = replace(config, pages=(replace(config.pages[0], verification_status=VerificationStatus.UNVERIFIED,
                                            verification=None),))
    with pytest.raises(AutomationConfigurationError) as error:
        build_readiness_context(
            case, config, environment_id="qa", page_id="users-page", step_evidence=_steps(),
            test_data_required=False, environ=_env(),
        )
    assert error.value.issues[0].code == "verified_page_required"


def test_row_identity_keeps_same_case_id_contexts_separate(tmp_path):
    first = _standardized_case(row=2, test_case_id="DUP")
    second = _standardized_case(row=3, test_case_id="DUP")
    config = _configuration()
    page_map = {
        SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number): "users-page"
        for case in (first, second)
    }
    step_map = {identity: _steps() for identity in page_map}

    contexts = build_readiness_contexts(
        [first, second], config, environment_id="qa", page_id_by_source=page_map,
        step_evidence_by_source=step_map, test_data_required_by_source={identity: False for identity in page_map},
        environ=_env(),
    )
    queue, _items = _approved_queue(tmp_path, [first, second])
    result = assess_automation_readiness([first, second], queue, contexts=contexts)

    assert len(contexts) == 2
    assert len(result.assessments) == 2
    assert {item.source_reference.original_row_number for item in result.assessments} == {2, 3}


def test_duplicate_source_identity_is_rejected_by_context_builder():
    first = _standardized_case(row=2)
    duplicate = replace(first)
    identity = SourceIdentity(first.source_filename, first.worksheet_name, first.excel_row_number)
    with pytest.raises(AutomationConfigurationError) as error:
        build_readiness_contexts(
            [first, duplicate], _configuration(), environment_id="qa",
            page_id_by_source={identity: "users-page"},
            step_evidence_by_source={identity: _steps()},
            test_data_required_by_source={identity: False}, environ=_env(),
        )
    assert error.value.issues[0].code == "duplicate_source_identity"


def test_page_registry_supports_multiple_verified_screens_in_one_environment():
    config = _configuration()
    second_page = PageDefinition("profile-page", "Profile", "qa", "/synthetic-profile",
                                 VerificationStatus.VERIFIED, VERIFIED)
    second_locator = LocatorDefinition("profile-title", "profile-page", "qa", LocatorStrategy.TEXT,
                                       "Synthetic profile title", VerificationStatus.VERIFIED, VERIFIED)
    config = replace(config, pages=(*config.pages, second_page), locators=(*config.locators, second_locator))
    assert validate_automation_configuration(config).is_valid
