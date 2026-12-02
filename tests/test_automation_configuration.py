"""Offline validation tests for secure automation configuration registries."""

import json

import pytest

from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    MAX_CONFIGURATION_NESTING_DEPTH,
    approved_test_data_reference_ids,
    empty_automation_configuration,
    load_automation_configuration,
    parse_automation_configuration,
    resolve_environment,
    validate_automation_configuration,
    verified_locator,
)
from src.qa_analyst.automation.configuration_models import (
    AllowedHost,
    AutomationConfiguration,
    BrowserType,
    EnvironmentProfile,
    ExecutionSettings,
    LocatorDefinition,
    LocatorStrategy,
    PageDefinition,
    TestDataReference as DataReference,
    TestDataReferenceType as DataReferenceType,
    VerificationMetadata,
    VerificationStatus,
)


VERIFIED = VerificationMetadata("synthetic-reviewer", "2026-12-02T12:00:00+05:30")


def _profile(environment_id="qa", *, hostname="qa.synthetic.test", variable="QA_BASE_URL"):
    return EnvironmentProfile(
        environment_id=environment_id,
        name=f"Synthetic {environment_id}",
        base_url_environment_variable=variable,
        allowed_hosts=(AllowedHost(hostname),),
        browser=BrowserType.CHROMIUM,
    )


def _page(page_id="auth-login", *, environment_id="qa", screen="Login", status=VerificationStatus.VERIFIED):
    return PageDefinition(
        page_id, screen, environment_id, "/synthetic-login", status,
        VERIFIED if status is VerificationStatus.VERIFIED else None,
    )


def _locator(locator_id="login-submit", *, page_id="auth-login", environment_id="qa",
             status=VerificationStatus.VERIFIED, value="button[data-test='submit']"):
    return LocatorDefinition(
        locator_id, page_id, environment_id, LocatorStrategy.CSS, value,
        status, VERIFIED if status is VerificationStatus.VERIFIED else None,
    )


def _config(*, environments=(), pages=(), locators=(), data_refs=()):
    return AutomationConfiguration(1, tuple(environments), tuple(pages), tuple(locators), tuple(data_refs))


def _payload():
    return {
        "schema_version": 1,
        "environments": [{
            "environment_id": "qa",
            "name": "Synthetic QA",
            "base_url_environment_variable": "QA_BASE_URL",
            "allowed_hosts": [{"hostname": "qa.synthetic.test"}],
            "browser": "chromium",
            "screenshots": {"capture_on_failure": False},
            "execution": {"execution_enabled": False, "allow_production": False},
        }],
        "pages": [{
            "page_id": "auth-login",
            "screen_name": "Login",
            "environment_id": "qa",
            "route_reference": "/synthetic-login",
            "verification_status": "Verified",
            "verification": {"verified_by": "synthetic-reviewer", "verified_at": VERIFIED.verified_at},
        }],
        "locators": [{
            "locator_id": "login-submit",
            "page_id": "auth-login",
            "environment_id": "qa",
            "strategy": "css",
            "value": "button[data-test='submit']",
            "verification_status": "Verified",
            "verification": {"verified_by": "synthetic-reviewer", "verified_at": VERIFIED.verified_at},
        }],
        "test_data_references": [],
    }


def test_empty_registry_is_valid_and_contains_no_application_details():
    config = empty_automation_configuration()
    assert validate_automation_configuration(config).is_valid
    assert config.environments == config.pages == config.locators == config.test_data_references == ()


def test_loads_strict_synthetic_configuration_without_execution(tmp_path):
    path = tmp_path / "automation.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")

    config = load_automation_configuration(path)

    assert config.environments[0].environment_id == "qa"
    assert config.pages[0].page_id == "auth-login"
    assert config.locators[0].locator_id == "login-submit"
    assert config.environments[0].execution.execution_enabled is False
    assert config.environments[0].execution.allow_production is False


