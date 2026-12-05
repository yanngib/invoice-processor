"""Runtime settings, read from environment (Docker secrets supported via *_FILE)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _secret(name: str, default: str | None = None) -> str | None:
    """Read NAME, or the file named by NAME_FILE (Docker secrets)."""
    path = os.environ.get(f"{name}_FILE")
    if path and Path(path).exists():
        return Path(path).read_text().strip()
    return os.environ.get(name, default)


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: os.environ.get("IG_DB_PATH", "data/invoiceguard.db"))
    checkpoint_path: str = field(default_factory=lambda: os.environ.get("IG_CHECKPOINT_PATH", "data/checkpoints.db"))
    policy_path: str = field(default_factory=lambda: os.environ.get("IG_POLICY_PATH", "config/policy.yaml"))
    # Secrets. Dev defaults are intentionally obvious and refused when IG_ENV=prod.
    account_pepper: str = field(default_factory=lambda: _secret("IG_ACCOUNT_PEPPER", "dev-pepper-change-me"))
    audit_key: str = field(default_factory=lambda: _secret("IG_AUDIT_KEY", "dev-audit-key-change-me"))
    token_key: str = field(default_factory=lambda: _secret("IG_TOKEN_KEY", "dev-token-key-change-me"))
    ingest_secret: str = field(default_factory=lambda: _secret("IG_INGEST_SECRET", "dev-ingest-secret"))
    env: str = field(default_factory=lambda: os.environ.get("IG_ENV", "dev"))
    # LLM (optional)
    anthropic_api_key: str | None = field(default_factory=lambda: _secret("ANTHROPIC_API_KEY"))
    # "key" (default): the LLM is used only when anthropic_api_key is set.
    # "profile": with no key, let the SDK resolve credentials itself (e.g. an `ant auth login` profile).
    anthropic_auth: str = field(default_factory=lambda: os.environ.get("IG_ANTHROPIC_AUTH", "key"))
    investigator_model: str = field(default_factory=lambda: os.environ.get("IG_INVESTIGATOR_MODEL", "claude-sonnet-5-5"))
    investigator_max_steps: int = field(default_factory=lambda: int(os.environ.get("IG_INVESTIGATOR_MAX_STEPS", "4")))
    investigator_max_tokens: int = field(default_factory=lambda: int(os.environ.get("IG_INVESTIGATOR_TOKEN_BUDGET", "6000")))
    investigator_timeout_s: float = field(default_factory=lambda: float(os.environ.get("IG_INVESTIGATOR_TIMEOUT", "20")))
    # Observability
    otlp_endpoint: str | None = field(default_factory=lambda: os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
    # API
    rate_limit_per_min: int = field(default_factory=lambda: int(os.environ.get("IG_RATE_LIMIT_PER_MIN", "120")))
    session_ttl_s: int = field(default_factory=lambda: int(os.environ.get("IG_SESSION_TTL", "28800")))

    @property
    def llm_enabled(self) -> bool:
        return bool(self.anthropic_api_key) or self.anthropic_auth == "profile"

    def validate_for_env(self) -> None:
        if self.env == "prod":
            bad = [n for n, v in {
                "IG_ACCOUNT_PEPPER": self.account_pepper, "IG_AUDIT_KEY": self.audit_key,
                "IG_TOKEN_KEY": self.token_key, "IG_INGEST_SECRET": self.ingest_secret,
            }.items() if v.startswith("dev-")]
            if bad:
                raise RuntimeError(f"Refusing to start in prod with dev secrets: {bad}")
