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
    # Comma-separated job kinds this worker process runs; empty runs every kind. Lets extraction workers
    # (slow, network-bound) scale separately from preparation workers (CPU-bound), e.g.
    # WORKER_KINDS=document.extract.
    worker_kinds: str = ""

    # --- Extraction (architecture doc §6). Model ids and effort are configuration, chosen by the eval. ---
    extraction_provider: Literal["anthropic", "fake"] = "anthropic"
    # Optional: without it the SDK resolves credentials itself (ANTHROPIC_API_KEY in the process
    # environment, or an `ant auth login` profile on a developer machine).
    anthropic_api_key: SecretStr | None = None
    extraction_model: str = "claude-opus-5-5"
    # Second, stronger model tried once when the first output fails the schema or arithmetic checks.
    extraction_escalation_model: str | None = None
    extraction_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    extraction_max_pages: int = Field(default=50, ge=1, le=100)
    extraction_max_output_tokens: int = Field(default=64000, ge=4000, le=128000)
    # A page counts as having a usable text layer at this many characters; otherwise pages go as images.
    extraction_stall_seconds: int = Field(default=300, ge=30)  # longest silence between streamed chunks
    extraction_call_deadline_seconds: int = Field(default=1200, ge=60)  # longest single model call
    extraction_min_text_chars: int = Field(default=20, ge=1, le=1000)

    # --- SMS one-time codes. `disabled`: firms cannot choose SMS. `fake`: kept in memory for tests, never sent,
    # refused in production. The AWS SNS sender is pending (see the architecture doc, decision 19). ---
    sms_provider: Literal["disabled", "fake"] = "disabled"
    # Must match the DLT-registered template word for word in India; {code} is replaced.
    sms_otp_template: str = (
        "{code} is your gstin-docai sign-in code. It expires in 5 minutes. Do not share it."
    )
    otp_ttl_seconds: int = Field(default=300, ge=60, le=900)
    otp_resend_seconds: int = Field(default=60, ge=10)
    otp_max_per_hour: int = Field(default=5, ge=1)
    otp_max_attempts: int = Field(default=5, ge=1)

    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        if self.env == "production" and self.scanner == "disabled":
            raise ValueError("SCANNER=disabled is not allowed in production")
        if self.env == "production" and self.storage_dir is None:
            raise ValueError("STORAGE_DIR is required in production")
        if self.env == "production" and self.extraction_provider == "fake":
            raise ValueError("EXTRACTION_PROVIDER=fake is not allowed in production")
        if self.env == "production" and self.sms_provider == "fake":
            raise ValueError("SMS_PROVIDER=fake is not allowed in production")
        if "{code}" not in self.sms_otp_template:
            raise ValueError("SMS_OTP_TEMPLATE must contain {code}")
        return self

    @property
    def upload_max_file_bytes(self) -> int:
        return self.upload_max_file_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