def test_multiple_environments_resolve_isolated_hosts_and_variables():
    qa = _profile("qa", hostname="qa.synthetic.test", variable="QA_BASE_URL")
    stage = EnvironmentProfile("stage", "Synthetic stage", "STAGE_BASE_URL",
                               (AllowedHost("stage.synthetic.test"),), browser=BrowserType.FIREFOX)
    config = _config(environments=(qa, stage))
    environment = {"QA_BASE_URL": "https://qa.synthetic.test/app", "STAGE_BASE_URL": "https://stage.synthetic.test/"}

    qa_resolved = resolve_environment(config, "qa", environ=environment)
    stage_resolved = resolve_environment(config, "stage", environ=environment)

    assert qa_resolved.hostname == "qa.synthetic.test"
    assert stage_resolved.hostname == "stage.synthetic.test"
    assert stage_resolved.browser is BrowserType.FIREFOX
    assert qa_resolved.base_url != stage_resolved.base_url
    assert "https://qa.synthetic.test" not in repr(qa_resolved)
    assert "base_url" not in qa_resolved.safe_summary()


def test_missing_base_url_variable_reports_safe_error():
    config = _config(environments=(_profile(),))
    with pytest.raises(AutomationConfigurationError) as error:
        resolve_environment(config, "qa", environ={})
    assert error.value.issues[0].code == "environment_variable_missing"
    assert "QA_BASE_URL" not in str(error.value)


def test_environment_identifier_is_not_echoed_in_resolution_error():
    sensitive_looking_id = "AIza123456789012345678901234"
    config = _config(environments=(_profile(sensitive_looking_id),))
    with pytest.raises(AutomationConfigurationError) as error:
        resolve_environment(config, sensitive_looking_id, environ={})
    assert sensitive_looking_id not in str(error.value) + repr(error.value.issues)


@pytest.mark.parametrize("value", [
    "https://user:secret@qa.synthetic.test/path",
    "https://qa.synthetic.test/path?token=hidden",
    "https://qa.synthetic.test/path#secret",
    "https://other.synthetic.test/path",
    "file:///tmp/synthetic",
    "https://qa.synthetic.test/path with space",
])
def test_unsafe_or_disallowed_url_is_rejected_without_exposure(value):
    config = _config(environments=(_profile(),))
    with pytest.raises(AutomationConfigurationError) as error:
        resolve_environment(config, "qa", environ={"QA_BASE_URL": value})
    details = str(error.value) + repr(error.value.issues)
    assert value not in details
    assert "secret" not in details
    assert "token=hidden" not in details


def test_host_policy_checks_ports_and_allows_only_explicit_nondefault_port():
    config = _config(environments=(EnvironmentProfile(
        "qa", "Synthetic QA", "QA_BASE_URL", (AllowedHost("qa.synthetic.test", 8443),),
    ),))
    accepted = resolve_environment(config, "qa", environ={"QA_BASE_URL": "https://qa.synthetic.test:8443"})
    assert accepted.port == 8443
    with pytest.raises(AutomationConfigurationError) as error:
        resolve_environment(config, "qa", environ={"QA_BASE_URL": "https://qa.synthetic.test"})
    assert error.value.issues[0].code == "host_not_allowed"


def test_duplicate_ids_missing_references_and_invalid_strategy_are_rejected():
    payload = _payload()
    payload["locators"].append(dict(payload["locators"][0]))
    payload["locators"][1]["page_id"] = "missing-page"
    payload["locators"][1]["strategy"] = "xpath"
    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)
    codes = {issue.code for issue in error.value.issues}
    assert {"duplicate_identifier", "missing_page", "invalid_enum"} <= codes
    assert "xpath" not in repr(error.value.issues)


def test_invalid_configuration_shapes_and_unknown_fields_are_rejected():
    with pytest.raises(AutomationConfigurationError) as malformed:
        parse_automation_configuration({"schema_version": 1, "environments": "not-a-list"})
    assert "invalid_array" in {issue.code for issue in malformed.value.issues}

    payload = _payload()
    payload["pages"][0]["screen_selector"] = "synthetic-only"
    with pytest.raises(AutomationConfigurationError) as unknown:
        parse_automation_configuration(payload)
    assert "unknown_field" in {issue.code for issue in unknown.value.issues}
    assert "synthetic-only" not in repr(unknown.value.issues)


def test_unverified_locators_never_eligible_even_when_page_verified():
    config = _config(environments=(_profile(),), pages=(_page(),),
                     locators=(_locator(status=VerificationStatus.UNVERIFIED),))
    assert validate_automation_configuration(config).is_valid
    assert verified_locator(config, "login-submit", page_id="auth-login", environment_id="qa") is None


