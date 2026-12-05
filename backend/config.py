"""Runtime configuration. Every value can be overridden with an environment variable
prefixed with ``INVOICE_`` (e.g. ``INVOICE_MAX_FILE_MB=10``) or in a ``.env`` file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INVOICE_", env_file=".env", extra="ignore")

    # Vision provider
    provider: str = "anthropic"  # "anthropic" is the only real adapter in the MVP
    model: str = "claude-opus-5-5"
    second_model: str | None = None  # optional model for the "alternate_prompt" recovery action
    effort: str = "high"

    # Limits
    max_file_mb: int = 25
    max_pages: int = 50
    max_concurrent_jobs: int = 2
    max_recovery_attempts: int = 3
    retention_minutes: int = 30
    max_image_pixels: int = 60_000_000  # refuse to decode embedded images above this (decompression bombs)
    max_images_per_request: int = 20

    # Validation
    rounding_tolerance_units: int = 1  # allowed difference, in minor currency units

    # HTTP
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
