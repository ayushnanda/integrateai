"""Application settings, read from environment variables.

Secrets (LLM keys, the app API key) come from the environment only and are never logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

SUPPORTED_PROVIDERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
DEFAULT_MODELS = {"anthropic": "claude-opus-5-5", "openai": "gpt-4o"}


class ConfigError(ValueError):
    """Raised when an environment variable holds an invalid value."""


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./integrateai.db"
    llm_provider: str = "anthropic"
    llm_model: str = DEFAULT_MODELS["anthropic"]
    run_timeout_seconds: int = 60
    max_fix_attempts: int = 3
    low_confidence_threshold: float = 0.7
    # Optional folder of your own Jinja2 templates; files there override the defaults.
    template_dir: str | None = None
    # Create → the agent proposes the first mapping right away (override per request).
    auto_propose: bool = True
    # If set, every /api call must send it in the X-API-Key header. Empty = open (local use).
    app_api_key: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> Settings:
        provider = os.environ.get("LLM_PROVIDER", "anthropic").strip().lower()
        if provider not in SUPPORTED_PROVIDERS:
            raise ConfigError(
                f"LLM_PROVIDER must be one of {sorted(SUPPORTED_PROVIDERS)}, got {provider!r}"
            )
        return cls(
            database_url=os.environ.get("INTEGRATEAI_DB_URL", cls.database_url),
            llm_provider=provider,
            llm_model=os.environ.get("LLM_MODEL", DEFAULT_MODELS[provider]),
            run_timeout_seconds=_int_env("RUN_TIMEOUT_SECONDS", cls.run_timeout_seconds),
            max_fix_attempts=_int_env("MAX_FIX_ATTEMPTS", cls.max_fix_attempts),
            template_dir=_dir_env("INTEGRATEAI_TEMPLATE_DIR"),
            auto_propose=os.environ.get("AUTO_PROPOSE", "true").strip().lower() not in ("0", "false", "no"),
            app_api_key=(os.environ.get("INTEGRATEAI_API_KEY") or "").strip() or None,
        )

    def api_key(self) -> str | None:
        """The configured LLM provider's key, read fresh from the environment."""
        return os.environ.get(SUPPORTED_PROVIDERS[self.llm_provider]) or None


def _dir_env(name: str) -> str | None:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    if not os.path.isdir(raw):
        raise ConfigError(f"{name} must be an existing folder, got {raw!r}")
    return raw


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {value}")
    return value
