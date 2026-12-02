"""Typed output and caller-supplied evidence for readiness assessment."""

from dataclasses import dataclass, field
from enum import Enum

from src.qa_analyst.analysis.results import CaseReference


class AutomationReadinessStatus(str, Enum):
    """Deterministic readiness classifications; none imply script execution."""

    READY = "Ready for Automation"
    PARTIALLY_READY = "Partially Ready"
    NEEDS_CONFIGURATION = "Needs Configuration"
    NOT_SUITABLE = "Not Suitable for Automation"
    NEEDS_MANUAL_REVIEW = "Needs Manual Review"


class ReadinessFindingKind(str, Enum):
    BLOCKER = "Blocker"
    INFORMATION = "Information"


class EligibilityStatus(str, Enum):
    NOT_APPROVED = "Not Approved"
    SOURCE_MISSING = "Source Missing"
    INVALID_REFERENCE = "Invalid Reference"
    DUPLICATE_SOURCE_IDENTITY = "Duplicate Source Identity"
    SNAPSHOT_MISMATCH = "Approved Snapshot Mismatch"


class ReadinessAction(str, Enum):
    """Constrained action labels supplied as assessment evidence."""

    NAVIGATE = "navigate"
    CLICK = "click"
    FILL = "fill"
    CHECK = "check"
    UNCHECK = "uncheck"
    SELECT = "select"
    ASSERT_VISIBLE = "assert_visible"
    ASSERT_TEXT = "assert_text"
    ASSERT_VALUE = "assert_value"


@dataclass(frozen=True, order=True)
class SourceIdentity:
    """Authoritative source identity; test case IDs are intentionally excluded."""

    source_filename: str
    worksheet_name: str
    excel_row_number: int


@dataclass(frozen=True)
class StepReadinessEvidence:
    """Reviewed interpretation of one existing source step.

    This records evidence supplied to the assessor. It does not create or run an
    action, and `source_step` must match the standardized source step at the
    specified one-based line number.
    """

    step_number: int
    source_step: str = field(repr=False)
    action: ReadinessAction | None
    locator_name: str | None = field(default=None, repr=False)
    locator_verified: bool | None = None
    ambiguous: bool = False
    manual_only: bool = False
    explanation: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.step_number < 1:
            raise ValueError("step_number must be one-based and positive.")
        if not self.source_step.strip():
            raise ValueError("source_step must contain source text.")
        if self.action is not None and not isinstance(self.action, ReadinessAction):
            raise ValueError("action must be a supported ReadinessAction or None.")


@dataclass(frozen=True)
class AutomationReadinessContext:
    """Verified facts provided by an operator; absent facts remain unknown."""

    base_url: str | None = field(default=None, repr=False)
    base_url_verified: bool = False
    test_data_required: bool | None = None
    test_data_available: bool | None = None
    step_evidence: tuple[StepReadinessEvidence, ...] = ()
    not_suitable_reason: str | None = field(default=None, repr=False)
    configuration_available: bool = True


@dataclass(frozen=True)
class ReadinessFinding:
    """A blocker or observation with a direct source/configuration basis."""

    code: str
    kind: ReadinessFindingKind
    explanation: str
    field_name: str | None = None
    step_number: int | None = None
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class AutomationReadinessAssessment:
    """Separate assessment result, retaining a stable source reference."""

    source_reference: CaseReference
    status: AutomationReadinessStatus
    findings: tuple[ReadinessFinding, ...]
    assessed_step_count: int
    mapped_step_count: int
    manual_step_count: int

    @property
    def blockers(self) -> tuple[ReadinessFinding, ...]:
        """Return findings that prevent full automation readiness."""
        return tuple(item for item in self.findings if item.kind is ReadinessFindingKind.BLOCKER)

    @property
    def is_fully_ready(self) -> bool:
        """True only when the deterministic assessment found no blockers."""
        return self.status is AutomationReadinessStatus.READY and not self.blockers


@dataclass(frozen=True)
class IneligibleCase:
    """Standardized case excluded before readiness analysis."""

    source_identity: SourceIdentity
    test_case_id: str | None = field(repr=False)
    status: EligibilityStatus
    explanation: str


@dataclass(frozen=True)
class AutomationReadinessResult:
    """Assessments and explicit exclusions from one deterministic run."""

    assessments: tuple[AutomationReadinessAssessment, ...]
    ineligible_cases: tuple[IneligibleCase, ...]
