"""Runtime settings. Secrets come only from environment variables / .env files."""

from __future__ import annotations

import os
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

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)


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
    )
