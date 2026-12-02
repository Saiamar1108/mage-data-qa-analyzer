"""Offline tests for the secure Google Gen AI provider boundary."""

from types import SimpleNamespace

from google.genai import errors
import pytest

from config.settings import Settings
from src.qa_analyst.ai.responses import AIAnalysisResponse
from src.qa_analyst.ai.gemini_provider import (
    GeminiErrorCategory,
    GeminiProvider,
    GeminiProviderError,
)


def make_settings(
    api_key: str | None = "test-key",
    model: str = "gemini-3.5-flash-lite",
    free_tier_confirmed: bool = True,
) -> Settings:
    return Settings(
        gemini_api_key=api_key,
        gemini_model=model,
        gemini_free_tier_confirmed=free_tier_confirmed,
    )


def test_missing_key_fails_without_constructing_client():
    called = False

    def factory(**kwargs):
        nonlocal called
        called = True
        raise AssertionError("client factory must not run")

    provider = GeminiProvider(make_settings(None), client_factory=factory)

    with pytest.raises(GeminiProviderError) as error:
        provider.generate_text("prompt")

    assert error.value.category is GeminiErrorCategory.CONFIGURATION
    assert called is False


def test_unverified_free_tier_disables_api_calls_even_with_key():
    called = False

    def factory(**kwargs):
        nonlocal called
        called = True
        raise AssertionError("client factory must not run")

    provider = GeminiProvider(make_settings(free_tier_confirmed=False), client_factory=factory)

    with pytest.raises(GeminiProviderError, match="free-tier eligibility") as error:
        provider.generate_text("prompt")

    assert error.value.category is GeminiErrorCategory.CONFIGURATION
    assert called is False


def test_provider_uses_configured_key_and_model_without_fallback():
    calls = []
    client = SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kwargs: calls.append(kwargs) or SimpleNamespace(text="analysis")
    ))
    factory_calls = []

    def factory(**kwargs):
        factory_calls.append(kwargs)
        return client

    provider = GeminiProvider(make_settings("test-key", "chosen-model"), client_factory=factory)

    assert provider.generate_text("safe prompt") == "analysis"
    assert factory_calls == [{"api_key": "test-key"}]
    assert calls == [{"model": "chosen-model", "contents": "safe prompt"}]


def test_structured_request_uses_pydantic_schema_and_json_mime_type():
    calls = []
    client = SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kwargs: calls.append(kwargs) or SimpleNamespace(text='{"findings": []}')
    ))
    provider = GeminiProvider(make_settings(), client=client)

    assert provider.generate_structured("return findings", AIAnalysisResponse) == '{"findings": []}'
    assert calls[0]["contents"] == "return findings"
    assert isinstance(calls[0]["contents"], str)
    assert set(calls[0]) == {"model", "contents", "config"}
    config = calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_schema is None
    schema = config.response_json_schema
    assert schema == AIAnalysisResponse.model_json_schema()
    assert schema["additionalProperties"] is False
    assert "additional_properties" not in str(schema)
    serialized_config = config.model_dump(by_alias=True, exclude_none=True, mode="json")
    assert serialized_config["responseJsonSchema"]["additionalProperties"] is False
    assert "responseSchema" not in serialized_config
    assert "additional_properties" not in str(serialized_config)

    # Gemini 3.5 Flash-Lite rejects deprecated sampling settings and prefilled
    # model turns. The provider must leave those settings unset and pass prompt
    # text for the SDK to encode as a user turn.
    for unsupported_parameter in (
        "temperature",
        "top_p",
        "top_k",
        "frequency_penalty",
        "presence_penalty",
        "thinking_budget",
        "thinking_config",
    ):
        assert getattr(config, unsupported_parameter, None) is None


@pytest.mark.parametrize(
    ("status_code", "category"),
    [
        (429, GeminiErrorCategory.QUOTA_EXHAUSTED),
        (401, GeminiErrorCategory.AUTHENTICATION),
        (403, GeminiErrorCategory.AUTHENTICATION),
        (404, GeminiErrorCategory.MODEL_UNAVAILABLE),
        (503, GeminiErrorCategory.SERVICE_UNAVAILABLE),
        (400, GeminiErrorCategory.REQUEST_FAILED),
    ],
)
def test_sdk_errors_are_safely_classified_without_leaking_provider_payload(status_code, category, caplog):
    client = SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kwargs: (_ for _ in ()).throw(
            errors.ClientError(status_code, {"error": {"message": "sensitive-key-or-prompt"}})
        )
    ))
    provider = GeminiProvider(make_settings(), client=client)

    with pytest.raises(GeminiProviderError) as error:
        provider.generate_text("prompt")

    assert error.value.category is category
    assert "sensitive-key-or-prompt" not in str(error.value)
    assert "sensitive-key-or-prompt" not in caplog.text
    if status_code == 429:
        assert "no retry" in str(error.value)


def test_network_failure_is_graceful_and_does_not_retry():
    calls = 0

    def fail(**kwargs):
        nonlocal calls
        calls += 1
        raise TimeoutError("sensitive transport details")

    provider = GeminiProvider(make_settings(), client=SimpleNamespace(models=SimpleNamespace(generate_content=fail)))

    with pytest.raises(GeminiProviderError) as error:
        provider.generate_text("prompt")

    assert error.value.category is GeminiErrorCategory.SERVICE_UNAVAILABLE
    assert calls == 1
    assert "sensitive transport details" not in str(error.value)


def test_empty_prompt_and_empty_response_are_not_reported_as_success():
    provider = GeminiProvider(make_settings(), client=SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kwargs: SimpleNamespace(text="  ")
    )))

    with pytest.raises(ValueError):
        provider.generate_text("  ")
    with pytest.raises(GeminiProviderError) as error:
        provider.generate_text("valid prompt")
    assert error.value.category is GeminiErrorCategory.REQUEST_FAILED
