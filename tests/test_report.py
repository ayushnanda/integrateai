import json

import pytest
from conftest import FakeClaude, final, rca, tools

from incidentpilot.__main__ import main
from incidentpilot.agent import IncidentAgent
from incidentpilot.db_query import DbQuery
from incidentpilot.git_tools import GitTools
from incidentpilot.log_analyzer import analyze_file
from incidentpilot.report import review, save


@pytest.fixture
def folder(config, orders_db, incident, demo):
    client = FakeClaude(tools(("analyze_logs", {})), final(rca(demo.built[0].bug_commit)))
    inv = IncidentAgent(client, config, DbQuery(orders_db, config), GitTools(config)).investigate(incident)
    groups = analyze_file(incident.log_path, incident.start, incident.end)
    return save(incident, inv, groups, config.reports_dir, config.model)


def test_report_contains_every_section(folder, demo):
    md = (folder / "report.md").read_text(encoding="utf-8")
    assert md.startswith("# RCA: Checkout failing")
    assert "**Status:** DRAFT" in md
    for section in ("## Summary", "## Root cause", "## Evidence", "## Suggested fix", "```diff", "## Tests to add",
                    "## Suspect commits", "## Error groups", "## Agent audit trail"):
        assert section in md
    assert demo.built[0].bug_commit[:10] in md
    record = json.loads((folder / "investigation.json").read_text(encoding="utf-8"))
    assert record["status"] == "DRAFT" and record["audit_trail"][0]["tool"] == "analyze_logs"


def test_approve_keeps_reviewer_edits(folder):
    md = folder / "report.md"
    md.write_text(md.read_text(encoding="utf-8").replace("Restore the null/blank check.", "Reviewer's own fix."),
                  encoding="utf-8")
    assert review(folder, True, "Ayush", "looks right") == "APPROVED"
    text = md.read_text(encoding="utf-8")
    assert "**Status:** APPROVED by Ayush on" in text and "looks right" in text
    assert "Reviewer's own fix." in text
    assert json.loads((folder / "investigation.json").read_text())["reviewed_by"] == "Ayush"
    with pytest.raises(ValueError, match="already APPROVED"):
        review(folder, False, "Sam", "changed my mind")


def test_reject_needs_a_reason(folder):
    with pytest.raises(ValueError, match="reason"):
        review(folder, False, "Ayush", "")
    assert review(folder, False, "Ayush", "wrong commit") == "REJECTED"


def test_cli_review_commands(folder, capsys):
    assert main(["reject", str(folder), "--by", "Ayush", "--reason", "wrong commit"]) == 0
    assert "REJECTED" in capsys.readouterr().out
    assert main(["approve", str(folder), "--by", "Ayush"]) == 1  # already decided
