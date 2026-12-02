"""Secure, synchronous boundary around the official Google Gen AI SDK."""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from google import genai
from google.genai import errors
import httpx
from pydantic import BaseModel
from google.genai import types

from config.settings import Settings, get_settings
from utils.logger import get_logger


class GeminiErrorCategory(str, Enum):
    """Safe error classes exposed to callers without provider payloads."""

    CONFIGURATION = "configuration"
    AUTHENTICATION = "authentication"
    QUOTA_EXHAUSTED = "quota_exhausted"
    MODEL_UNAVAILABLE = "model_unavailable"
    SERVICE_UNAVAILABLE = "service_unavailable"
    REQUEST_FAILED = "request_failed"


@dataclass(frozen=True)
class GeminiProviderError(RuntimeError):
    """Provider failure with a safe message and optional HTTP status."""

    category: GeminiErrorCategory
    message: str
    status_code: int | None = None

    def __str__(self) -> str:
        return self.message


class GeminiProvider:
    """Call one explicitly configured Gemini model through google-genai.

    The SDK client is created lazily, so importing the provider or running
    deterministic analysis never requires an API key or opens a connection.
    No retries, billing changes, key logging, or model fallback are performed.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any | None = None,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client
        self._client_factory = client_factory or genai.Client
        self._logger = get_logger(__name__)

    @property
    def model(self) -> str:
        """Return the configured model ID; no alternative is selected."""
        return self._settings.gemini_model

    def _get_client(self) -> Any:
        if not self._settings.gemini_free_tier_confirmed:
            raise GeminiProviderError(
                GeminiErrorCategory.CONFIGURATION,
                "Gemini requests are disabled until free-tier eligibility and quota are confirmed in Google AI Studio.",
            )
        if not self._settings.gemini_api_key:
            raise GeminiProviderError(
                GeminiErrorCategory.CONFIGURATION,
                "GEMINI_API_KEY is not configured; Gemini requests are unavailable.",
            )
        if self._client is None:
            try:
                self._client = self._client_factory(api_key=self._settings.gemini_api_key)
            except Exception as exc:
                self._raise_mapped_error(exc)
        return self._client

    def generate_text(self, prompt: str) -> str:
        """Generate text using only the configured model.

        The caller is responsible for minimizing/redacting source data before
        sending it to the external Gemini service.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        return self._generate(prompt)

    def generate_structured(self, prompt: str, response_schema: type[BaseModel]) -> str:
        """Generate JSON constrained by a Pydantic JSON Schema.

        ``response_json_schema`` avoids a legacy SDK conversion path that can
        serialize ``additionalProperties`` as the invalid API field
        ``additional_properties`` for strict Pydantic models.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if not isinstance(response_schema, type) or not issubclass(response_schema, BaseModel):
            raise TypeError("response_schema must be a Pydantic BaseModel class")
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=response_schema.model_json_schema(),
        )
        return self._generate(prompt, config=config)

    def _generate(self, prompt: str, *, config: Any | None = None) -> str:
        client = self._get_client()
        try:
            request = {"model": self.model, "contents": prompt}
            if config is not None:
                request["config"] = config
            response = client.models.generate_content(**request)
        except Exception as exc:
            self._raise_mapped_error(exc)
        response_text = getattr(response, "text", None)
        if not isinstance(response_text, str) or not response_text.strip():
            raise GeminiProviderError(
                GeminiErrorCategory.REQUEST_FAILED,
                "Gemini returned no text content.",
            )
        return response_text

    def _raise_mapped_error(self, exc: Exception) -> None:
        """Map SDK/network errors without logging raw request or response data."""
        status_code = getattr(exc, "code", None)
        if isinstance(exc, (errors.APIError, errors.ClientError, errors.ServerError)):
            if status_code == 429:
                category = GeminiErrorCategory.QUOTA_EXHAUSTED
                message = "Gemini quota or rate limit was reached; no retry or fallback was attempted."
            elif status_code in (401, 403):
                category = GeminiErrorCategory.AUTHENTICATION
                message = "Gemini rejected the configured credentials or project access."
            elif status_code == 404:
                category = GeminiErrorCategory.MODEL_UNAVAILABLE
                message = f"Configured Gemini model '{self.model}' is unavailable to this project."
            elif status_code is not None and status_code >= 500:
                category = GeminiErrorCategory.SERVICE_UNAVAILABLE
                message = "Gemini service is temporarily unavailable."
            else:
                category = GeminiErrorCategory.REQUEST_FAILED
                message = "Gemini request failed; provider response details were withheld."
        elif isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, TimeoutError, ConnectionError)):
            category = GeminiErrorCategory.SERVICE_UNAVAILABLE
            message = "Gemini could not be reached; check connectivity and retry later."
        else:
            category = GeminiErrorCategory.REQUEST_FAILED
            message = "Gemini request could not be completed; sensitive details were withheld."

        self._logger.error("Gemini request failed (category=%s, status=%s).", category.value, status_code)
        raise GeminiProviderError(category, message, status_code) from None
