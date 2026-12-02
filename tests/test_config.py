"""Tests for safe environment-backed settings."""

from config.settings import DEFAULT_GEMINI_MODEL, get_settings


def test_missing_api_key_uses_safe_defaults(monkeypatch):
    # Empty process values intentionally mask any developer-local .env during this test.
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GEMINI_MODEL", "")

    settings = get_settings()

    assert settings.gemini_api_key is None
    assert settings.gemini_model == DEFAULT_GEMINI_MODEL
    assert settings.gemini_configured is False
    assert settings.configuration_warnings


def test_environment_values_are_loaded(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-value")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")

    settings = get_settings()

    assert settings.gemini_api_key == "test-key-value"
    assert settings.gemini_model == "test-model"
    assert settings.gemini_configured is True
    assert settings.configuration_warnings == ()


def test_blank_model_falls_back_to_default(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "   ")

    assert get_settings().gemini_model == DEFAULT_GEMINI_MODEL


def test_free_tier_must_be_explicitly_confirmed(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_CONFIRMED", "true")
    assert get_settings().gemini_free_tier_confirmed is True

    monkeypatch.setenv("GEMINI_FREE_TIER_CONFIRMED", "yes")
    assert get_settings().gemini_free_tier_confirmed is False
