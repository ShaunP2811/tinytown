"""Runtime configuration, loaded from environment / .env.

Every knob has a sane default so the sim runs with zero setup. If no API key is
present the LLM client transparently falls back to mock mode.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="", extra="ignore", case_sensitive=False
    )

    # --- LLM ---
    provider: str = Field(default="claude", alias="TINYTOWN_PROVIDER")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    model: str = Field(default="claude-haiku-4-5-20251001", alias="TINYTOWN_MODEL")

    # --- Budget guard ---
    max_calls_per_minute: int = Field(default=30, alias="TINYTOWN_MAX_CALLS_PER_MINUTE")
    cache: bool = Field(default=True, alias="TINYTOWN_CACHE")

    # --- Simulation ---
    tick_seconds: float = Field(default=1.5, alias="TINYTOWN_TICK_SECONDS")
    decide_every: int = Field(default=6, alias="TINYTOWN_DECIDE_EVERY")
    reflect_every: int = Field(default=40, alias="TINYTOWN_REFLECT_EVERY")
    db_path: str = Field(default="tinytown.db", alias="TINYTOWN_DB")
    fresh: bool = Field(default=False, alias="TINYTOWN_FRESH")

    villagers_file: str = Field(default="villagers.yaml", alias="TINYTOWN_VILLAGERS")

    @property
    def mock_mode(self) -> bool:
        """True when we have no way (or no wish) to reach a real provider."""
        return self.provider.lower() == "mock" or not self.anthropic_api_key.strip()

    def resolve(self, path_str: str) -> str | Path:
        """Resolve a possibly-relative path against the repo root.

        The SQLite in-memory sentinel (``:memory:``) is passed through untouched.
        """
        if path_str == ":memory:" or path_str.startswith("file:"):
            return path_str
        p = Path(path_str)
        return p if p.is_absolute() else ROOT / p


@lru_cache
def get_settings() -> Settings:
    # Load .env manually is handled by pydantic-settings; env vars still win.
    return Settings()  # type: ignore[call-arg]


# Allow tests to override the DB path without touching the real one.
def settings_for_test(db_path: str) -> Settings:
    os.environ.setdefault("ANTHROPIC_API_KEY", "")
    s = Settings()  # type: ignore[call-arg]
    s.db_path = db_path
    return s
