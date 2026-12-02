"""Build Phase 6.1 readiness evidence from validated Phase 6.2 configuration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from src.qa_analyst.automation.configuration import (
    AutomationConfigurationError,
    approved_test_data_reference_ids,
    resolve_environment,
    validate_automation_configuration,
    verified_locator,
)
from src.qa_analyst.automation.configuration_models import (
    AutomationConfiguration,
    PageDefinition,
    VerificationStatus,
)
from src.qa_analyst.automation.models import (
    AutomationReadinessContext,
    SourceIdentity,
    StepReadinessEvidence,
)
from src.qa_analyst.models.standardized_case import StandardizedTestCase
from src.qa_analyst.automation.configuration import ConfigurationIssue


def _normalized(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _page_for(
    configuration: AutomationConfiguration,
    page_id: str,
    environment_id: str,
) -> PageDefinition:
    page = next((item for item in configuration.pages if item.page_id == page_id), None)
    if page is None:
        raise AutomationConfigurationError((ConfigurationIssue(
            "page_not_found", "page_id", "Selected page is not configured.",
        ),))
    if page.environment_id != environment_id:
        raise AutomationConfigurationError((ConfigurationIssue(
            "environment_mismatch", "page_id", "Selected page is not configured for this environment.",
        ),))
    if page.verification_status is not VerificationStatus.VERIFIED:
        raise AutomationConfigurationError((ConfigurationIssue(
            "page_unverified", "page_id", "Selected page has not been verified.",
        ),))
    return page


def build_readiness_context(
    case: StandardizedTestCase,
    configuration: AutomationConfiguration,
    *,
    environment_id: str,
    page_id: str,
    step_evidence: Sequence[StepReadinessEvidence],
    test_data_required: bool | None,
    test_data_reference_ids: Sequence[str] = (),
    not_suitable_reason: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> AutomationReadinessContext:
    """Adapt validated config to existing readiness inputs without changing them.

    `StepReadinessEvidence.locator_name` is interpreted as a registry locator
    ID. Its verification flag is replaced with state derived from the registry;
    callers cannot bypass verification by setting the flag themselves.
    """
    report = validate_automation_configuration(configuration)
    if not report.is_valid:
        raise AutomationConfigurationError(report.issues)
    resolved = resolve_environment(configuration, environment_id, environ=environ)
    page = _page_for(configuration, page_id, environment_id)
    if _normalized(page.screen_name) != _normalized(case.screen_name):
        raise AutomationConfigurationError((ConfigurationIssue(
            "screen_mismatch", "page_id", "Selected page does not match the standardized case screen.",
        ),))

    mapped_steps: list[StepReadinessEvidence] = []
    for evidence in step_evidence:
        locator_id = evidence.locator_name
        locator = None
        if locator_id:
            locator = verified_locator(
                configuration, locator_id, page_id=page_id, environment_id=environment_id,
            )
        mapped_steps.append(StepReadinessEvidence(
            step_number=evidence.step_number,
            source_step=evidence.source_step,
            action=evidence.action,
            locator_name=locator_id,
            locator_verified=(locator is not None) if locator_id else evidence.locator_verified,
            ambiguous=evidence.ambiguous,
            manual_only=evidence.manual_only,
            explanation=None,
        ))

    approved_ids = approved_test_data_reference_ids(configuration, environment_id)
    required_ids = tuple(test_data_reference_ids)
    data_available = None
    if test_data_required is True:
        data_available = bool(required_ids) and all(identifier in approved_ids for identifier in required_ids)
    elif test_data_required is False:
        data_available = False

    return AutomationReadinessContext(
        base_url=resolved.base_url,
        base_url_verified=True,
        test_data_required=test_data_required,
        test_data_available=data_available,
        step_evidence=tuple(mapped_steps),
        not_suitable_reason=("Explicit suitability decision supplied." if not_suitable_reason else None),
    )


def build_readiness_contexts(
    cases: Sequence[StandardizedTestCase],
    configuration: AutomationConfiguration,
    *,
    environment_id: str,
    page_id_by_source: Mapping[SourceIdentity, str],
    step_evidence_by_source: Mapping[SourceIdentity, Sequence[StepReadinessEvidence]],
    test_data_required_by_source: Mapping[SourceIdentity, bool | None] | None = None,
    test_data_reference_ids_by_source: Mapping[SourceIdentity, Sequence[str]] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[SourceIdentity, AutomationReadinessContext]:
    """Build per-row readiness contexts using row identity, never case IDs."""
    contexts: dict[SourceIdentity, AutomationReadinessContext] = {}
    for case in cases:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        if identity in contexts:
            raise AutomationConfigurationError((ConfigurationIssue(
                "duplicate_source_identity", "cases", "More than one standardized record has the same source-row identity.",
            ),))
        page_id = page_id_by_source.get(identity)
        if not page_id:
            raise AutomationConfigurationError((ConfigurationIssue(
                "page_mapping_missing", "page_id_by_source", "No verified page mapping was supplied for a source row.",
            ),))
        contexts[identity] = build_readiness_context(
            case,
            configuration,
            environment_id=environment_id,
            page_id=page_id,
            step_evidence=step_evidence_by_source.get(identity, ()),
            test_data_required=(test_data_required_by_source or {}).get(identity),
            test_data_reference_ids=(test_data_reference_ids_by_source or {}).get(identity, ()),
            environ=environ,
        )
    return contexts
