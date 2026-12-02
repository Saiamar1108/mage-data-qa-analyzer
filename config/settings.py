"""Centralized, non-failing application settings."""

from dataclasses import dataclass
import os

from dotenv import load_dotenv


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables and .env."""

    gemini_api_key: str | None
    gemini_model: str
    gemini_free_tier_confirmed: bool = False

    @property
    def gemini_configured(self) -> bool:
        """Whether the minimum Gemini configuration is present."""
        return bool(self.gemini_api_key)

    @property
    def configuration_warnings(self) -> tuple[str, ...]:
        """Return safe configuration warnings without exposing secret values."""
        if not self.gemini_api_key:
            return ("GEMINI_API_KEY is not configured; Gemini features will be unavailable.",)
        return ()


def get_settings() -> Settings:
    """Load settings without failing when optional configuration is missing."""
    load_environment()
    api_key = os.getenv("GEMINI_API_KEY", "").strip() or None
    model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    free_tier_confirmed = os.getenv("GEMINI_FREE_TIER_CONFIRMED", "").strip().casefold() == "true"
    return Settings(
        gemini_api_key=api_key,
        gemini_model=model,
        gemini_free_tier_confirmed=free_tier_confirmed,
    )


def load_environment() -> None:
    """Load the shared .env source once without overriding process settings."""
    load_dotenv(override=False)
