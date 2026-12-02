"""Shared, source-row-bound mapping suggestions and review state helpers."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Iterable, Mapping

from src.qa_analyst.automation.configuration import verified_locator
from src.qa_analyst.automation.configuration_models import (
    ActionDataParameter,
    AutomationConfiguration,
    TestDataReferenceType,
    VerificationStatus,
)
from src.qa_analyst.automation.mapping_suggestions import StepActionSuggestion, suggest_step_action
from src.qa_analyst.automation.models import ReadinessAction, SourceIdentity
from src.qa_analyst.automation.provenance import capture_approval_binding
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.ui.session_state import AUTOMATION_MAPPING_APPROVALS


_SPACE = re.compile(r"\s+")
_VALUE_PARAMETERS = {
    ReadinessAction.FILL: ActionDataParameter.INPUT_VALUE,
    ReadinessAction.SELECT: ActionDataParameter.SELECT_LABEL,
    ReadinessAction.ASSERT_TEXT: ActionDataParameter.EXPECTED_TEXT,
    ReadinessAction.ASSERT_VALUE: ActionDataParameter.EXPECTED_VALUE,
}
_LOCATOR_ACTIONS = frozenset({
    ReadinessAction.CLICK, ReadinessAction.FILL, ReadinessAction.CHECK,
    ReadinessAction.UNCHECK, ReadinessAction.SELECT, ReadinessAction.ASSERT_VISIBLE,
    ReadinessAction.ASSERT_TEXT, ReadinessAction.ASSERT_VALUE,
})


def normalize_step(value: str | None) -> str:
    return _SPACE.sub(" ", (value or "").strip()).casefold()


def source_steps(value: str | None) -> tuple[str, ...]:
    if not value or not value.strip():
        return ()
    lines = tuple(line.strip() for line in value.splitlines() if line.strip())
    return lines or (value.strip(),)


@dataclass(frozen=True)
class StepOccurrence:
    """An exact standardized source line attached to a filename/sheet/row."""

    identity: SourceIdentity
    step_number: int
    source_step: str
    case: StandardizedTestCase


@dataclass(frozen=True)
class StepMappingGroup:
    """Repeated identical source steps eligible to share one reviewed mapping."""

    group_id: str
    screen_key: str
    module_name: str
    screen_name: str
    normalized_step: str
    occurrences: tuple[StepOccurrence, ...]
    action_suggestion: StepActionSuggestion


@dataclass(frozen=True)
class ScreenMappingGroup:
    """One page and shared test-data policy for exact module/screen context."""

    screen_key: str
    module_name: str
    screen_name: str
    cases: tuple[StandardizedTestCase, ...]
    page_ids: tuple[str, ...]


def build_mapping_groups(
    cases: Iterable[StandardizedTestCase],
    *,
    configuration: AutomationConfiguration,
    environment_id: str,
    source_fingerprint: str,
    url_fingerprint: str,
) -> tuple[tuple[ScreenMappingGroup, ...], tuple[StepMappingGroup, ...]]:
    """Group only exact-normalized module/screen/step matches; preserve rows."""
    screen_cases: dict[tuple[str, str], list[StandardizedTestCase]] = {}
    occurrences: dict[tuple[str, str, str], list[StepOccurrence]] = {}
    for case in cases:
        module = normalize_step(case.module) or "(module missing)"
        screen = normalize_step(case.screen_name) or "(screen missing)"
        screen_token = (module, screen)
        screen_cases.setdefault(screen_token, []).append(case)
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        for number, step in enumerate(source_steps(case.test_steps), start=1):
            token = normalize_step(step)
            if token:
                occurrences.setdefault((module, screen, token), []).append(
                    StepOccurrence(identity, number, step, case)
                )

    screens: list[ScreenMappingGroup] = []
    screen_key_by_norm: dict[tuple[str, str], str] = {}
    for (module, screen), source_cases in sorted(screen_cases.items()):
        sample = source_cases[0]
        verified_pages = tuple(sorted(
            page.page_id for page in configuration.pages
            if page.environment_id == environment_id
            and page.verification_status is VerificationStatus.VERIFIED
            and normalize_step(page.screen_name) == screen
        ))
        screen_key = _hash_key((source_fingerprint, url_fingerprint, environment_id, module, screen))
        screen_key_by_norm[(module, screen)] = screen_key
        screens.append(ScreenMappingGroup(
            screen_key, sample.module or "", sample.screen_name or "",
            tuple(source_cases), verified_pages,
        ))

    groups: list[StepMappingGroup] = []
    for (module, screen, normalized), rows in sorted(occurrences.items()):
        group_id = _hash_key((source_fingerprint, url_fingerprint, environment_id, module, screen, normalized))
        source_step = rows[0].source_step
        groups.append(StepMappingGroup(
            group_id,
            screen_key_by_norm[(module, screen)],
            rows[0].case.module or "",
            rows[0].case.screen_name or "",
            normalized,
            tuple(rows),
            suggest_step_action(source_step),
        ))
    return tuple(screens), tuple(groups)


def suggest_locator_id(
    source_step: str,
    configuration: AutomationConfiguration,
    *,
    page_id: str | None,
    environment_id: str,
) -> str | None:
    """Suggest only a uniquely verified locator whose supplied name occurs verbatim."""
    if not page_id:
        return None
    text = normalize_step(source_step)
    matches = []
    for locator in configuration.locators:
        if locator.page_id != page_id or locator.environment_id != environment_id:
            continue
        if verified_locator(configuration, locator.locator_id, page_id=page_id, environment_id=environment_id) is None:
            continue
        labels = (locator.accessible_name, locator.description)
        if any(label and normalize_step(label) in text for label in labels):
            matches.append(locator.locator_id)
    unique = tuple(dict.fromkeys(matches))
    return unique[0] if len(unique) == 1 else None


def valid_action_data_binding(
    occurrence: StepOccurrence,
    action: ReadinessAction,
    configuration: AutomationConfiguration,
    review_queue: ReviewQueueService,
    *,
    environment_id: str,
) -> bool:
    """Confirm one current approved action/value binding exists for a source row."""
    if action not in _VALUE_PARAMETERS:
        return True
    return action_data_reference_id(
        occurrence, action, configuration, review_queue, environment_id=environment_id,
    ) is not None


def action_data_reference_id(
    occurrence: StepOccurrence,
    action: ReadinessAction,
    configuration: AutomationConfiguration,
    review_queue: ReviewQueueService,
    *,
    environment_id: str,
) -> str | None:
    """Return the unique binding's data reference only when current and approved."""
    parameter = _VALUE_PARAMETERS.get(action)
    if parameter is None:
        return None
    identity = occurrence.identity
    matches = [item for item in configuration.action_data_references
               if (item.source_filename, item.worksheet_name, item.excel_row_number,
                   item.step_number, item.action, item.parameter, item.environment_id)
               == (identity.source_filename, identity.worksheet_name, identity.excel_row_number,
                   occurrence.step_number, action, parameter, environment_id)]
    if len(matches) != 1:
        return None
    reference = matches[0]
    approval = capture_approval_binding(review_queue, identity, configuration)
    if (approval is None or not reference.approved or reference.approval is None
            or reference.approved_snapshot_hash != approval.approved_snapshot_hash):
        return None
    data = next((item for item in configuration.test_data_references
                 if item.reference_id == reference.test_data_reference_id
                 and item.environment_id == environment_id), None)
    if not (data and data.approved and data.approval is not None
            and data.reference_type is TestDataReferenceType.ENVIRONMENT_VARIABLE):
        return None
    return data.reference_id


