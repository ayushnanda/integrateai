import pytest

from incidentpilot.errors import ConfigError
from incidentpilot.services import load_services
from incidentpilot.settings import Settings


def test_defaults_to_claude():
    s = Settings.from_env({})
    assert (s.llm_provider, s.llm_model, s.llm_effort, s.max_tool_calls) == ("anthropic", "claude-opus-5-5", "high", 10)
    assert not s.smtp.enabled


def test_openai_requires_a_model():
    with pytest.raises(ConfigError, match="LLM_MODEL"):
        Settings.from_env({"LLM_PROVIDER": "openai"})
    s = Settings.from_env({"LLM_PROVIDER": "OpenAI", "LLM_MODEL": "my-model"})
    assert (s.llm_provider, s.llm_model, s.llm_effort) == ("openai", "my-model", None)


def test_email_settings_and_password_not_in_repr():
    s = Settings.from_env({"SMTP_HOST": "smtp.example.com", "SMTP_FROM": "bot@example.com", "SMTP_PASSWORD": "pw",
                           "EMAIL_REVIEWERS": "a@example.com, b@example.com", "EMAIL_TEAM": ""})
    assert s.smtp.enabled and s.smtp.reviewers == ("a@example.com", "b@example.com") and s.smtp.team == ()
    assert "pw" not in repr(s)


@pytest.mark.parametrize("env", [
    {"LLM_PROVIDER": "gemini", "LLM_MODEL": "x"}, {"INCIDENTPILOT_MAX_TOOL_CALLS": "0"},
    {"LLM_EFFORT": "turbo"}, {"SMTP_PORT": "abc"},
])
def test_invalid_values_raise_config_error(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_effort_none_is_omitted():
    assert Settings.from_env({"LLM_EFFORT": "none"}).llm_effort is None


def test_load_services_resolves_paths(tmp_path):
    path = tmp_path / "services.yaml"
    path.write_text("""
services:
  orders:
    repo: ../orders
    database: {uri_env: ORDERS_URI, name: orders, allowed_collections: [orders]}
  remote:
    repo: https://github.com/example/remote.git
""", encoding="utf-8")
    services = load_services(path)
    assert services["orders"].repo == str((tmp_path.parent / "orders").resolve())
    assert services["remote"].repo == "https://github.com/example/remote.git" and services["remote"].database is None
    db = services["orders"].database
    assert "email" in db.masked_fields
    assert db.uri({"ORDERS_URI": "mongodb://x"}) == "mongodb://x"
    with pytest.raises(ConfigError, match="ORDERS_URI"):
        db.uri({})


@pytest.mark.parametrize("text", [
    "services: {}", "nope: 1", "services:\n  a: {repo: x, extra: 1}",
    "services:\n  a: {repo: x, database: {uri_env: 'bad name', name: d, allowed_collections: [c]}}",
    "services:\n  a: {repo: x, database: {uri_env: OK, name: d, allowed_collections: []}}",
])
def test_invalid_services(tmp_path, text):
    path = tmp_path / "services.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_services(path)


def test_project_services_file_is_valid():
    assert "demo-orders-service" in load_services(__import__("pathlib").Path("services.yaml"))
