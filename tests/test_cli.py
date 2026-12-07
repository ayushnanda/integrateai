import pytest

from incidentpilot import cli
from incidentpilot.errors import InvestigationError


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in ("LLM_PROVIDER", "LLM_MODEL", "SMTP_HOST", "SMTP_FROM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INCIDENTPILOT_REPORTS_DIR", str(tmp_path / "rca"))


def test_skills_and_services(capsys):
    assert cli.main(["skills"]) == 0
    assert "log-analyzer" in capsys.readouterr().out
    assert cli.main(["services"]) == 0
    out = capsys.readouterr().out
    assert "demo-orders-service" in out and "$DEMO_MONGO_URI" in out


def test_parser_requires_a_target():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["analyze", "--log", "x.log"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["analyze", "--service", "a", "--repo", "b", "--log", "x.log"])
    args = cli.build_parser().parse_args(["analyze", "--repo", "r", "--log", "x.log", "--from", "2026-11-03T15:00"])
    assert args.start.tzinfo is not None


def test_errors_are_reported_without_traceback(capsys, monkeypatch):
    assert cli.main(["analyze", "--service", "missing", "--log", "x.log"]) == 1
    assert "unknown service" in capsys.readouterr().err
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert cli.main(["skills"]) == 1
    assert "LLM_MODEL" in capsys.readouterr().err


def test_investigation_failure_prints_audit_trail(capsys, monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise InvestigationError("the model declined to answer", [])
    monkeypatch.setattr(cli.IncidentPilot, "investigate", fail)
    log = tmp_path / "x.log"
    log.write_text("", encoding="utf-8")
    assert cli.main(["analyze", "--repo", str(tmp_path), "--log", str(log)]) == 1
    assert "Investigation failed" in capsys.readouterr().err


def test_reject_needs_existing_report(capsys, tmp_path):
    assert cli.main(["reject", str(tmp_path), "--by", "Ben", "--reason", "wrong", "--no-email"]) == 1
    assert "no report" in capsys.readouterr().err
