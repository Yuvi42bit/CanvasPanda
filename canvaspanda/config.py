"""Where CanvasPanda keeps its settings and databases.

Everything is in ~/.canvaspanda (set CANVASPANDA_HOME to move it):
    .env         CANVAS_BASE_URL, CANVAS_API_TOKEN, optional
                 CANVASPANDA_MODEL, TIMEZONE and SYNC_LOOKBACK_DAYS
    apikey.txt   OpenRouter key
    *.db         see db.py
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values, set_key

DATA_DIR = Path(os.getenv("CANVASPANDA_HOME") or Path.home() / ".canvaspanda")


def get(name: str) -> str:
    """A setting from .env, else the environment, or "" if unset.

    .env wins, so a token you just entered replaces an old one set elsewhere.
    """
    return dotenv_values(DATA_DIR / ".env").get(name) or os.getenv(name) or ""


def save(**settings: str) -> None:
    """Store settings in .env, keeping the others."""
    path = _private_file(".env")
    for name, value in settings.items():
        set_key(path, name, value)


def get_api_key() -> str:
    path = DATA_DIR / "apikey.txt"
    return path.read_text(encoding="utf-8-sig").strip() if path.is_file() else ""


def save_api_key(key: str) -> None:
    _private_file("apikey.txt").write_text(key + "\n", encoding="utf-8")


def _private_file(name: str) -> Path:
    """A file in DATA_DIR that other users of this computer can't read."""
    DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = DATA_DIR / name
    path.touch(mode=0o600)
    return path
