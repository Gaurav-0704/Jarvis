"""Runtime settings, read from environment variables (prefix ``JARVIS_``).

Secrets are ``SecretStr`` so they never appear in ``repr`` or logs. Every
secret value is also registered with the log redactor at startup.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Deployment environment."""

    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """All runtime configuration for the core service."""

    model_config = SettingsConfigDict(env_prefix="JARVIS_", extra="ignore")

    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"

    def secret_values(self) -> list[str]:
        """Return every secret value so the log redactor can mask it."""
        values: list[str] = []
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                raw = value.get_secret_value()
                if raw:
                    values.append(raw)
            elif isinstance(value, dict):
                values.extend(
                    v.get_secret_value()
                    for v in value.values()
                    if isinstance(v, SecretStr)
                )
        return values


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once)."""
    return Settings()
