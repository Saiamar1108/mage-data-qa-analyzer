"""Strict, secret-safe loading and validation for automation configuration."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from enum import Enum
from pathlib import Path, PurePosixPath
import re
from collections.abc import Mapping
from typing import Any, TypeVar
from urllib.parse import urlsplit

from config.settings import load_environment
from src.qa_analyst.automation.models import ReadinessAction
from src.qa_analyst.automation.configuration_models import (
    ActionDataParameter,
    ActionDataReference,
    AllowedHost,
    AutomationConfiguration,
    BrowserType,
    EnvironmentProfile,
    ExecutionSettings,
    LocatorDefinition,
    LocatorStrategy,
    PageDefinition,
    ScreenshotConfiguration,
    TestDataReference,
    TestDataReferenceType,
    VerificationMetadata,
    VerificationStatus,
)


MAX_CONFIGURATION_BYTES = 1_048_576
# Maximum number of nested object/list levels accepted while scanning input.
# The root value is depth 0; a child at depth 33 is rejected.
MAX_CONFIGURATION_NESTING_DEPTH = 32
_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_ENVIRONMENT_VARIABLE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SECRET_KEY_NAMES = frozenset({
    "password", "passwd", "apikey", "token", "accesstoken", "refreshtoken",
    "secret", "secretvalue", "credential", "credentials", "privatekey",
})
_CONFIGURATION_FIELD_NAMES = frozenset({
    "schema_version", "environments", "pages", "locators", "test_data_references", "action_data_references",
    "environment_id", "name", "base_url_environment_variable", "allowed_hosts", "hostname", "port",
    "browser", "screenshots", "capture_on_failure", "output_directory", "execution",
    "execution_enabled", "allow_production", "headless", "action_timeout_ms",
    "navigation_timeout_ms", "max_workers", "page_id", "screen_name", "route_reference",
    "verification_status", "verification", "verified_by", "verified_at", "locator_id",
    "strategy", "value", "accessible_name", "description", "reference_id", "reference_type",
    "reference", "approved", "approval",
    "binding_id", "source_filename", "worksheet_name", "excel_row_number", "approved_snapshot_hash",
    "step_number", "action", "parameter", "test_data_reference_id",
})
_SUSPICIOUS_SECRET_VALUE = re.compile(
    r"(?i)(?:\bBearer\s+[A-Za-z0-9._~+/=-]{12,}|\bAIza[0-9A-Za-z_-]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:password|passwd|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*\S+|"
    r"https?://[^/@:\s]+:[^/@\s]+@)"
)
_T = TypeVar("_T", bound=Enum)


@dataclass(frozen=True)
class ConfigurationIssue:
    """Safe validation issue; never includes a submitted value."""

    code: str
    field_path: str
    message: str


@dataclass(frozen=True)
class ConfigurationValidationReport:
    issues: tuple[ConfigurationIssue, ...] = ()

    @property
    def is_valid(self) -> bool:
        return not self.issues


class AutomationConfigurationError(ValueError):
    """Configuration failure with sanitized, structured issues."""

    def __init__(self, issues: tuple[ConfigurationIssue, ...]):
        self.issues = issues
        super().__init__(f"Automation configuration is invalid or unavailable ({len(issues)} issue(s)).")


@dataclass(frozen=True)
class ResolvedEnvironment:
    """Resolved runtime URL kept out of repr and safe summaries."""

    environment_id: str
    base_url: str = field(repr=False)
    hostname: str
    port: int | None
    browser: BrowserType
    screenshots: ScreenshotConfiguration
    execution: ExecutionSettings

    def safe_summary(self) -> dict[str, str | int | None | bool]:
        """Return diagnostics without the URL, credentials, or secret values."""
        return {
            "environment_id": self.environment_id,
            "hostname": self.hostname,
            "port": self.port,
            "browser": self.browser.value,
            "execution_enabled": False,
        }


class _DuplicateJSONKey(ValueError):
    pass


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKey
        result[key] = value
    return result


def _secret_key(key: object) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", str(key).casefold())
    return compact in _SECRET_KEY_NAMES


def _scan_secret_exposure(
    value: Any,
    path: str,
    issues: list[ConfigurationIssue],
    *,
    depth: int = 0,
) -> None:
    """Find credential-like input using only schema-safe diagnostic paths."""
    if depth > MAX_CONFIGURATION_NESTING_DEPTH:
        issues.append(ConfigurationIssue(
            "maximum_nesting_depth_exceeded",
            "configuration",
            f"Configuration exceeds the maximum nesting depth of {MAX_CONFIGURATION_NESTING_DEPTH}.",
        ))
        return
    if isinstance(value, Mapping):
        for key, child in value.items():
            is_secret_key = isinstance(key, str) and _secret_key(key)
            if is_secret_key:
                child_path = f"{path}.[credential-field]" if path else "[credential-field]"
            else:
                # Unknown input keys must never become diagnostics. Retain
                # useful paths only for names from the configuration schema.
                safe_key = key if isinstance(key, str) and key in _CONFIGURATION_FIELD_NAMES else "[unknown-field]"
                child_path = f"{path}.{safe_key}" if path else safe_key
            if is_secret_key:
                issues.append(ConfigurationIssue(
                    "secret_value_field_forbidden", child_path,
                    "Credential values are not allowed in automation configuration; use an environment or secret-store reference.",
                ))
            _scan_secret_exposure(child, child_path, issues, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _scan_secret_exposure(child, f"{path}[{index}]", issues, depth=depth + 1)
    elif isinstance(value, str) and _SUSPICIOUS_SECRET_VALUE.search(value):
        issues.append(ConfigurationIssue(
            "suspicious_secret_value", path,
            "A value resembles a credential or private key and is not accepted.",
        ))


def _mapping(value: Any, path: str, allowed: set[str], issues: list[ConfigurationIssue]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        issues.append(ConfigurationIssue("invalid_object", path, "Expected an object."))
        return {}
    for key in value:
        if key not in allowed:
            # Do not copy an untrusted key into diagnostics: malformed JSON can
            # use a secret as a field name, which must never be echoed.
            issues.append(ConfigurationIssue("unknown_field", path or "configuration",
                                             "Unknown configuration field."))
    return value


def _string(data: Mapping[str, Any], key: str, path: str, issues: list[ConfigurationIssue],
            *, required: bool = True, default: str | None = None) -> str | None:
    value = data.get(key, default)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        issues.append(ConfigurationIssue("invalid_string", f"{path}.{key}", "Expected a string."))
        return "" if required else None
    if required and not value.strip():
        issues.append(ConfigurationIssue("empty_value", f"{path}.{key}", "Value must not be empty."))
    return value


def _boolean(data: Mapping[str, Any], key: str, path: str, issues: list[ConfigurationIssue],
             default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        issues.append(ConfigurationIssue("invalid_boolean", f"{path}.{key}", "Expected a boolean."))
        return default
    return value


def _integer(data: Mapping[str, Any], key: str, path: str, issues: list[ConfigurationIssue],
             default: int) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        issues.append(ConfigurationIssue("invalid_integer", f"{path}.{key}", "Expected an integer."))
        return default
    return value


def _enum(enum_type: type[_T], value: Any, path: str, issues: list[ConfigurationIssue], default: _T) -> _T:
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        issues.append(ConfigurationIssue("invalid_enum", path, "Value is not one of the supported options."))
        return default


def _verification(data: Mapping[str, Any], key: str, path: str,
                  issues: list[ConfigurationIssue]) -> VerificationMetadata | None:
    if key not in data or data[key] is None:
        return None
    item = _mapping(data[key], f"{path}.{key}", {"verified_by", "verified_at"}, issues)
    verified_by = _string(item, "verified_by", f"{path}.{key}", issues)
    verified_at = _string(item, "verified_at", f"{path}.{key}", issues)
    return VerificationMetadata(verified_by or "", verified_at or "")


def _parse_profile(value: Any, index: int, issues: list[ConfigurationIssue]) -> EnvironmentProfile:
    path = f"environments[{index}]"
    item = _mapping(value, path, {"environment_id", "name", "base_url_environment_variable", "allowed_hosts",
                                  "browser", "screenshots", "execution"}, issues)
    environment_id = _string(item, "environment_id", path, issues) or ""
    name = _string(item, "name", path, issues) or ""
    url_variable = _string(item, "base_url_environment_variable", path, issues) or ""
    raw_hosts = item.get("allowed_hosts", [])
    if not isinstance(raw_hosts, list):
        issues.append(ConfigurationIssue("invalid_array", f"{path}.allowed_hosts", "Expected a list."))
        raw_hosts = []
    hosts: list[AllowedHost] = []
    for host_index, raw_host in enumerate(raw_hosts):
        host_path = f"{path}.allowed_hosts[{host_index}]"
        host = _mapping(raw_host, host_path, {"hostname", "port"}, issues)
        hostname = _string(host, "hostname", host_path, issues) or ""
        port = host.get("port")
        if port is not None and (not isinstance(port, int) or isinstance(port, bool)):
            issues.append(ConfigurationIssue("invalid_integer", f"{host_path}.port", "Expected an integer port."))
            port = None
        hosts.append(AllowedHost(hostname, port))

    browser = _enum(BrowserType, item.get("browser", BrowserType.CHROMIUM.value), f"{path}.browser", issues,
                    BrowserType.CHROMIUM)
    screenshot_data = _mapping(item.get("screenshots", {}), f"{path}.screenshots",
                               {"capture_on_failure", "output_directory"}, issues)
    screenshots = ScreenshotConfiguration(
        capture_on_failure=_boolean(screenshot_data, "capture_on_failure", f"{path}.screenshots", issues, False),
        output_directory=_string(screenshot_data, "output_directory", f"{path}.screenshots", issues,
                                 default="output/automation_artifacts/screenshots") or "",
    )
    execution_data = _mapping(item.get("execution", {}), f"{path}.execution",
                              {"execution_enabled", "allow_production", "headless", "action_timeout_ms",
                               "navigation_timeout_ms", "max_workers"}, issues)
    execution_enabled = _boolean(execution_data, "execution_enabled", f"{path}.execution", issues, False)
    allow_production = _boolean(execution_data, "allow_production", f"{path}.execution", issues, False)
    if execution_enabled or allow_production:
        issues.append(ConfigurationIssue("execution_disabled", f"{path}.execution",
                                          "Browser execution and production targeting must remain disabled."))
    execution = ExecutionSettings(
        execution_enabled=False,
        allow_production=False,
        headless=_boolean(execution_data, "headless", f"{path}.execution", issues, True),
        action_timeout_ms=_integer(execution_data, "action_timeout_ms", f"{path}.execution", issues, 30_000),
        navigation_timeout_ms=_integer(execution_data, "navigation_timeout_ms", f"{path}.execution", issues, 30_000),
        max_workers=_integer(execution_data, "max_workers", f"{path}.execution", issues, 1),
    )
    return EnvironmentProfile(environment_id, name, url_variable, tuple(hosts), browser, screenshots, execution)


def _parse_page(value: Any, index: int, issues: list[ConfigurationIssue]) -> PageDefinition:
    path = f"pages[{index}]"
    item = _mapping(value, path, {"page_id", "screen_name", "environment_id", "route_reference",
                                  "verification_status", "verification"}, issues)
    status = _enum(VerificationStatus, item.get("verification_status", VerificationStatus.UNVERIFIED.value),
                   f"{path}.verification_status", issues, VerificationStatus.UNVERIFIED)
    return PageDefinition(
        page_id=_string(item, "page_id", path, issues) or "",
        screen_name=_string(item, "screen_name", path, issues) or "",
        environment_id=_string(item, "environment_id", path, issues) or "",
        route_reference=_string(item, "route_reference", path, issues, required=False),
        verification_status=status,
        verification=_verification(item, "verification", path, issues),
    )


def _parse_locator(value: Any, index: int, issues: list[ConfigurationIssue]) -> LocatorDefinition:
    path = f"locators[{index}]"
    item = _mapping(value, path, {"locator_id", "page_id", "environment_id", "strategy", "value",
                                  "verification_status", "verification", "accessible_name", "description"}, issues)
    status = _enum(VerificationStatus, item.get("verification_status", VerificationStatus.UNVERIFIED.value),
                   f"{path}.verification_status", issues, VerificationStatus.UNVERIFIED)
    strategy = _enum(LocatorStrategy, item.get("strategy"), f"{path}.strategy", issues, LocatorStrategy.CSS)
    return LocatorDefinition(
        locator_id=_string(item, "locator_id", path, issues) or "",
        page_id=_string(item, "page_id", path, issues) or "",
        environment_id=_string(item, "environment_id", path, issues) or "",
        strategy=strategy,
        value=_string(item, "value", path, issues) or "",
        verification_status=status,
        verification=_verification(item, "verification", path, issues),
        accessible_name=_string(item, "accessible_name", path, issues, required=False),
        description=_string(item, "description", path, issues, required=False),
    )


def _parse_test_data(value: Any, index: int, issues: list[ConfigurationIssue]) -> TestDataReference:
    path = f"test_data_references[{index}]"
    item = _mapping(value, path, {"reference_id", "environment_id", "reference_type", "reference",
                                  "approved", "approval", "description"}, issues)
    ref_type = _enum(TestDataReferenceType, item.get("reference_type"), f"{path}.reference_type", issues,
                     TestDataReferenceType.FIXTURE)
    return TestDataReference(
        reference_id=_string(item, "reference_id", path, issues) or "",
        environment_id=_string(item, "environment_id", path, issues) or "",
        reference_type=ref_type,
        reference=_string(item, "reference", path, issues) or "",
        approved=_boolean(item, "approved", path, issues, False),
        approval=_verification(item, "approval", path, issues),
        description=_string(item, "description", path, issues, required=False),
    )


def _parse_action_data(value: Any, index: int, issues: list[ConfigurationIssue]) -> ActionDataReference:
    path = f"action_data_references[{index}]"
    item = _mapping(value, path, {
        "binding_id", "source_filename", "worksheet_name", "excel_row_number", "approved_snapshot_hash",
        "step_number", "action", "parameter", "test_data_reference_id", "environment_id", "approved", "approval",
    }, issues)
    action = _enum(ReadinessAction, item.get("action"), f"{path}.action", issues, ReadinessAction.FILL)
    parameter = _enum(ActionDataParameter, item.get("parameter"), f"{path}.parameter", issues,
                      ActionDataParameter.INPUT_VALUE)
    row = item.get("excel_row_number", 0)
    if not isinstance(row, int) or isinstance(row, bool):
        issues.append(ConfigurationIssue("invalid_integer", f"{path}.excel_row_number", "Expected an integer row number."))
        row = 0
    step = item.get("step_number", 0)
    if not isinstance(step, int) or isinstance(step, bool):
        issues.append(ConfigurationIssue("invalid_integer", f"{path}.step_number", "Expected an integer step number."))
        step = 0
    return ActionDataReference(
        binding_id=_string(item, "binding_id", path, issues) or "",
        source_filename=_string(item, "source_filename", path, issues) or "",
        worksheet_name=_string(item, "worksheet_name", path, issues) or "",
        excel_row_number=row,
        approved_snapshot_hash=_string(item, "approved_snapshot_hash", path, issues) or "",
        step_number=step,
        action=action,
        parameter=parameter,
        test_data_reference_id=_string(item, "test_data_reference_id", path, issues) or "",
        environment_id=_string(item, "environment_id", path, issues) or "",
        approved=_boolean(item, "approved", path, issues, False),
        approval=_verification(item, "approval", path, issues),
    )


def parse_automation_configuration(data: Any) -> AutomationConfiguration:
    """Parse strict JSON-compatible input with sanitized, depth-bounded diagnostics."""
    issues: list[ConfigurationIssue] = []
    try:
        _scan_secret_exposure(data, "", issues)
    except RecursionError:
        # Preserve the public structured-error contract even for pathological
        # Mapping implementations or interpreter recursion-limit changes.
        issues.append(ConfigurationIssue(
            "maximum_nesting_depth_exceeded",
            "configuration",
            f"Configuration exceeds the maximum nesting depth of {MAX_CONFIGURATION_NESTING_DEPTH}.",
        ))
    root = _mapping(data, "", {"schema_version", "environments", "pages", "locators", "test_data_references",
                                "action_data_references"}, issues)
    schema_version = _integer(root, "schema_version", "", issues, 1)
    collections: dict[str, list[Any]] = {}
    for key in ("environments", "pages", "locators", "test_data_references", "action_data_references"):
        value = root.get(key, [])
        if not isinstance(value, list):
            issues.append(ConfigurationIssue("invalid_array", key, "Expected a list."))
            collections[key] = []
        else:
            collections[key] = value
    environments = tuple(_parse_profile(value, index, issues) for index, value in enumerate(collections["environments"]))
    pages = tuple(_parse_page(value, index, issues) for index, value in enumerate(collections["pages"]))
    locators = tuple(_parse_locator(value, index, issues) for index, value in enumerate(collections["locators"]))
    test_data = tuple(_parse_test_data(value, index, issues)
                      for index, value in enumerate(collections["test_data_references"]))
    action_data = tuple(_parse_action_data(value, index, issues)
                        for index, value in enumerate(collections["action_data_references"]))
    if schema_version != 1:
        issues.append(ConfigurationIssue("unsupported_schema_version", "schema_version",
                                          "Only configuration schema version 1 is supported."))
    report = validate_automation_configuration(AutomationConfiguration(
        schema_version, environments, pages, locators, test_data, action_data,
    ))
    issues.extend(report.issues)
    if issues:
        raise AutomationConfigurationError(_deduplicate_issues(issues))
    return AutomationConfiguration(schema_version, environments, pages, locators, test_data, action_data)


def _safe_hostname(hostname: str) -> str | None:
    if not isinstance(hostname, str):
        return None
    value = hostname.strip().rstrip(".")
    if not value or "*" in value or "/" in value or "@" in value:
        return None
    try:
        import ipaddress
        normalized = ipaddress.ip_address(value).compressed.casefold()
    except ValueError:
        try:
            normalized = value.encode("idna").decode("ascii").casefold()
        except UnicodeError:
            return None
    if len(normalized) > 253:
        return None
    if ":" not in normalized:
        parts = normalized.split(".")
        if any(not part or len(part) > 63 or not re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part
        ) for part in parts):
            return None
    return normalized


def _valid_timestamp(value: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (TypeError, ValueError):
        return False


def _metadata_valid(metadata: VerificationMetadata | None) -> bool:
    return bool(
        metadata
        and isinstance(metadata.verified_by, str)
        and metadata.verified_by.strip()
        and _valid_timestamp(metadata.verified_at)
    )


def _add_duplicate_issues(items: tuple[Any, ...], attribute: str, path: str,
                          issues: list[ConfigurationIssue]) -> None:
    seen: set[str] = set()
    for index, item in enumerate(items):
        identifier = getattr(item, attribute)
        if not isinstance(identifier, str) or not _ID_PATTERN.fullmatch(identifier):
            issues.append(ConfigurationIssue("invalid_identifier", f"{path}[{index}].{attribute}",
                                             "Identifier format is invalid."))
        if identifier in seen:
            issues.append(ConfigurationIssue("duplicate_identifier", f"{path}[{index}].{attribute}",
                                             "Identifier must be unique within this registry."))
        seen.add(identifier)


def _validate_route(route: str | None) -> bool:
    if route is None:
        return True
    if not route.strip() or "?" in route or "#" in route:
        return False
    try:
        parsed = urlsplit(route)
        path = PurePosixPath(route)
        return not parsed.scheme and not parsed.netloc and route.startswith("/") and ".." not in path.parts
    except ValueError:
        return False


def validate_automation_configuration(config: AutomationConfiguration) -> ConfigurationValidationReport:
    """Validate registry structure, references, host policies, and safe defaults."""
    issues: list[ConfigurationIssue] = []
    _scan_secret_exposure(asdict(config), "", issues)
    if config.schema_version != 1:
        issues.append(ConfigurationIssue("unsupported_schema_version", "schema_version", "Only schema version 1 is supported."))
    _add_duplicate_issues(config.environments, "environment_id", "environments", issues)
    _add_duplicate_issues(config.pages, "page_id", "pages", issues)
    _add_duplicate_issues(config.locators, "locator_id", "locators", issues)
    _add_duplicate_issues(config.test_data_references, "reference_id", "test_data_references", issues)
    _add_duplicate_issues(config.action_data_references, "binding_id", "action_data_references", issues)

    environments = {item.environment_id: item for item in config.environments}
    pages = {item.page_id: item for item in config.pages}
    for index, profile in enumerate(config.environments):
        path = f"environments[{index}]"
        if not isinstance(profile.name, str) or not profile.name.strip():
            issues.append(ConfigurationIssue("empty_value", f"{path}.name", "Environment name must not be empty."))
        if (not isinstance(profile.base_url_environment_variable, str)
                or not _ENVIRONMENT_VARIABLE_PATTERN.fullmatch(profile.base_url_environment_variable)):
            issues.append(ConfigurationIssue("invalid_environment_variable_reference", f"{path}.base_url_environment_variable",
                                             "Expected an environment variable name, not a URL or secret value."))
        if not isinstance(profile.browser, BrowserType):
            issues.append(ConfigurationIssue("invalid_browser", f"{path}.browser", "Browser choice is unsupported."))
        if not profile.allowed_hosts:
            issues.append(ConfigurationIssue("allowed_hosts_required", f"{path}.allowed_hosts",
                                             "At least one exact allowed host is required."))
        for host_index, allowed_host in enumerate(profile.allowed_hosts):
            if not isinstance(allowed_host, AllowedHost):
                issues.append(ConfigurationIssue("invalid_allowed_host", f"{path}.allowed_hosts[{host_index}]",
                                                 "Allowed host entry has an invalid structure."))
                continue
            host_path = f"{path}.allowed_hosts[{host_index}]"
            if _safe_hostname(allowed_host.hostname) is None:
                issues.append(ConfigurationIssue("invalid_allowed_host", f"{host_path}.hostname",
                                                 "Allowed hosts must be exact hostnames without schemes or wildcards."))
            if allowed_host.port is not None and (
                not isinstance(allowed_host.port, int) or isinstance(allowed_host.port, bool)
                or not 1 <= allowed_host.port <= 65535
            ):
                issues.append(ConfigurationIssue("invalid_port", f"{host_path}.port", "Port must be between 1 and 65535."))
        if profile.execution.execution_enabled or profile.execution.allow_production:
            issues.append(ConfigurationIssue("execution_disabled", f"{path}.execution",
                                             "Execution and production targeting are disabled in this phase."))
        if profile.execution.action_timeout_ms < 1 or profile.execution.navigation_timeout_ms < 1 or profile.execution.max_workers < 1:
            issues.append(ConfigurationIssue("invalid_execution_settings", f"{path}.execution",
                                             "Timeout and worker settings must be positive."))
        screenshot_directory = profile.screenshots.output_directory
        screenshot_path = PurePosixPath(screenshot_directory) if isinstance(screenshot_directory, str) else PurePosixPath("..")
        if screenshot_path.is_absolute() or ".." in screenshot_path.parts:
            issues.append(ConfigurationIssue("unsafe_screenshot_path", f"{path}.screenshots.output_directory",
                                             "Screenshot output must be a safe relative path."))

    for index, page in enumerate(config.pages):
        path = f"pages[{index}]"
        if not isinstance(page.screen_name, str) or not page.screen_name.strip():
            issues.append(ConfigurationIssue("empty_value", f"{path}.screen_name", "Screen name must not be empty."))
        if not isinstance(page.verification_status, VerificationStatus):
            issues.append(ConfigurationIssue("invalid_verification_status", f"{path}.verification_status",
                                             "Page verification status is unsupported."))
        if page.environment_id not in environments:
            issues.append(ConfigurationIssue("missing_environment", f"{path}.environment_id",
                                             "Page references an unknown environment."))
        if not _validate_route(page.route_reference):
            issues.append(ConfigurationIssue("invalid_route_reference", f"{path}.route_reference",
                                             "Route must be a safe relative path without query or fragment data."))
        if page.verification_status is VerificationStatus.VERIFIED and not _metadata_valid(page.verification):
            issues.append(ConfigurationIssue("verification_metadata_required", f"{path}.verification",
                                             "Verified pages require an owner and timezone-aware timestamp."))

    for index, locator in enumerate(config.locators):
        path = f"locators[{index}]"
        if not isinstance(locator.strategy, LocatorStrategy):
            issues.append(ConfigurationIssue("invalid_locator_strategy", f"{path}.strategy",
                                             "Locator strategy is unsupported."))
        if not isinstance(locator.verification_status, VerificationStatus):
            issues.append(ConfigurationIssue("invalid_verification_status", f"{path}.verification_status",
                                             "Locator verification status is unsupported."))
        page = pages.get(locator.page_id)
        if page is None:
            issues.append(ConfigurationIssue("missing_page", f"{path}.page_id", "Locator references an unknown page."))
        elif locator.environment_id != page.environment_id:
            issues.append(ConfigurationIssue("environment_mismatch", f"{path}.environment_id",
                                             "Locator environment must match its page environment."))
        if locator.environment_id not in environments:
            issues.append(ConfigurationIssue("missing_environment", f"{path}.environment_id",
                                             "Locator references an unknown environment."))
        if not isinstance(locator.value, str) or not locator.value.strip():
            issues.append(ConfigurationIssue("empty_value", f"{path}.value", "Locator value must not be empty."))
        if locator.strategy is LocatorStrategy.ROLE and not isinstance(locator.accessible_name, str):
            issues.append(ConfigurationIssue("accessible_name_required", f"{path}.accessible_name",
                                             "Role locators require an accessible name."))
        elif locator.strategy is LocatorStrategy.ROLE and not (locator.accessible_name or "").strip():
            issues.append(ConfigurationIssue("accessible_name_required", f"{path}.accessible_name",
                                             "Role locators require an accessible name."))
        if locator.strategy is not LocatorStrategy.ROLE and locator.accessible_name is not None:
            issues.append(ConfigurationIssue("unexpected_accessible_name", f"{path}.accessible_name",
                                             "Accessible names are supported only for role locators."))
        if locator.verification_status is VerificationStatus.VERIFIED:
            if not _metadata_valid(locator.verification):
                issues.append(ConfigurationIssue("verification_metadata_required", f"{path}.verification",
                                                 "Verified locators require an owner and timezone-aware timestamp."))
            if page and page.verification_status is not VerificationStatus.VERIFIED:
                issues.append(ConfigurationIssue("verified_page_required", f"{path}.page_id",
                                                 "A locator cannot be eligible while its page is unverified."))
        if isinstance(locator.value, str) and _SUSPICIOUS_SECRET_VALUE.search(locator.value):
            issues.append(ConfigurationIssue("suspicious_secret_value", f"{path}.value",
                                             "Locator value resembles a credential and is not accepted."))

    for index, reference in enumerate(config.test_data_references):
        path = f"test_data_references[{index}]"
        if not isinstance(reference.reference_type, TestDataReferenceType):
            issues.append(ConfigurationIssue("invalid_reference_type", f"{path}.reference_type",
                                             "Test-data reference type is unsupported."))
        if not isinstance(reference.reference, str):
            issues.append(ConfigurationIssue("invalid_reference", f"{path}.reference",
                                             "Reference must be a pointer string."))
        if reference.environment_id not in environments:
            issues.append(ConfigurationIssue("missing_environment", f"{path}.environment_id",
                                             "Test-data reference points to an unknown environment."))
        if not isinstance(reference.reference, str) or not reference.reference.strip():
            issues.append(ConfigurationIssue("empty_value", f"{path}.reference", "Reference identifier must not be empty."))
        elif reference.reference_type is TestDataReferenceType.ENVIRONMENT_VARIABLE and not _ENVIRONMENT_VARIABLE_PATTERN.fullmatch(reference.reference):
            issues.append(ConfigurationIssue("invalid_reference", f"{path}.reference",
                                             "Environment-variable references must contain a variable name only."))
        elif reference.reference_type is TestDataReferenceType.FIXTURE:
            fixture_path = PurePosixPath(reference.reference)
            if fixture_path.is_absolute() or ".." in fixture_path.parts:
                issues.append(ConfigurationIssue("unsafe_fixture_reference", f"{path}.reference",
                                                 "Fixture reference must be a safe relative path."))
        if reference.approved and not _metadata_valid(reference.approval):
            issues.append(ConfigurationIssue("approval_metadata_required", f"{path}.approval",
                                             "Approved test-data references require an owner and timezone-aware timestamp."))
        if isinstance(reference.reference, str) and _SUSPICIOUS_SECRET_VALUE.search(reference.reference):
            issues.append(ConfigurationIssue("suspicious_secret_value", f"{path}.reference",
                                             "Reference resembles a credential value and is not accepted."))

    references_by_id = {item.reference_id: item for item in config.test_data_references}
    seen_bindings: set[tuple[object, ...]] = set()
    allowed_parameters = {
        (ReadinessAction.FILL, ActionDataParameter.INPUT_VALUE),
        (ReadinessAction.SELECT, ActionDataParameter.SELECT_LABEL),
        (ReadinessAction.ASSERT_TEXT, ActionDataParameter.EXPECTED_TEXT),
        (ReadinessAction.ASSERT_VALUE, ActionDataParameter.EXPECTED_VALUE),
    }
    for index, binding in enumerate(config.action_data_references):
        path = f"action_data_references[{index}]"
        if not isinstance(binding.action, ReadinessAction) or not isinstance(binding.parameter, ActionDataParameter):
            issues.append(ConfigurationIssue("invalid_action_binding", f"{path}.action",
                                             "Action and parameter must use a supported value-bearing binding."))
        elif (binding.action, binding.parameter) not in allowed_parameters:
            issues.append(ConfigurationIssue("invalid_parameter_binding", f"{path}.parameter",
                                             "Parameter does not match the supported Playwright action."))
        identity = (binding.source_filename, binding.worksheet_name, binding.excel_row_number,
                    binding.approved_snapshot_hash, binding.step_number, binding.action, binding.parameter)
        if identity in seen_bindings:
            issues.append(ConfigurationIssue("duplicate_action_binding", f"{path}.binding_id",
                                             "Only one value reference may bind to a source action parameter."))
        seen_bindings.add(identity)
        if not isinstance(binding.source_filename, str) or not binding.source_filename.strip():
            issues.append(ConfigurationIssue("invalid_source_identity", f"{path}.source_filename",
                                             "Source filename is required."))
        if not isinstance(binding.worksheet_name, str) or not binding.worksheet_name.strip():
            issues.append(ConfigurationIssue("invalid_source_identity", f"{path}.worksheet_name",
                                             "Worksheet name is required."))
        if not isinstance(binding.excel_row_number, int) or isinstance(binding.excel_row_number, bool) or binding.excel_row_number < 1:
            issues.append(ConfigurationIssue("invalid_source_identity", f"{path}.excel_row_number",
                                             "Original Excel row must be a positive integer."))
        if not isinstance(binding.approved_snapshot_hash, str) or not _SHA256_PATTERN.fullmatch(binding.approved_snapshot_hash):
            issues.append(ConfigurationIssue("invalid_snapshot_reference", f"{path}.approved_snapshot_hash",
                                             "Binding must reference a valid approved source snapshot."))
        if not isinstance(binding.step_number, int) or isinstance(binding.step_number, bool) or binding.step_number < 1:
            issues.append(ConfigurationIssue("invalid_step_number", f"{path}.step_number",
                                             "Source step number must be a positive integer."))
        if binding.environment_id not in environments:
            issues.append(ConfigurationIssue("missing_environment", f"{path}.environment_id",
                                             "Action data binding points to an unknown environment."))
        reference = references_by_id.get(binding.test_data_reference_id)
        if reference is None:
            issues.append(ConfigurationIssue("missing_test_data_reference", f"{path}.test_data_reference_id",
                                             "Action data binding points to an unknown test-data reference."))
        elif reference.environment_id != binding.environment_id:
            issues.append(ConfigurationIssue("environment_mismatch", f"{path}.environment_id",
                                             "Action data and value reference must use the same environment."))
        if binding.approved and not _metadata_valid(binding.approval):
            issues.append(ConfigurationIssue("approval_metadata_required", f"{path}.approval",
                                             "Approved action data bindings require an owner and timezone-aware timestamp."))
        if binding.approved and reference is not None and not reference.approved:
            issues.append(ConfigurationIssue("value_reference_unapproved", f"{path}.test_data_reference_id",
                                             "An action binding cannot be approved while its value reference is unapproved."))

    return ConfigurationValidationReport(_deduplicate_issues(issues))


def _normalize_host(value: str) -> str | None:
    return _safe_hostname(value)


def _host_is_allowed(hostname: str, port: int | None, scheme: str, profile: EnvironmentProfile) -> bool:
    candidate = _normalize_host(hostname)
    if candidate is None:
        return False
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    for allowed in profile.allowed_hosts:
        if _normalize_host(allowed.hostname) != candidate:
            continue
        allowed_port = allowed.port if allowed.port is not None else (443 if scheme == "https" else 80)
        if effective_port == allowed_port:
            return True
    return False


def resolve_environment(
    config: AutomationConfiguration,
    environment_id: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> ResolvedEnvironment:
    """Resolve a configured base URL after validation without logging its value."""
    report = validate_automation_configuration(config)
    if not report.is_valid:
        raise AutomationConfigurationError(report.issues)
    profile = next((item for item in config.environments if item.environment_id == environment_id), None)
    if profile is None:
        raise AutomationConfigurationError((ConfigurationIssue(
            "environment_not_found", "environment_id", "Selected environment is not configured.",
        ),))
    if environ is None:
        load_environment()
        source = os.environ
    else:
        source = environ
    base_url = source.get(profile.base_url_environment_variable)
    if not base_url or not base_url.strip():
        raise AutomationConfigurationError((ConfigurationIssue(
            "environment_variable_missing", "environment.base_url_environment_variable",
            "Configured base URL environment variable is not set.",
        ),))
    candidate = base_url.strip()
    try:
        parsed = urlsplit(candidate)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        hostname, port, parsed = None, None, None
    if (
        parsed is None or parsed.scheme not in {"http", "https"} or not hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or any(character.isspace() or ord(character) < 32 for character in candidate)
    ):
        raise AutomationConfigurationError((ConfigurationIssue(
            "base_url_invalid", "environment.base_url_environment_variable",
            "Configured value must be an HTTP(S) URL without credentials, query, or fragment data.",
        ),))
    if not _host_is_allowed(hostname, port, parsed.scheme, profile):
        raise AutomationConfigurationError((ConfigurationIssue(
            "host_not_allowed", "environment.base_url_environment_variable",
            "Configured URL host is not permitted by the selected environment policy.",
        ),))
    return ResolvedEnvironment(
        environment_id=profile.environment_id,
        base_url=candidate,
        hostname=_normalize_host(hostname) or "",
        port=port,
        browser=profile.browser,
        screenshots=profile.screenshots,
        execution=profile.execution,
    )


def verified_locator(
    config: AutomationConfiguration,
    locator_id: str,
    *,
    page_id: str,
    environment_id: str,
) -> LocatorDefinition | None:
    """Return a verified, page-verified locator in the exact requested scope."""
    if not validate_automation_configuration(config).is_valid:
        return None
    page = next((item for item in config.pages if item.page_id == page_id), None)
    if page is None or page.verification_status is not VerificationStatus.VERIFIED:
        return None
    if page.environment_id != environment_id:
        return None
    return next((item for item in config.locators
                 if item.locator_id == locator_id and item.page_id == page_id
                 and item.environment_id == environment_id
                 and item.verification_status is VerificationStatus.VERIFIED), None)


def approved_test_data_reference_ids(config: AutomationConfiguration, environment_id: str) -> frozenset[str]:
    """Return approved reference IDs for one environment, never their values."""
    if not validate_automation_configuration(config).is_valid:
        return frozenset()
    return frozenset(item.reference_id for item in config.test_data_references
                     if item.environment_id == environment_id and item.approved
                     and _metadata_valid(item.approval))


def empty_automation_configuration() -> AutomationConfiguration:
    """Return an empty registry; no Mage application details are prepopulated."""
    return AutomationConfiguration()


def _deduplicate_issues(issues: list[ConfigurationIssue]) -> tuple[ConfigurationIssue, ...]:
    return tuple(dict.fromkeys(issues))


def load_automation_configuration(path: str | Path) -> AutomationConfiguration:
    """Load and validate a JSON registry, never including input values in errors."""
    target = Path(path)
    try:
        if target.stat().st_size > MAX_CONFIGURATION_BYTES:
            raise AutomationConfigurationError((ConfigurationIssue(
                "configuration_too_large", "configuration", "Configuration file exceeds the supported size limit.",
            ),))
        raw_text = target.read_text(encoding="utf-8")
    except AutomationConfigurationError:
        raise
    except (OSError, UnicodeError):
        raise AutomationConfigurationError((ConfigurationIssue(
            "configuration_unavailable", "configuration", "Configuration file could not be read.",
        ),)) from None
    try:
        data = json.loads(raw_text, object_pairs_hook=_object_without_duplicate_keys)
    except _DuplicateJSONKey:
        raise AutomationConfigurationError((ConfigurationIssue(
            "duplicate_object_key", "configuration", "JSON object contains a duplicate field name.",
        ),)) from None
    except RecursionError:
        raise AutomationConfigurationError((ConfigurationIssue(
            "maximum_nesting_depth_exceeded",
            "configuration",
            f"Configuration exceeds the maximum nesting depth of {MAX_CONFIGURATION_NESTING_DEPTH}.",
        ),)) from None
    except json.JSONDecodeError:
        raise AutomationConfigurationError((ConfigurationIssue(
            "invalid_json", "configuration", "Configuration file is not valid JSON.",
        ),)) from None
    return parse_automation_configuration(data)
