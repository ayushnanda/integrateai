"""Runtime settings, read from environment variables and validated once at startup.

| Variable | Default | Meaning |
|---|---|---|
| LLM_PROVIDER | anthropic | `anthropic` or `openai` (any OpenAI-compatible server via OPENAI_BASE_URL) |
| LLM_MODEL | claude-opus-5-5 for anthropic | model id; required for openai |
| LLM_EFFORT | high | Anthropic effort level (low, medium, high, xhigh, max); `none` to omit |
| LLM_MAX_TOKENS | 16000 | max output tokens per model call |
| ANTHROPIC_FALLBACKS | true | server-side fallback model if the main model declines |
| ANTHROPIC_API_KEY / OPENAI_API_KEY / OPENAI_BASE_URL | | read by the provider SDKs |
| INCIDENTPILOT_MAX_TOOL_CALLS | 10 | tool calls per investigation (enforced in code) |
| INCIDENTPILOT_SKILL_TIMEOUT | 60 | seconds per skill script run |
| INCIDENTPILOT_LOOKBACK_DAYS | 7 | default git history window before the errors started |
| INCIDENTPILOT_SERVICES_FILE | services.yaml | service registry |
| INCIDENTPILOT_SKILLS_DIR | <project>/skills | skill folders |
| INCIDENTPILOT_REPORTS_DIR | rca | where reports are written |
| INCIDENTPILOT_REPO_CACHE | .cache/repos | clones of repositories given as git URLs |
| LOG_LEVEL | INFO | logging level |
| SMTP_HOST, SMTP_PORT (587), SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM, SMTP_STARTTLS (true) | | email delivery |
| EMAIL_REVIEWERS, EMAIL_TEAM | | comma-separated recipients of drafts / approved reports |
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import ConfigError

DEFAULT_MODELS = {"anthropic": "claude-opus-5-5"}
DEFAULT_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class SmtpSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    host: str | None = None
    port: int = Field(587, gt=0, lt=65536)
    username: str | None = None
    password: str | None = Field(None, repr=False)
    sender: str | None = None
    starttls: bool = True
    reviewers: tuple[str, ...] = ()
    team: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.sender)


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    llm_provider: Literal["anthropic", "openai"] = "anthropic"
    llm_model: str = Field(min_length=1)
    llm_effort: Effort | None = None
    llm_max_tokens: int = Field(16000, gt=0)
    anthropic_fallbacks: bool = True
    max_tool_calls: int = Field(10, ge=1, le=50)
    skill_timeout_s: int = Field(60, ge=1, le=600)
    lookback_days: int = Field(7, ge=1, le=365)
    max_commits: int = Field(30, ge=1, le=500)
    max_diff_chars: int = Field(8000, ge=500)
    services_file: Path = Path("services.yaml")
    skills_dir: Path = DEFAULT_SKILLS_DIR
    reports_dir: Path = Path("rca")
    repo_cache_dir: Path = Path(".cache/repos")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    smtp: SmtpSettings = SmtpSettings()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        def get(name: str) -> str | None:
            value = env.get(name, "").strip()
            return value or None

        def csv(name: str) -> tuple[str, ...]:
            return tuple(v.strip() for v in (get(name) or "").split(",") if v.strip())

        provider = (get("LLM_PROVIDER") or "anthropic").lower()
        model = get("LLM_MODEL") or DEFAULT_MODELS.get(provider)
        if not model:
            raise ConfigError(f"LLM_MODEL must be set when LLM_PROVIDER={provider}")
        effort = get("LLM_EFFORT") or ("high" if provider == "anthropic" else None)

        values = {
            "llm_provider": provider, "llm_model": model,
            "llm_effort": None if effort == "none" else effort,
            "llm_max_tokens": get("LLM_MAX_TOKENS"), "anthropic_fallbacks": get("ANTHROPIC_FALLBACKS"),
            "max_tool_calls": get("INCIDENTPILOT_MAX_TOOL_CALLS"), "skill_timeout_s": get("INCIDENTPILOT_SKILL_TIMEOUT"),
            "lookback_days": get("INCIDENTPILOT_LOOKBACK_DAYS"), "services_file": get("INCIDENTPILOT_SERVICES_FILE"),
            "skills_dir": get("INCIDENTPILOT_SKILLS_DIR"), "reports_dir": get("INCIDENTPILOT_REPORTS_DIR"),
            "repo_cache_dir": get("INCIDENTPILOT_REPO_CACHE"), "log_level": (get("LOG_LEVEL") or "INFO").upper(),
            "smtp": {
                k: v for k, v in {
                    "host": get("SMTP_HOST"), "port": get("SMTP_PORT"), "username": get("SMTP_USERNAME"),
                    "password": get("SMTP_PASSWORD"), "sender": get("SMTP_FROM"), "starttls": get("SMTP_STARTTLS"),
                    "reviewers": csv("EMAIL_REVIEWERS"), "team": csv("EMAIL_TEAM"),
                }.items() if v is not None},
        }
        try:
            return cls.model_validate({k: v for k, v in values.items() if v is not None})
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ConfigError(f"invalid configuration: {problems}") from exc
