"""Process settings and secrets, from environment variables only (no ``.env`` file is read).

They are separate on purpose: ``Settings`` is safe to load anywhere, while ``Secrets`` is created
only by code that needs the key, so commands such as ``info`` never read it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LogFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


class Settings(BaseSettings):
    """Non-secret settings (``SEC_LOG_LEVEL``, ``SEC_LOG_FORMAT``)."""

    model_config = SettingsConfigDict(env_prefix="SEC_", frozen=True, extra="ignore")

    log_level: LogLevel = LogLevel.INFO
    log_format: LogFormat = LogFormat.TEXT


class Secrets(BaseSettings):
    """API key (``SEC_GEMINI_API_KEY``). Nothing in the scaffold creates this class."""

    model_config = SettingsConfigDict(
        env_prefix="SEC_", frozen=True, extra="ignore", hide_input_in_errors=True
    )

    gemini_api_key: SecretStr | None = None
