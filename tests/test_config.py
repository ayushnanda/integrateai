from __future__ import annotations

import pytest

from integrateai.config import ConfigError, Settings

ENV_VARS = [
    "LLM_PROVIDER",
    "LLM_MODEL",
    "INTEGRATEAI_DB_URL",
    "RUN_TIMEOUT_SECONDS",
    "MAX_FIX_ATTEMPTS",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "INTEGRATEAI_TEMPLATE_DIR",
    "AUTO_PROPOSE",
]


@pytest.mark.parametrize("value, expected", [(None, True), ("false", False), ("0", False), ("yes", True)])
def test_auto_propose(monkeypatch, value, expected):
    if value is not None:
        monkeypatch.setenv("AUTO_PROPOSE", value)
    assert Settings.from_env().auto_propose is expected


def test_template_dir(monkeypatch, tmp_path):
    assert Settings.from_env().template_dir is None
    monkeypatch.setenv("INTEGRATEAI_TEMPLATE_DIR", str(tmp_path))
    assert Settings.from_env().template_dir == str(tmp_path)
    monkeypatch.setenv("INTEGRATEAI_TEMPLATE_DIR", str(tmp_path / "missing"))
    with pytest.raises(ConfigError, match="existing folder"):
        Settings.from_env()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults():
    settings = Settings.from_env()
    assert settings.llm_provider == "anthropic"
    assert settings.llm_model.startswith("claude-")
    assert settings.run_timeout_seconds == 60
    assert settings.max_fix_attempts == 3
    assert settings.low_confidence_threshold == 0.7


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "OpenAI")
    monkeypatch.setenv("LLM_MODEL", "some-model")
    monkeypatch.setenv("INTEGRATEAI_DB_URL", "sqlite:///other.db")
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", "30")

    settings = Settings.from_env()

    assert settings.llm_provider == "openai"
    assert settings.llm_model == "some-model"
    assert settings.database_url == "sqlite:///other.db"
    assert settings.run_timeout_seconds == 30


def test_openai_gets_its_own_default_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert not Settings.from_env().llm_model.startswith("claude-")


def test_unknown_provider_rejected(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mystery")
    with pytest.raises(ConfigError, match="LLM_PROVIDER"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["abc", "0", "-5"])
def test_bad_integer_rejected(monkeypatch, value):
    monkeypatch.setenv("MAX_FIX_ATTEMPTS", value)
    with pytest.raises(ConfigError, match="MAX_FIX_ATTEMPTS"):
        Settings.from_env()


def test_api_key_read_from_env_and_never_stored(monkeypatch):
    settings = Settings.from_env()
    assert settings.api_key() is None

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")
    assert settings.api_key() == "sk-test-secret"
    assert "sk-test-secret" not in repr(settings)


def test_api_key_matches_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    assert Settings.from_env().api_key() == "openai-key"