def test_verified_locators_require_metadata_and_verified_page():
    missing_metadata = _config(environments=(_profile(),), pages=(_page(),),
                               locators=(LocatorDefinition("x", "auth-login", "qa", LocatorStrategy.CSS,
                                                           "button", VerificationStatus.VERIFIED),))
    report = validate_automation_configuration(missing_metadata)
    assert "verification_metadata_required" in {item.code for item in report.issues}

    unverified_page = _config(environments=(_profile(),), pages=(_page(status=VerificationStatus.UNVERIFIED),),
                              locators=(_locator(),))
    report = validate_automation_configuration(unverified_page)
    assert "verified_page_required" in {item.code for item in report.issues}


def test_environment_mismatch_and_missing_page_are_reported():
    config = _config(
        environments=(_profile(),),
        pages=(_page(environment_id="qa"),),
        locators=(_locator(page_id="missing-page", environment_id="qa"),
                  _locator("other", page_id="auth-login", environment_id="unknown")),
    )
    codes = {item.code for item in validate_automation_configuration(config).issues}
    assert "missing_page" in codes
    assert "environment_mismatch" in codes
    assert "missing_environment" in codes


def test_secrets_and_unknown_fields_are_rejected_without_echoing_values():
    payload = _payload()
    payload["password"] = "synthetic-secret-value"
    payload["api_key"] = "AIza123456789012345678901234"
    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)
    details = str(error.value) + repr(error.value.issues)
    assert "secret_value_field_forbidden" in details
    assert "unknown_field" in details
    assert "synthetic-secret-value" not in details
    assert "AIza123456789012345678901234" not in details


def test_direct_registry_validation_scans_free_text_without_echoing_secret():
    config = _config(
        environments=(_profile(),),
        pages=(_page(),),
        locators=(LocatorDefinition(
            "safe-id", "auth-login", "qa", LocatorStrategy.CSS, "button",
            description="password=synthetic-secret-value",
        ),),
    )
    report = validate_automation_configuration(config)
    assert "suspicious_secret_value" in {issue.code for issue in report.issues}
    assert "synthetic-secret-value" not in repr(report.issues)


def test_unknown_field_name_is_not_echoed_when_it_contains_secret_text():
    payload = _payload()
    payload["password=synthetic-secret-value"] = "unused"
    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)
    details = str(error.value) + repr(error.value.issues)
    assert "synthetic-secret-value" not in details
    assert "password=synthetic-secret-value" not in details


def test_nested_untrusted_keys_and_secret_values_are_redacted_from_diagnostics():
    key_sentinel = "synthetic-key-sentinel-6-6-1"
    value_sentinel = "synthetic-value-sentinel-6-6-1"
    payload = _payload()
    payload[f"unknown-{key_sentinel}"] = {
        "nested": [{"token": f"Bearer {value_sentinel}longsyntheticvalue"}],
    }

    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)

    details = str(error.value) + repr(error.value.issues)
    assert "unknown_field" in details
    assert "secret_value_field_forbidden" in details
    assert "suspicious_secret_value" in details
    assert key_sentinel not in details
    assert value_sentinel not in details


def test_excessive_nesting_returns_structured_validation_failure():
    payload = _payload()
    nested = {}
    cursor = nested
    for _ in range(MAX_CONFIGURATION_NESTING_DEPTH + 1000):
        child = {}
        cursor["untrusted"] = child
        cursor = child
    payload["unexpected"] = nested

    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)

    issue = next(item for item in error.value.issues if item.code == "maximum_nesting_depth_exceeded")
    details = str(error.value) + repr(error.value.issues)
    assert issue.field_path == "configuration"
    assert "maximum nesting depth" in issue.message
    assert "RecursionError" not in details
    assert "untrusted" not in details


def test_excessively_nested_json_file_returns_structured_validation_failure(tmp_path):
    path = tmp_path / "deep-configuration.json"
    depth = 1200
    path.write_text(
        '{"schema_version":1,"unexpected":' + "[" * depth + "0" + "]" * depth + "}",
        encoding="utf-8",
    )

    with pytest.raises(AutomationConfigurationError) as error:
        load_automation_configuration(path)

    assert error.value.issues[0].code == "maximum_nesting_depth_exceeded"
    assert error.value.issues[0].field_path == "configuration"
    assert "RecursionError" not in repr(error.value.issues)


