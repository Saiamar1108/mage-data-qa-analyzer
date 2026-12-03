"""Small helpers for Streamlit's per-browser-session workflow state."""

from collections.abc import MutableMapping
from typing import Any

from src.qa_analyst.ui.codegen_controller import CODEGEN_RECORDING, discard_codegen_recording


ACTIVE_RUN_ID = "qa_active_run_id"
PIPELINE_RESULT = "qa_pipeline_result"
UPLOADED_FILENAME = "qa_uploaded_filename"
SELECTED_ENVIRONMENT = "qa_selected_environment"
ACTIVE_UPLOAD = "qa_active_upload"
UPLOAD_VALIDATION = "qa_upload_validation"
UPLOAD_WIDGET = "qa_excel_uploader"
ANALYSIS_RESULT = "qa_analysis_result"
ANALYSIS_SOURCE_FINGERPRINT = "qa_analysis_source_fingerprint"
ANALYSIS_ERROR = "qa_analysis_error"
STANDARDIZED_CASES = "qa_standardized_cases"
IMPROVEMENT_RESULT = "qa_improvement_result"
REWRITE_RESULT = "qa_rewrite_result"
SCENARIO_RESULT = "qa_scenario_result"
SUGGESTION_SOURCE_FINGERPRINT = "qa_suggestion_source_fingerprint"
SUGGESTION_ERRORS = "qa_suggestion_errors"
REVIEW_QUEUE_ITEMS = "qa_review_queue_items"
REVIEW_ACTION_MESSAGE = "qa_review_action_message"
REVIEW_ACTION_NONCE = "qa_review_action_nonce"
AUTOMATION_CONFIGURATION = "qa_automation_configuration"
AUTOMATION_CONFIGURATION_ERROR = "qa_automation_configuration_error"
AUTOMATION_READINESS_RESULT = "qa_automation_readiness_result"
AUTOMATION_PLANNING_RESULT = "qa_automation_planning_result"
AUTOMATION_SOURCE_FINGERPRINT = "qa_automation_source_fingerprint"
AUTOMATION_MAPPINGS = "qa_automation_mappings"
AUTOMATION_ASSESSED_ENVIRONMENT = "qa_automation_assessed_environment"
SCRIPT_GENERATION_RESULT = "qa_script_generation_result"
SCRIPT_VALIDATION_REPORT = "qa_script_validation_report"
SCRIPT_EXPORT_HISTORY = "qa_script_export_history"
SCRIPT_LAST_EXPORT = "qa_script_last_export"
SCRIPT_SOURCE_FINGERPRINT = "qa_script_source_fingerprint"
WORKSPACE_STAGE = "qa_workspace_stage"
WORKSPACE_AUTOMATION_VIEW = "qa_workspace_automation_view"
ORGANIZATION_SOURCE_FINGERPRINT = "qa_organization_source_fingerprint"
ORGANIZATION_ERROR = "qa_organization_error"
WEBSITE_URL_WIDGET = "qa_website_url"
WEBSITE_URL_CONTEXT = "qa_website_url_context"
AUTOMATION_MAPPING_APPROVALS = "qa_automation_mapping_approvals"
AUTOMATION_ASSESSMENT_SIGNATURE = "qa_automation_assessment_signature"

_DEFAULTS: dict[str, Any] = {
    ACTIVE_RUN_ID: None,
    PIPELINE_RESULT: None,
    UPLOADED_FILENAME: None,
    SELECTED_ENVIRONMENT: None,
    ACTIVE_UPLOAD: None,
    UPLOAD_VALIDATION: None,
    ANALYSIS_RESULT: None,
    ANALYSIS_SOURCE_FINGERPRINT: None,
    ANALYSIS_ERROR: None,
    STANDARDIZED_CASES: None,
    IMPROVEMENT_RESULT: None,
    REWRITE_RESULT: None,
    SCENARIO_RESULT: None,
    SUGGESTION_SOURCE_FINGERPRINT: None,
    SUGGESTION_ERRORS: {},
    REVIEW_QUEUE_ITEMS: (),
    REVIEW_ACTION_MESSAGE: None,
    REVIEW_ACTION_NONCE: 0,
    AUTOMATION_CONFIGURATION: None,
    AUTOMATION_CONFIGURATION_ERROR: None,
    AUTOMATION_READINESS_RESULT: None,
    AUTOMATION_PLANNING_RESULT: None,
    AUTOMATION_SOURCE_FINGERPRINT: None,
    AUTOMATION_MAPPINGS: {},
    AUTOMATION_ASSESSED_ENVIRONMENT: None,
    SCRIPT_GENERATION_RESULT: None,
    SCRIPT_VALIDATION_REPORT: None,
    SCRIPT_EXPORT_HISTORY: (),
    SCRIPT_LAST_EXPORT: None,
    SCRIPT_SOURCE_FINGERPRINT: None,
    WORKSPACE_STAGE: "Upload Test Cases",
    WORKSPACE_AUTOMATION_VIEW: "Readiness & Action Planning",
    ORGANIZATION_SOURCE_FINGERPRINT: None,
    ORGANIZATION_ERROR: None,
    WEBSITE_URL_CONTEXT: None,
    AUTOMATION_MAPPING_APPROVALS: {},
    AUTOMATION_ASSESSMENT_SIGNATURE: None,
    CODEGEN_RECORDING: None,
}