def mapping_is_approved(state: Mapping[str, object], group_id: str, signature: str) -> bool:
    approvals = state.get(AUTOMATION_MAPPING_APPROVALS, {})
    return isinstance(approvals, dict) and approvals.get(group_id) == signature


def approve_selected_mapping_groups(state, current_groups: Mapping[str, Mapping[str, object]], selected_ids) -> int:
    """Approve only currently valid, explicitly selected current mapping versions."""
    approvals = dict(state.get(AUTOMATION_MAPPING_APPROVALS, {}))
    approved = 0
    for group_id in selected_ids:
        current = current_groups.get(group_id)
        if not current or not current.get("valid") or current.get("approved"):
            continue
        signature = current.get("signature")
        if not isinstance(signature, str) or not signature:
            continue
        approvals[group_id] = signature
        approved += 1
    state[AUTOMATION_MAPPING_APPROVALS] = approvals
    return approved


def mapping_signature(
    *,
    group_id: str,
    source_step: str,
    action: ReadinessAction | None,
    page_id: str | None,
    locator_id: str | None,
    test_data_required: bool | None,
    test_data_reference_ids: tuple[str, ...],
    configuration_fingerprint: str,
    url_fingerprint: str,
) -> str:
    """Hash all reviewed mapping choices and their relevant source/config scope."""
    action_value = action.value if action else ""
    return _hash_key((
        group_id, normalize_step(source_step), action_value, page_id or "", locator_id or "",
        str(test_data_required), *sorted(test_data_reference_ids),
        configuration_fingerprint, url_fingerprint,
    ), length=64)


def _hash_key(parts: tuple[str, ...], *, length: int = 24) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:length]
