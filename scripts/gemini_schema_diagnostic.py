"""Run isolated, one-attempt Gemini structured-output diagnostics.

This script is intentionally not named ``test_*.py`` so normal offline pytest
runs never make network requests. The model override is local to this process;
the production ``GEMINI_MODEL`` setting is not changed.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from config.settings import get_settings
from src.qa_analyst.ai.responses import AIAnalysisResponse, validate_and_verify_response


MODEL_OVERRIDE = "gemini-3.5-flash-lite"
SYNTHETIC_PROMPT = "Return only the requested synthetic JSON response."
_CREDENTIAL_PATTERN = re.compile(
    r"(?:AIza[0-9A-Za-z_-]{20,}|AQ\.[A-Za-z0-9_-]{20,})"
)
_SECRET_FIELD_PARTS = ("api_key", "apikey", "authorization", "credential", "password", "secret", "token")


class MinimalDiagnosticResponse(BaseModel):
    """Minimal structured response used before the production response schema."""

    first: str
    second: str


def _redact_error_payload(value: Any, field_name: str = "") -> Any:
    """Remove credential-like values while retaining the rest of Google's body."""
    normalized_name = field_name.casefold().replace("-", "_")
    if any(part in normalized_name for part in _SECRET_FIELD_PARTS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {key: _redact_error_payload(item, str(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_error_payload(item, field_name) for item in value]
    if isinstance(value, str):
        return _CREDENTIAL_PATTERN.sub("[REDACTED]", value)
    return value


def _error_category(status_code: int) -> str:
    if status_code == 429:
        return "quota_exhausted"
    if status_code in (401, 403):
        return "authentication"
    if status_code == 404:
        return "model_unavailable"
    if status_code >= 500:
        return "service_unavailable"
    return "request_failed"


def _request_once(
    client: Any,
    schema: type[BaseModel],
    *,
    stage: str,
) -> tuple[bool, str | None]:
    """Make one non-retried request and report only synthetic, sanitized data."""
    try:
        response = client.models.generate_content(
            model=MODEL_OVERRIDE,
            contents=SYNTHETIC_PROMPT,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=schema.model_json_schema(),
            ),
        )
    except errors.APIError as exc:
        body = getattr(exc, "details", None)
        print(json.dumps({
            "stage": stage,
            "success": False,
            "model": MODEL_OVERRIDE,
            "http_status": exc.code,
            "error_category": _error_category(exc.code),
            "google_error_response": _redact_error_payload(body),
        }, sort_keys=True))
        return False, None
    except Exception as exc:  # Never print exception text; it may contain secrets.
        print(json.dumps({
            "stage": stage,
            "success": False,
            "model": MODEL_OVERRIDE,
            "http_status": None,
            "error_category": "transport_or_client_error",
            "error_type": type(exc).__name__,
        }, sort_keys=True))
        return False, None

    response_text = getattr(response, "text", None)
    if not isinstance(response_text, str) or not response_text.strip():
        print(json.dumps({
            "stage": stage,
            "success": False,
            "model": MODEL_OVERRIDE,
            "http_status": 200,
            "error_category": "empty_response",
        }, sort_keys=True))
        return False, None
    return True, response_text


def main() -> int:
    """Run the simple schema first, then the full schema only if it passes."""
    settings = get_settings()
    if not settings.gemini_api_key:
        print(json.dumps({"success": False, "error_category": "configuration", "detail": "GEMINI_API_KEY is missing"}))
        return 2
    if not settings.gemini_free_tier_confirmed:
        print(json.dumps({"success": False, "error_category": "configuration", "detail": "Free-tier confirmation is not enabled"}))
        return 2

    client = genai.Client(
        api_key=settings.gemini_api_key,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    try:
        simple_ok, simple_text = _request_once(
            client, MinimalDiagnosticResponse, stage="minimal_two_string_fields"
        )
        if not simple_ok or simple_text is None:
            return 1
        try:
            MinimalDiagnosticResponse.model_validate_json(simple_text)
        except Exception:
            print(json.dumps({
                "stage": "minimal_two_string_fields",
                "success": False,
                "model": MODEL_OVERRIDE,
                "http_status": 200,
                "error_category": "response_validation",
            }, sort_keys=True))
            return 1
        print(json.dumps({
            "stage": "minimal_two_string_fields",
            "success": True,
            "model": MODEL_OVERRIDE,
            "response_validated": True,
        }, sort_keys=True))

        full_ok, full_text = _request_once(
            client, AIAnalysisResponse, stage="existing_AIAnalysisResponse"
        )
        if not full_ok or full_text is None:
            return 1
        try:
            verified = validate_and_verify_response(full_text, [])
        except Exception:
            print(json.dumps({
                "stage": "existing_AIAnalysisResponse",
                "success": False,
                "model": MODEL_OVERRIDE,
                "http_status": 200,
                "error_category": "response_validation",
            }, sort_keys=True))
            return 1
        print(json.dumps({
            "stage": "existing_AIAnalysisResponse",
            "success": True,
            "model": MODEL_OVERRIDE,
            "response_validated": True,
            "findings_count": len(verified.response.findings),
        }, sort_keys=True))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
