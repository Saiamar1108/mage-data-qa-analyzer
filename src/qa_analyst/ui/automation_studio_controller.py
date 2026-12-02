"""Session-bound adapters for safe, read-only Phase 6 Automation Studio use."""

from __future__ import annotations

import json
from collections.abc import Mapping, MutableMapping
from hashlib import sha256
from typing import Any

from src.qa_analyst.automation.action_planner import plan_automation_actions
from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    empty_automation_configuration,
    parse_automation_configuration,
    validate_automation_configuration,
)
from src.qa_analyst.automation.configuration_models import AutomationConfiguration
from src.qa_analyst.automation.models import AutomationReadinessContext, SourceIdentity, StepReadinessEvidence
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.automation.readiness_adapter import build_readiness_context
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.ui.analysis_controller import (
    active_source_fingerprint,
    current_analysis_from_state,
    validated_cases_from_state,
)
from src.qa_analyst.ui.session_state import (
    AUTOMATION_CONFIGURATION,
    AUTOMATION_ASSESSED_ENVIRONMENT,
    AUTOMATION_MAPPINGS,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_READINESS_RESULT,
    AUTOMATION_SOURCE_FINGERPRINT,
    SCRIPT_GENERATION_RESULT,
    SCRIPT_SOURCE_FINGERPRINT,
    SCRIPT_VALIDATION_REPORT,
    STANDARDIZED_CASES,
    SUGGESTION_SOURCE_FINGERPRINT,
)


MAX_UI_CONFIGURATION_BYTES = 2 * 1024 * 1024


class AutomationStudioError(ValueError):
    """Sanitized message suitable for the Streamlit interface."""


def load_configuration_bytes(content: bytes) -> AutomationConfiguration:
    """Parse a bounded JSON registry in memory, rejecting duplicate keys."""
    if not isinstance(content, bytes) or not content or len(content) > MAX_UI_CONFIGURATION_BYTES:
        raise AutomationStudioError("Configuration is empty or exceeds the supported size limit.")

    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        payload = json.loads(content.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
        configuration = parse_automation_configuration(payload)
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError, AutomationConfigurationError):
        raise AutomationStudioError(
            "Configuration could not be loaded. Check the JSON structure and validation requirements."
        ) from None
    report = validate_automation_configuration(configuration)
    if not report.is_valid:
        raise AutomationStudioError("Configuration failed validation. Review the required fields and verification metadata.")
    return configuration


def require_studio_inputs(state: MutableMapping[str, Any]) -> tuple[tuple, tuple[StandardizedTestCase, ...], str]:
    """Require a validated current upload, analysis and its standardized view."""
    imported = validated_cases_from_state(state)
    analysis = current_analysis_from_state(state)
    fingerprint = active_source_fingerprint(state)
    standardized = state.get(STANDARDIZED_CASES)
    if not imported or analysis is None or fingerprint is None:
        raise AutomationStudioError("Validate the active upload and complete analysis before using Automation Studio.")
    if (not isinstance(standardized, (tuple, list))
            or state.get(SUGGESTION_SOURCE_FINGERPRINT) != fingerprint
            or not all(isinstance(case, StandardizedTestCase) for case in standardized)):
        raise AutomationStudioError("Run standardisation for the active upload before assessing automation readiness.")
    return imported, tuple(standardized), fingerprint