def test_existing_configuration_with_environment_page_locator_and_test_data_parses():
    payload = _payload()
    payload["test_data_references"] = [{
        "reference_id": "synthetic-fixture-ref",
        "environment_id": "qa",
        "reference_type": "fixture",
        "reference": "fixtures/synthetic.json",
        "approved": True,
        "approval": {"verified_by": "synthetic-reviewer", "verified_at": VERIFIED.verified_at},
        "description": "Synthetic fixture reference",
    }]

    config = parse_automation_configuration(payload)

    assert config.environments[0].environment_id == "qa"
    assert config.pages[0].page_id == "auth-login"
    assert config.locators[0].locator_id == "login-submit"
    assert config.test_data_references[0].reference_id == "synthetic-fixture-ref"


def test_duplicate_json_fields_and_invalid_json_are_reported_safely(tmp_path):
    path = tmp_path / "automation.json"
    path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
    with pytest.raises(AutomationConfigurationError) as duplicate_error:
        load_automation_configuration(path)
    assert duplicate_error.value.issues[0].code == "duplicate_object_key"

    path.write_text('{broken}', encoding="utf-8")
    with pytest.raises(AutomationConfigurationError) as invalid_error:
        load_automation_configuration(path)
    assert invalid_error.value.issues[0].code == "invalid_json"
    assert "broken" not in str(invalid_error.value)


def test_execution_enablement_is_rejected_and_never_loaded_as_true():
    payload = _payload()
    payload["environments"][0]["execution"] = {"execution_enabled": True, "allow_production": True}
    with pytest.raises(AutomationConfigurationError) as error:
        parse_automation_configuration(payload)
    assert "execution_disabled" in {item.code for item in error.value.issues}
    assert "true" not in str(error.value).casefold()


def test_approved_test_data_is_reference_only_and_environment_scoped():
    reference = DataReference(
        "synthetic-user-fixture", "qa", DataReferenceType.FIXTURE,
        "fixtures/synthetic-user.json", True, VERIFIED,
    )
    config = _config(environments=(_profile(),), data_refs=(reference,))
    assert validate_automation_configuration(config).is_valid
    assert approved_test_data_reference_ids(config, "qa") == frozenset({"synthetic-user-fixture"})
    assert approved_test_data_reference_ids(config, "other") == frozenset()
    assert not hasattr(reference, "value")


@pytest.mark.parametrize("reference", ["../../outside.json", "/absolute/fixture.json"])
def test_unsafe_fixture_path_is_rejected(reference):
    config = _config(environments=(_profile(),), data_refs=(DataReference(
        "fixture-id", "qa", DataReferenceType.FIXTURE, reference,
    ),))
    assert "unsafe_fixture_reference" in {
        item.code for item in validate_automation_configuration(config).issues
    }


def test_environment_variable_test_data_reference_stores_name_only():
    reference = DataReference(
        "synthetic-password-ref", "qa", DataReferenceType.ENVIRONMENT_VARIABLE,
        "QA_SYNTHETIC_PASSWORD", True, VERIFIED,
    )
    config = _config(environments=(_profile(),), data_refs=(reference,))
    assert validate_automation_configuration(config).is_valid
    assert approved_test_data_reference_ids(config, "qa") == frozenset({"synthetic-password-ref"})
    assert reference.reference not in approved_test_data_reference_ids(config, "qa")


def test_role_locator_requires_accessible_name_and_page_routes_are_relative():
    role_locator = LocatorDefinition("role-submit", "auth-login", "qa", LocatorStrategy.ROLE,
                                     "button", VerificationStatus.VERIFIED, VERIFIED)
    bad_page = PageDefinition("bad-page", "Login", "qa", "https://elsewhere.synthetic.test")
    config = _config(environments=(_profile(),), pages=(_page(), bad_page), locators=(role_locator,))
    codes = {item.code for item in validate_automation_configuration(config).issues}
    assert "accessible_name_required" in codes
    assert "invalid_route_reference" in codes
