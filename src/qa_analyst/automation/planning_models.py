"""Structured, non-executable outputs for deterministic action planning."""

from dataclasses import dataclass, field

from src.qa_analyst.analysis.results import CaseReference
from src.qa_analyst.automation.models import (
    AutomationReadinessStatus,
    EligibilityStatus,
    ReadinessAction,
    SourceIdentity,
)


@dataclass(frozen=True)
class PlannedAction:
    """One source-backed action mapped to a verified registry reference."""

    step_number: int
    source_step: str = field(repr=False)
    action: ReadinessAction
    page_id: str
    locator_id: str | None = None
    route_reference: str | None = None
    data_reference_binding_id: str | None = None


@dataclass(frozen=True)
class AutomationActionPlan:
    """A row-bound plan carrying review, snapshot, and registry fingerprints."""

    source_reference: CaseReference
    source_identity: SourceIdentity
    environment_id: str
    page_id: str
    module: str | None
    screen_name: str | None
    title: str | None
    actions: tuple[PlannedAction, ...]
    execution_enabled: bool = False
    review_item_id: str | None = None
    approved_snapshot_hash: str | None = None
    approval_event_id: int | None = None
    configuration_fingerprint: str | None = None


@dataclass(frozen=True)
class ActionPlanExclusion:
    """A case omitted from plans with its readiness or eligibility reason."""

    source_identity: SourceIdentity
    code: str
    explanation: str
    readiness_status: AutomationReadinessStatus | None = None
    eligibility_status: EligibilityStatus | None = None


@dataclass(frozen=True)
class ActionPlanningResult:
    """Action plans and explicit exclusions for one planning call."""

    plans: tuple[AutomationActionPlan, ...]
    exclusions: tuple[ActionPlanExclusion, ...]