def source_key(identity: SourceIdentity, fingerprint: str | None = None) -> str:
    """Opaque stable widget key; source values are not exposed in UI keys."""
    payload = f"{fingerprint or ''}\0{identity.source_filename}\0{identity.worksheet_name}\0{identity.excel_row_number}"
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def assess_for_state(
    state: MutableMapping[str, Any],
    review_queue: ReviewQueueService,
    *,
    environment_id: str | None,
    mappings: Mapping[SourceIdentity, Mapping[str, Any]],
    environ: Mapping[str, str] | None = None,
):
    """Assess current standardized rows; central review status remains authoritative."""
    _imported, cases, fingerprint = require_studio_inputs(state)
    config = state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    report = validate_automation_configuration(config)
    if not report.is_valid:
        raise AutomationStudioError("The loaded automation configuration is invalid. Reload a corrected registry.")

    contexts = {}
    if not config.environments:
        contexts = {
            SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number):
                AutomationReadinessContext(configuration_available=False)
            for case in cases
        }
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        selection = mappings.get(identity)
        if not config.environments or not selection or not selection.get("page_id"):
            continue
        try:
            contexts[identity] = build_readiness_context(
                case,
                config,
                environment_id=environment_id,
                page_id=selection["page_id"],
                step_evidence=selection.get("steps", ()),
                test_data_required=selection.get("test_data_required"),
                test_data_reference_ids=selection.get("test_data_reference_ids", ()),
                environ=environ,
            )
        except (AutomationConfigurationError, KeyError, TypeError, ValueError):
            # A bad or stale mapping is left without context; the deterministic
            # assessor will report blockers instead of the UI trusting it.
            continue
    result = assess_automation_readiness(cases, review_queue, contexts=contexts)
    state[AUTOMATION_READINESS_RESULT] = result
    state[AUTOMATION_PLANNING_RESULT] = None
    state[AUTOMATION_SOURCE_FINGERPRINT] = fingerprint
    state[AUTOMATION_MAPPINGS] = dict(mappings)
    state[AUTOMATION_ASSESSED_ENVIRONMENT] = environment_id
    state[SCRIPT_GENERATION_RESULT] = None
    state[SCRIPT_VALIDATION_REPORT] = None
    state[SCRIPT_SOURCE_FINGERPRINT] = None
    return result


def plan_for_state(
    state: MutableMapping[str, Any],
    review_queue: ReviewQueueService,
    *,
    environment_id: str,
    environ: Mapping[str, str] | None = None,
):
    """Plan actions through the backend, which rechecks central approval now."""
    _imported, cases, fingerprint = require_studio_inputs(state)
    if (state.get(AUTOMATION_SOURCE_FINGERPRINT) != fingerprint
            or state.get(AUTOMATION_READINESS_RESULT) is None
            or state.get(AUTOMATION_ASSESSED_ENVIRONMENT) != environment_id):
        raise AutomationStudioError("Assess readiness for the current upload before planning actions.")
    config = state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    mappings = state.get(AUTOMATION_MAPPINGS) or {}
    page_ids: dict[SourceIdentity, str] = {}
    steps: dict[SourceIdentity, tuple[StepReadinessEvidence, ...]] = {}
    data_required: dict[SourceIdentity, bool | None] = {}
    data_ids: dict[SourceIdentity, tuple[str, ...]] = {}
    for identity, value in mappings.items():
        if value.get("page_id"):
            page_ids[identity] = value["page_id"]
            steps[identity] = tuple(value.get("steps", ()))
            data_required[identity] = value.get("test_data_required")
            data_ids[identity] = tuple(value.get("test_data_reference_ids", ()))
    result = plan_automation_actions(
        cases,
        review_queue,
        config,
        environment_id=environment_id,
        page_id_by_source=page_ids,
        step_evidence_by_source=steps,
        test_data_required_by_source=data_required,
        test_data_reference_ids_by_source=data_ids,
        environ=environ,
    )
    state[AUTOMATION_PLANNING_RESULT] = result
    state[SCRIPT_GENERATION_RESULT] = None
    state[SCRIPT_VALIDATION_REPORT] = None
    state[SCRIPT_SOURCE_FINGERPRINT] = None
    return result


def current_studio_results(
    state: MutableMapping[str, Any], *, environment_id: str | None = None,
) -> tuple[Any, Any] | None:
    """Return cached results only when their upload fingerprint remains current."""
    fingerprint = active_source_fingerprint(state)
    if (not fingerprint or state.get(AUTOMATION_SOURCE_FINGERPRINT) != fingerprint
            or (environment_id is not None and state.get(AUTOMATION_ASSESSED_ENVIRONMENT) != environment_id)):
        return None
    return state.get(AUTOMATION_READINESS_RESULT), state.get(AUTOMATION_PLANNING_RESULT)
