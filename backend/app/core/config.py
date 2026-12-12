"""Runtime configuration. Everything comes from the environment; nothing secret has a default."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: Literal["local", "test", "production"] = "production"
    # App connection: the non-owner role `gstin_app`, subject to row-level security.
    database_url: SecretStr
    # Owner connection: migrations and bootstrap CLI only. Never used by the API.
    database_migration_url: SecretStr | None = None

    session_idle_minutes: int = Field(default=30, ge=5, le=240)
    session_absolute_hours: int = Field(default=12, ge=1, le=24)
    cookie_secure: bool = True
    # Fernet key (urlsafe base64, 32 bytes) used to encrypt TOTP secrets at rest.
    mfa_encryption_key: SecretStr

    login_max_failures: int = 5
    login_lockout_minutes: int = 15


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
