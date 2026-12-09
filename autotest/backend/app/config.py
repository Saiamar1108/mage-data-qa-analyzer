"""Runtime settings. Secrets come only from environment variables / .env files."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
AUTOTEST_DIR = BACKEND_DIR.parent
REPO_ROOT = AUTOTEST_DIR.parent

# autotest/.env wins over the repository-level .env; real env vars win over both.
load_dotenv(AUTOTEST_DIR / ".env", override=False)
load_dotenv(REPO_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    gemini_api_key: str | None
    gemini_model: str
    max_screens: int
    nav_timeout_ms: int
    action_timeout_ms: int
    exec_timeout_s: int
    test_timeout_s: int = 90
    max_screens_full: int = 150  # "full coverage" runs: every page first, then every safe control
    explore_time_full_s: int = 1200
    exec_workers: int = 1  # parallel test processes for read-only tests (tests that change data run one at a time)
    explore_workers: int = 1  # full coverage: control probes observed side by side
    viewport: tuple[int, int] = (1280, 800)
    locale: str = "en-US"
    timezone: str = "UTC"

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)

    def context_options(self) -> dict:
        """Browser context settings shared by exploration and test execution, so both see the same layout."""
        return {"viewport": {"width": self.viewport[0], "height": self.viewport[1]}, "locale": self.locale,
                "timezone_id": self.timezone, "reduced_motion": "reduce"}

    def browser_env(self) -> dict[str, str]:
        """The same settings for the generated test suite (it reads them from its environment)."""
        return {"AUTOTEST_VIEWPORT": f"{self.viewport[0]}x{self.viewport[1]}", "AUTOTEST_LOCALE": self.locale,
                "AUTOTEST_TIMEZONE": self.timezone, "AUTOTEST_TEST_TIMEOUT_S": str(self.test_timeout_s)}


class ConfigError(ValueError):
    pass


_VIEWPORT = re.compile(r"^(\d{3,4})x(\d{3,4})$")
_LOCALE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
_TZ = re.compile(r"^[A-Za-z_]+(/[A-Za-z_+\-]+){0,2}$")


def _browser_settings() -> dict:
    browser = os.getenv("AUTOTEST_BROWSER", "chromium").strip().lower()
    if browser != "chromium":
        raise ConfigError(f"AUTOTEST_BROWSER={browser!r}: only Chromium is supported and tested. Firefox and WebKit "
                          "are not validated by this prototype's test suite, so they are refused rather than "
                          "offered untested.")
    m = _VIEWPORT.match(os.getenv("AUTOTEST_VIEWPORT", "1280x800").strip())
    if not m or not (320 <= int(m.group(1)) <= 3840 and 320 <= int(m.group(2)) <= 2160):
        raise ConfigError("AUTOTEST_VIEWPORT must look like 1280x800 (each side 320-3840 / 320-2160).")
    locale = os.getenv("AUTOTEST_LOCALE", "en-US").strip()
    if not _LOCALE.match(locale):
        raise ConfigError("AUTOTEST_LOCALE must look like en-US.")
    tz = os.getenv("AUTOTEST_TIMEZONE", "UTC").strip()
    if not _TZ.match(tz):
        raise ConfigError("AUTOTEST_TIMEZONE must be an IANA name such as UTC or Europe/London.")
    test_timeout = int(os.getenv("AUTOTEST_TEST_TIMEOUT_S", "90"))
    if not 5 <= test_timeout <= 1800:
        raise ConfigError("AUTOTEST_TEST_TIMEOUT_S must be between 5 and 1800.")
    return {"viewport": (int(m.group(1)), int(m.group(2))), "locale": locale, "timezone": tz,
            "test_timeout_s": test_timeout}


def get_settings() -> Settings:
    data_dir = Path(os.getenv("AUTOTEST_DATA_DIR", str(BACKEND_DIR / "data")))
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=data_dir,
        gemini_api_key=(os.getenv("GEMINI_API_KEY") or "").strip() or None,
        gemini_model=(os.getenv("GEMINI_MODEL") or "").strip() or "gemini-3.5-flash-lite",
        max_screens=int(os.getenv("AUTOTEST_MAX_SCREENS", "15")),
        nav_timeout_ms=int(os.getenv("AUTOTEST_NAV_TIMEOUT_MS", "15000")),
        action_timeout_ms=int(os.getenv("AUTOTEST_ACTION_TIMEOUT_MS", "5000")),
        exec_timeout_s=int(os.getenv("AUTOTEST_EXEC_TIMEOUT_S", "300")),
        max_screens_full=int(os.getenv("AUTOTEST_MAX_SCREENS_FULL", "150")),
        explore_time_full_s=int(os.getenv("AUTOTEST_EXPLORE_TIME_FULL_S", "1200")),
        exec_workers=max(1, min(8, int(os.getenv("AUTOTEST_EXEC_WORKERS", str(min(4, os.cpu_count() or 1)))))),
        explore_workers=max(1, min(8, int(os.getenv("AUTOTEST_EXPLORE_WORKERS", str(min(4, os.cpu_count() or 1)))))),
        **_browser_settings(),
    )
