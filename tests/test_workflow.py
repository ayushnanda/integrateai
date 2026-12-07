"""Report, review and email, through the IncidentPilot workflow with a scripted LLM and a fake SMTP server."""
import json
import smtplib
from typing import ClassVar

import pytest

from incidentpilot.agent import SUBMIT_RCA
from incidentpilot.errors import ReviewError
from incidentpilot.notify import EmailNotifier
from incidentpilot.report import APPROVED, REJECTED, record_review
from incidentpilot.services import ServiceConfig
from incidentpilot.settings import Settings, SmtpSettings
from incidentpilot.workflow import IncidentPilot
from tests.conftest import ScriptedLLM, call, rca_args, tool_turn

SMTP = {"SMTP_HOST": "smtp.example.com", "SMTP_FROM": "bot@example.com", "SMTP_USERNAME": "bot",
        "SMTP_PASSWORD": "pw", "EMAIL_REVIEWERS": "oncall@example.com", "EMAIL_TEAM": "team@example.com"}


class FakeSMTP:
    sent: ClassVar[list] = []
    fail = False

    def __init__(self, host, port, timeout):
        self.host, self.port, self.calls = host, port, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user))

    def send_message(self, message):
        if FakeSMTP.fail:
            raise smtplib.SMTPServerDisconnected("gone")
        FakeSMTP.sent.append((message, self.calls))


@pytest.fixture(autouse=True)
def reset_smtp():
    FakeSMTP.sent, FakeSMTP.fail = [], False


@pytest.fixture
def pilot(tmp_path, skills):
    def make(script, env=SMTP):
        settings = Settings.from_env({**env, "INCIDENTPILOT_REPORTS_DIR": str(tmp_path / "rca")})
        return IncidentPilot(settings, llm=ScriptedLLM(script), skills=skills,
                             notifier=EmailNotifier(settings.smtp, smtp_factory=FakeSMTP))
    return make


def run(pilot_factory, demo_build, demo, demo_log, script=None, **kwargs):
    pilot = pilot_factory(script or [tool_turn(call(SUBMIT_RCA, **rca_args(demo.bug_commit)))])
    service = ServiceConfig(name="demo-orders-service", repo=str(demo_build[0]))
    return pilot, pilot.investigate(service, demo_log, "Checkout | failing", demo.window_from, demo.window_to, **kwargs)


def test_investigate_writes_draft_and_emails_reviewers(pilot, demo_build, demo, demo_log):
    _, outcome = run(pilot, demo_build, demo, demo_log)
    report = (outcome.folder / "report.md").read_text(encoding="utf-8")
    assert outcome.folder.name.endswith("-checkout-failing")
    assert report.startswith("# RCA: Checkout | failing\n") and "**Status:** DRAFT" in report
    assert demo.bug_commit[:10] in report and "NullPointerException" in report and "Agent audit trail" in report
    record = json.loads((outcome.folder / "investigation.json").read_text(encoding="utf-8"))
    assert record["status"] == "DRAFT" and record["suspect_commits"][0]["id"] == demo.bug_commit
    assert outcome.error_groups and outcome.emailed

    message, calls = FakeSMTP.sent[0]
    assert message["To"] == "oncall@example.com" and message["Subject"] == "[RCA draft] Checkout | failing"
    assert calls == ["starttls", ("login", "bot")]
    assert [p.get_filename() for p in message.iter_attachments()] == ["report.md"]


def test_approve_preserves_reviewer_edits_and_emails_team(pilot, demo_build, demo, demo_log):
    p, outcome = run(pilot, demo_build, demo, demo_log)
    report = outcome.folder / "report.md"
    report.write_text(report.read_text(encoding="utf-8") + "\nReviewer note: confirmed in staging.\n", encoding="utf-8")
    FakeSMTP.sent.clear()

    assert p.review(outcome.folder, True, "Asha", "LGTM") == APPROVED
    text = report.read_text(encoding="utf-8")
    assert "**Status:** APPROVED by Asha" in text and "LGTM" in text and "confirmed in staging" in text
    assert json.loads((outcome.folder / "investigation.json").read_text(encoding="utf-8"))["reviewed_by"] == "Asha"
    assert FakeSMTP.sent[0][0]["To"] == "team@example.com"
    with pytest.raises(ReviewError, match="already APPROVED"):
        p.review(outcome.folder, False, "Ben", "no")


def test_reject_requires_reason_and_emails_reviewers(pilot, demo_build, demo, demo_log):
    p, outcome = run(pilot, demo_build, demo, demo_log, send_email=False)
    assert not FakeSMTP.sent
    with pytest.raises(ReviewError, match="reason"):
        record_review(outcome.folder, False, "Ben", "  ")
    with pytest.raises(ReviewError, match="reviewer"):
        record_review(outcome.folder, True, " ")
    assert p.review(outcome.folder, False, "Ben", "wrong commit") == REJECTED
    assert FakeSMTP.sent[0][0]["Subject"].startswith("[RCA rejected]")


def test_email_is_skipped_when_not_configured_and_failures_do_not_raise(pilot, demo_build, demo, demo_log, tmp_path):
    _, outcome = run(lambda script: pilot(script, env={}), demo_build, demo, demo_log)
    assert not outcome.emailed and not FakeSMTP.sent
    FakeSMTP.fail = True
    notifier = EmailNotifier(SmtpSettings(host="h", sender="s@example.com"), smtp_factory=FakeSMTP)
    assert notifier.send(["a@example.com"], "subject", "body") is False


def test_missing_log_file(pilot, demo_build, tmp_path):
    with pytest.raises(FileNotFoundError):
        pilot([]).investigate(ServiceConfig(name="x", repo=str(demo_build[0])), tmp_path / "nope.log", "t")


def test_review_of_missing_report(tmp_path):
    with pytest.raises(ReviewError, match="no report"):
        record_review(tmp_path, True, "Asha")
