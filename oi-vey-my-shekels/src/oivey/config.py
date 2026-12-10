"""Settings loaded from the environment / .env file. Secrets never live in code."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

def _project_root() -> Path:
    # Editable install / running from the repo: src/oivey/config.py -> project root.
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").exists():
        return root
    return Path.cwd()  # installed as a normal package: use the folder you run it from


PROJECT_ROOT = _project_root()
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "oivey.db"


@dataclass(frozen=True)
class Settings:
    finnhub_api_key: str | None
    telegram_bot_token: str | None
    telegram_chat_id: str | None
    db_path: Path
    desktop_notify: bool = False


def load_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)

    def _get(name: str) -> str | None:
        value = os.getenv(name, "").strip()
        return value or None

    db = _get("OIVEY_DB_PATH")
    return Settings(
        finnhub_api_key=_get("FINNHUB_API_KEY"),
        telegram_bot_token=_get("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_get("TELEGRAM_CHAT_ID"),
        db_path=Path(db) if db else DEFAULT_DB_PATH,
        desktop_notify=(_get("OIVEY_DESKTOP_NOTIFY") or "").lower() in ("1", "true", "yes", "on"),
    )
