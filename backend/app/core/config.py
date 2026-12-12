"""Runtime configuration. Everything comes from the environment; nothing secret has a default."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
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

    # --- Document storage (architecture doc §6.1). S3 arrives with the infrastructure milestone (M6). ---
    storage_backend: Literal["local"] = "local"
    # Root folder for the local backend. Must be on a disk shared by the API and every worker.
    storage_dir: Path | None = None

    # --- Malware scanning. `disabled` is refused in production. ---
    scanner: Literal["clamd", "disabled"] = "clamd"
    clamd_host: str = "127.0.0.1"
    clamd_port: int = 3310
    clamd_timeout_seconds: int = Field(default=60, ge=1, le=600)

    # --- Upload limits ---
    upload_max_file_mb: int = Field(default=25, ge=1, le=100)
    upload_max_batch_mb: int = Field(default=500, ge=1, le=5000)
    zip_max_entries: int = Field(default=500, ge=1, le=5000)
    zip_max_uncompressed_mb: int = Field(default=500, ge=1, le=5000)
    zip_max_ratio: int = Field(default=100, ge=2, le=1000)  # per entry, uncompressed / compressed

    # --- Page preparation (runs in a child process with a time limit) ---
    max_pages_per_document: int = Field(default=100, ge=1, le=1000)
    render_long_edge_px: int = Field(default=2000, ge=500, le=5000)
    render_timeout_seconds: int = Field(default=120, ge=5, le=1800)

    # --- Worker and job queue ---
    job_lease_seconds: int = Field(default=600, ge=30, le=7200)
    worker_poll_seconds: float = Field(default=1.0, gt=0, le=60)

    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        if self.env == "production" and self.scanner == "disabled":
            raise ValueError("SCANNER=disabled is not allowed in production")
        if self.env == "production" and self.storage_dir is None:
            raise ValueError("STORAGE_DIR is required in production")
        return self

    @property
    def upload_max_file_bytes(self) -> int:
        return self.upload_max_file_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
