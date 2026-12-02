"""Immutable configuration contracts for verified browser automation inputs."""

from dataclasses import dataclass, field
from enum import Enum

from src.qa_analyst.automation.models import ReadinessAction


class BrowserType(str, Enum):
    CHROMIUM = "chromium"
    FIREFOX = "firefox"
    WEBKIT = "webkit"


class LocatorStrategy(str, Enum):
    ROLE = "role"
    LABEL = "label"
    PLACEHOLDER = "placeholder"
    TEXT = "text"
    TEST_ID = "test_id"
    CSS = "css"


class VerificationStatus(str, Enum):
    UNVERIFIED = "Unverified"
    VERIFIED = "Verified"


class TestDataReferenceType(str, Enum):
    FIXTURE = "fixture"
    ENVIRONMENT_VARIABLE = "environment_variable"
    SECRET_STORE = "secret_store"


class ActionDataParameter(str, Enum):
    """Only value-bearing Playwright arguments supported by Phase 6.6.4."""

    INPUT_VALUE = "value"
    SELECT_LABEL = "label"
    EXPECTED_TEXT = "expected_text"
    EXPECTED_VALUE = "expected_value"


@dataclass(frozen=True)
class AllowedHost:
    """Exact hostname and optional non-default port allowlist entry."""

    hostname: str
    port: int | None = None


@dataclass(frozen=True)
class ScreenshotConfiguration:
    """Future screenshot policy; disabled by default and not executed here."""

    capture_on_failure: bool = False
    output_directory: str = "output/automation_artifacts/screenshots"


@dataclass(frozen=True)
class ExecutionSettings:
    """Future execution settings; this phase rejects any enabled execution."""

    execution_enabled: bool = False
    allow_production: bool = False
    headless: bool = True
    action_timeout_ms: int = 30_000
    navigation_timeout_ms: int = 30_000
    max_workers: int = 1

    def __post_init__(self) -> None:
        if self.execution_enabled or self.allow_production:
            raise ValueError("Browser execution and production targeting are disabled in this phase.")
        if self.action_timeout_ms < 1 or self.navigation_timeout_ms < 1 or self.max_workers < 1:
            raise ValueError("Execution timeout and worker settings must be positive.")


@dataclass(frozen=True)
class EnvironmentProfile:
    """Environment-scoped settings with a URL environment-variable reference."""

    environment_id: str
    name: str
    base_url_environment_variable: str
    allowed_hosts: tuple[AllowedHost, ...]
    browser: BrowserType = BrowserType.CHROMIUM
    screenshots: ScreenshotConfiguration = field(default_factory=ScreenshotConfiguration)
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)


@dataclass(frozen=True)
class VerificationMetadata:
    """Human verification provenance; timestamps must include a timezone."""

    verified_by: str
    verified_at: str


@dataclass(frozen=True)
class PageDefinition:
    """A configured screen/page binding scoped to one environment."""

    page_id: str
    screen_name: str
    environment_id: str
    route_reference: str | None = field(default=None, repr=False)
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verification: VerificationMetadata | None = None


@dataclass(frozen=True)
class LocatorDefinition:
    """A supplied locator; only verified records are registry-eligible."""

    locator_id: str
    page_id: str
    environment_id: str
    strategy: LocatorStrategy
    value: str = field(repr=False)
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verification: VerificationMetadata | None = None
    accessible_name: str | None = field(default=None, repr=False)
    description: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class TestDataReference:
    """Pointer to approved test data; no test-data or credential values stored."""

    reference_id: str
    environment_id: str
    reference_type: TestDataReferenceType
    reference: str = field(repr=False)
    approved: bool = False
    approval: VerificationMetadata | None = None
    description: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ActionDataReference:
    """Human-approved binding of a runtime value pointer to one approved row/action.

    This stores identifiers and provenance only. The referenced value remains
    outside the application configuration and is resolved from the environment
    when a generated test module is loaded.
    """

    binding_id: str
    source_filename: str = field(repr=False)
    worksheet_name: str = field(repr=False)
    excel_row_number: int
    approved_snapshot_hash: str = field(repr=False)
    step_number: int
    action: ReadinessAction
    parameter: ActionDataParameter
    test_data_reference_id: str = field(repr=False)
    environment_id: str
    approved: bool = False
    approval: VerificationMetadata | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AutomationConfiguration:
    """Versioned registry; an empty instance contains no application details."""

    schema_version: int = 1
    environments: tuple[EnvironmentProfile, ...] = ()
    pages: tuple[PageDefinition, ...] = ()
    locators: tuple[LocatorDefinition, ...] = ()
    test_data_references: tuple[TestDataReference, ...] = ()
    action_data_references: tuple[ActionDataReference, ...] = ()
