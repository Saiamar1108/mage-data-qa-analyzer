"""Offline tests for generated-script URL and host safety policy."""

import pytest

from src.qa_analyst.automation.runtime_guard import (
    RuntimeURLValidationError,
    runtime_url_is_allowed,
    validate_runtime_destination,
)


ALLOWED = (("qa.synthetic.test", None), ("qa-port.synthetic.test", 8443))


def test_runtime_guard_accepts_allowlisted_hosts_and_ports():
    assert runtime_url_is_allowed("https://qa.synthetic.test", ALLOWED)
    assert runtime_url_is_allowed("http://qa.synthetic.test", ALLOWED)
    assert runtime_url_is_allowed("https://qa-port.synthetic.test:8443", ALLOWED)
    assert not runtime_url_is_allowed("https://qa-port.synthetic.test", ALLOWED)
    assert not runtime_url_is_allowed("https://qa-port.synthetic.test:443", ALLOWED)


def test_environment_variable_changed_after_export_is_checked_again():
    with pytest.raises(RuntimeURLValidationError, match="not allowlisted"):
        validate_runtime_destination(
            "https://production.synthetic.test", "/login", ALLOWED,
        )


@pytest.mark.parametrize("url", [
    "https://unlisted.synthetic.test",
    "https://qa.synthetic.test:444",
    "https://production.synthetic.test",
    "https://prod.qa.synthetic.test",
    "file:///tmp/synthetic",
    "javascript:alert(1)",
    "https://user:password@qa.synthetic.test",
    "https://qa.synthetic.test:",
    "https://qa.synthetic.test:99999",
    "https://qa.synthetic.test.evil.synthetic.test",
    "https://qa.synthetic.test\\@evil.synthetic.test",
    "https://qa.synthetic.test/path?token=synthetic",
])
def test_runtime_guard_rejects_unsafe_or_unauthorized_urls(url):
    assert not runtime_url_is_allowed(url, ALLOWED)


def test_runtime_guard_enforces_production_flag_and_final_destination():
    with pytest.raises(RuntimeURLValidationError, match="Production"):
        validate_runtime_destination(
            "https://qa.synthetic.test", "/login", ALLOWED, allow_production=True,
        )
    assert validate_runtime_destination(
        "https://qa.synthetic.test/app/", "/login", ALLOWED,
    ) == "https://qa.synthetic.test/app/login"
    with pytest.raises(RuntimeURLValidationError, match="route is invalid"):
        validate_runtime_destination("https://qa.synthetic.test", "//evil.synthetic.test", ALLOWED)


@pytest.mark.parametrize("route", [
    "https://evil.synthetic.test", "//evil.synthetic.test", "/../outside", "/login?next=evil",
    "/login#fragment", "/login\\\\@evil.synthetic.test", "/login path",
])
def test_route_manipulation_is_rejected_before_navigation(route):
    with pytest.raises(RuntimeURLValidationError):
        validate_runtime_destination("https://qa.synthetic.test", route, ALLOWED)


def test_redirect_destination_is_checked_by_the_same_allowlist():
    # The generated page.route document handler applies this policy to each
    # redirect request before the browser follows it.
    assert runtime_url_is_allowed("https://qa.synthetic.test/next", ALLOWED)
    assert not runtime_url_is_allowed("https://redirected-to-production.synthetic.test/", ALLOWED)