def initialize_session_state(state: MutableMapping[str, Any]) -> None:
    """Set UI defaults without overwriting values retained across reruns.

    Do not store API keys or durable review decisions here. Uploaded bytes may
    be retained under the active-upload key for this session only and are
    removed by the clear action or when the session ends.
    """
    for key, default in _DEFAULTS.items():
        state.setdefault(key, default)


def clear_active_run(state: MutableMapping[str, Any]) -> None:
    """Clear only current-run presentation state, preserving page preferences."""
    state[ACTIVE_RUN_ID] = None
    state[PIPELINE_RESULT] = None
    state[UPLOADED_FILENAME] = None


def store_active_upload(
    state: MutableMapping[str, Any],
    *,
    filename: str,
    content: bytes,
    validation: Any,
) -> None:
    """Keep an in-memory upload snapshot and its result for this session only."""
    if not isinstance(content, bytes):
        raise TypeError("Upload content must be bytes.")
    state[ACTIVE_UPLOAD] = {
        "filename": filename,
        "size_bytes": len(content),
        "content": content,
    }
    state[UPLOADED_FILENAME] = filename
    state[UPLOAD_VALIDATION] = validation
    clear_analysis_state(state)


def clear_upload_state(state: MutableMapping[str, Any]) -> None:
    """Remove the upload, result and widget selection from the active session."""
    state[ACTIVE_UPLOAD] = None
    state[UPLOAD_VALIDATION] = None
    state[UPLOADED_FILENAME] = None
    state.pop(UPLOAD_WIDGET, None)
    clear_analysis_state(state)


def clear_analysis_state(state: MutableMapping[str, Any]) -> None:
    """Remove analysis and derived suggestions for the previous upload."""
    discard_codegen_recording(state)
    state[ANALYSIS_RESULT] = None
    state[ANALYSIS_SOURCE_FINGERPRINT] = None
    state[ANALYSIS_ERROR] = None
    state[STANDARDIZED_CASES] = None
    state[IMPROVEMENT_RESULT] = None
    state[REWRITE_RESULT] = None
    state[SCENARIO_RESULT] = None
    state[SUGGESTION_SOURCE_FINGERPRINT] = None
    state[SUGGESTION_ERRORS] = {}
    state[ORGANIZATION_SOURCE_FINGERPRINT] = None
    state[ORGANIZATION_ERROR] = None
    state["qa_organisation_result"] = None
    state["qa_organisation_decisions"] = {}
    state[WEBSITE_URL_CONTEXT] = None
    state[AUTOMATION_MAPPING_APPROVALS] = {}
    state[AUTOMATION_ASSESSMENT_SIGNATURE] = None
    state.pop(WEBSITE_URL_WIDGET, None)
    invalidate_automation_state(state)


def invalidate_automation_state(state: MutableMapping[str, Any]) -> None:
    """Clear cached readiness, plans, generated scripts, and current export result.

    Published files and the append-only session export history are left intact.
    """
    state[AUTOMATION_READINESS_RESULT] = None
    state[AUTOMATION_PLANNING_RESULT] = None
    state[AUTOMATION_SOURCE_FINGERPRINT] = None
    state[AUTOMATION_MAPPINGS] = {}
    state[AUTOMATION_MAPPING_APPROVALS] = {}
    state[AUTOMATION_ASSESSMENT_SIGNATURE] = None
    state[AUTOMATION_ASSESSED_ENVIRONMENT] = None
    state[SCRIPT_GENERATION_RESULT] = None
    state[SCRIPT_VALIDATION_REPORT] = None
    state[SCRIPT_SOURCE_FINGERPRINT] = None
    state[SCRIPT_LAST_EXPORT] = None
