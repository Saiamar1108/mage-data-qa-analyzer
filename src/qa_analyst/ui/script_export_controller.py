"""Session adapters for existing Playwright generation, validation and export."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.qa_analyst.automation.configuration import empty_automation_configuration
from src.qa_analyst.automation.configuration_models import AutomationConfiguration
from src.qa_analyst.automation.export_models import ScriptExportOrganization, ScriptExportResult
from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.automation.planning_models import ActionPlanningResult
from src.qa_analyst.automation.readiness import assess_automation_readiness
from src.qa_analyst.automation.script_exporter import export_validated_scripts
from src.qa_analyst.automation.script_generator import (
    generate_playwright_scripts,
    validate_generated_script_provenance,
)
from src.qa_analyst.automation.script_models import (
    GeneratedPlaywrightScript,
    ScriptGenerationResult,
    ScriptValidationIssue,
    ScriptValidationResult,
)
from src.qa_analyst.automation.script_validator import validate_playwright_script
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.ui.analysis_controller import active_source_fingerprint
from src.qa_analyst.ui.automation_studio_controller import AutomationStudioError, require_studio_inputs
from src.qa_analyst.ui.session_state import (
    AUTOMATION_ASSESSED_ENVIRONMENT,
    AUTOMATION_CONFIGURATION,
    AUTOMATION_PLANNING_RESULT,
    AUTOMATION_SOURCE_FINGERPRINT,
    SCRIPT_EXPORT_HISTORY,
    SCRIPT_GENERATION_RESULT,
    SCRIPT_SOURCE_FINGERPRINT,
    SCRIPT_VALIDATION_REPORT,
)


@dataclass(frozen=True)
class ScriptValidationRecord:
    """Static validation plus live approval/configuration provenance result."""

    script: GeneratedPlaywrightScript
    validation: ScriptValidationResult
    provenance_issues: tuple[ScriptValidationIssue, ...] = ()

    @property
    def is_valid(self) -> bool:
        return self.validation.is_valid and not self.provenance_issues


class ScriptExportUIError(ValueError):
    """Safe message for missing or stale UI script inputs."""


def require_script_inputs(state) -> tuple[Any, tuple, str, Any, AutomationConfiguration, str]:
    """Require active validated source, analysis, standardization and plans."""
    try:
        imported, cases, fingerprint = require_studio_inputs(state)
    except AutomationStudioError as exc:
        raise ScriptExportUIError(str(exc)) from None
    planning = state.get(AUTOMATION_PLANNING_RESULT)
    configuration = state.get(AUTOMATION_CONFIGURATION) or empty_automation_configuration()
    environment_id = state.get(AUTOMATION_ASSESSED_ENVIRONMENT)
    if (state.get(AUTOMATION_SOURCE_FINGERPRINT) != fingerprint
            or not isinstance(planning, ActionPlanningResult)):
        raise ScriptExportUIError("Run Automation Studio readiness and action planning for the active upload first.")
    if not environment_id:
        raise ScriptExportUIError("Select an environment and complete action planning before generating scripts.")
    if any(plan.environment_id != environment_id for plan in planning.plans):
        raise ScriptExportUIError("Action plans do not match the current Automation Studio environment. Reassess and plan again.")
    return imported, cases, fingerprint, planning, configuration, environment_id


def generate_for_state(state, review_queue: ReviewQueueService) -> ScriptGenerationResult:
    """Generate only with the current in-session plan and live review queue."""
    _imported, _cases, fingerprint, planning, configuration, _environment_id = require_script_inputs(state)
    _require_current_approved_sources(_cases, planning, review_queue)
    result = generate_playwright_scripts(planning, configuration, review_queue=review_queue)
    state[SCRIPT_GENERATION_RESULT] = result
    state[SCRIPT_VALIDATION_REPORT] = None
    state[SCRIPT_SOURCE_FINGERPRINT] = fingerprint
    return result


def validate_for_state(state, review_queue: ReviewQueueService) -> tuple[ScriptValidationRecord, ...]:
    """Run AST and current provenance checks on generated scripts explicitly."""
    _imported, _cases, fingerprint, _planning, configuration, _environment_id = require_script_inputs(state)
    generated = state.get(SCRIPT_GENERATION_RESULT)
    if not isinstance(generated, ScriptGenerationResult) or state.get(SCRIPT_SOURCE_FINGERPRINT) != fingerprint:
        raise ScriptExportUIError("Generate scripts for the current source and plan before validating them.")
    try:
        _require_current_approved_sources(_cases, _planning, review_queue)
        current_source_issues = ()
    except ScriptExportUIError:
        current_source_issues = (ScriptValidationIssue(
            "current_source_approval_invalid",
            "Action plan no longer matches a centrally approved standardized source row.",
        ),)
    records = tuple(ScriptValidationRecord(
        script,
        validate_playwright_script(script.content),
        (*validate_generated_script_provenance(script, review_queue, configuration), *current_source_issues),
    ) for script in generated.scripts)
    state[SCRIPT_VALIDATION_REPORT] = records
    return records


def export_for_state(
    state,
    review_queue: ReviewQueueService,
    *,
    output_directory: str | Path,
    organization: ScriptExportOrganization,
) -> ScriptExportResult:
    """Export only explicitly validated scripts; exporter revalidates again."""
    if not str(output_directory).strip():
        raise ScriptExportUIError("Choose an export directory before exporting scripts.")
    _imported, _cases, fingerprint, _planning, configuration, _environment_id = require_script_inputs(state)
    _require_current_approved_sources(_cases, _planning, review_queue)
    if state.get(SCRIPT_SOURCE_FINGERPRINT) != fingerprint:
        raise ScriptExportUIError("Source changed after script generation. Generate and validate scripts again.")
    records = state.get(SCRIPT_VALIDATION_REPORT)
    if not isinstance(records, tuple) or not records:
        raise ScriptExportUIError("Run static script validation before exporting.")
    if any(not record.is_valid for record in records):
        raise ScriptExportUIError("One or more scripts failed validation; invalid scripts cannot be exported.")
    scripts = tuple(record.script for record in records)
    result = export_validated_scripts(
        scripts,
        output_directory,
        organization=organization,
        review_queue=review_queue,
        configuration=configuration,
    )
    history = tuple(state.get(SCRIPT_EXPORT_HISTORY, ()))
    state[SCRIPT_EXPORT_HISTORY] = (*history, result)[-25:]
    return result


def current_script_state(state):
    """Return script state only when the active upload fingerprint matches."""
    fingerprint = active_source_fingerprint(state)
    if not fingerprint or state.get(SCRIPT_SOURCE_FINGERPRINT) != fingerprint:
        return None
    return state.get(SCRIPT_GENERATION_RESULT), state.get(SCRIPT_VALIDATION_REPORT)


def _require_current_approved_sources(cases, planning, review_queue: ReviewQueueService) -> None:
    """Bind every plan to an exact current standardized snapshot in the queue."""
    eligibility = assess_automation_readiness(cases, review_queue)
    eligible = {SourceIdentity(*item.source_reference.key) for item in eligibility.assessments}
    if any(plan.source_identity not in eligible for plan in planning.plans):
        raise ScriptExportUIError(
            "An action plan no longer matches a centrally approved standardized source row. Reassess and plan again."
        )
