"""Session-bound adapter for explicit rule-based analysis runs."""

from __future__ import annotations

import hashlib
from collections.abc import MutableMapping
from typing import Any

from src.qa_analyst.analysis.results import AnalysisResult
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.ingestion.data_validator import DataValidationResult
from src.qa_analyst.ui.session_state import (
    ACTIVE_UPLOAD,
    ANALYSIS_ERROR,
    ANALYSIS_RESULT,
    ANALYSIS_SOURCE_FINGERPRINT,
    UPLOAD_VALIDATION,
)
from src.qa_analyst.ui.upload_validation import UploadValidationOutcome


class AnalysisUIError(ValueError):
    """Safe message suitable for display in the dashboard."""


def validated_cases_from_state(state: MutableMapping[str, Any]) -> tuple:
    """Return cases only when the current session upload validated successfully."""
    upload = state.get(ACTIVE_UPLOAD)
    outcome = state.get(UPLOAD_VALIDATION)
    if (not isinstance(upload, dict) or not isinstance(upload.get("content"), bytes)
            or not isinstance(outcome, UploadValidationOutcome)
            or outcome.error_message is not None
            or not outcome.is_readable
            or outcome.filename != upload.get("filename")
            or outcome.validation is None
            or outcome.validation.source_filename != upload.get("filename")):
        return ()
    return outcome.validation.cases


def active_source_fingerprint(state: MutableMapping[str, Any]) -> str | None:
    """Fingerprint the in-memory validated upload without exposing its contents."""
    upload = state.get(ACTIVE_UPLOAD)
    if not isinstance(upload, dict):
        return None
    filename, content = upload.get("filename"), upload.get("content")
    if not isinstance(filename, str) or not isinstance(content, bytes):
        return None
    return hashlib.sha256(filename.encode("utf-8") + b"\0" + content).hexdigest()


def run_analysis_for_active_upload(state: MutableMapping[str, Any]) -> AnalysisResult:
    """Analyze the current validated upload and cache results for this source."""
    cases = validated_cases_from_state(state)
    if not cases:
        raise AnalysisUIError("A successfully validated upload with test cases is required before analysis.")

    fingerprint = active_source_fingerprint(state)
    if fingerprint is None:
        raise AnalysisUIError("The active upload is unavailable. Validate the file again before analysis.")
    try:
        result = analyze_test_cases(cases)
    except Exception as exc:
        # Avoid exposing source rows, cell contents, or implementation details.
        state[ANALYSIS_ERROR] = "Analysis could not be completed. Retry the analysis or validate the upload again."
        raise AnalysisUIError(state[ANALYSIS_ERROR]) from exc

    state[ANALYSIS_RESULT] = result
    state[ANALYSIS_SOURCE_FINGERPRINT] = fingerprint
    state[ANALYSIS_ERROR] = None
    return result


def current_analysis_from_state(state: MutableMapping[str, Any]) -> AnalysisResult | None:
    """Return cached output only when it still belongs to the active upload."""
    result = state.get(ANALYSIS_RESULT)
    if not isinstance(result, AnalysisResult):
        return None
    current_fingerprint = active_source_fingerprint(state)
    if (current_fingerprint is None
            or state.get(ANALYSIS_SOURCE_FINGERPRINT) != current_fingerprint
            or result.total_test_cases != len(validated_cases_from_state(state))):
        return None
    return result
