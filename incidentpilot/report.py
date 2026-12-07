"""The RCA report (rca/<id>/report.md + investigation.json) and the human review step.

The Markdown file is the review artifact: the reviewer may edit it freely. Approving or rejecting only
rewrites its status line, so edits are kept."""
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from .agent import Incident, Investigation
from .log_analyzer import ErrorGroup

STATUS_LINE = re.compile(r"^\*\*Status:\*\* (?P<status>[A-Z]+).*$", re.MULTILINE)


def save(incident: Incident, inv: Investigation, groups: list[ErrorGroup], reports_dir: Path, model: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", incident.title.lower()).strip("-")[:40] or "incident"
    folder = reports_dir / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{slug}"
    folder.mkdir(parents=True)
    (folder / "report.md").write_text(render(incident, inv, groups, folder, model), encoding="utf-8")
    record = {"status": "DRAFT", "incident": {"title": incident.title, "service": incident.service,
                                              "repo": incident.repo, "log": str(incident.log_path)},
              "rca": inv.rca.model_dump(), "suspect_commits": [c.to_dict() for c in inv.suspects],
              "error_groups": [g.to_dict() for g in groups], "db_findings": inv.db_findings,
              "audit_trail": inv.audit, "usage": inv.usage, "model": model}
    (folder / "investigation.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    return folder


def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render(incident: Incident, inv: Investigation, groups: list[ErrorGroup], folder: Path, model: str) -> str:
    r = inv.rca
    window = f"{incident.start or 'start of log'} → {incident.end or 'end of log'}"
    out = [f"# RCA: {incident.title}", "",
           f"**Status:** DRAFT (review and edit this file, then run "
           f"`python -m incidentpilot approve {folder.as_posix()} --by <name>` or `reject`)", "",
           "| | |", "|---|---|", f"| Service | {incident.service} |", f"| Repository | `{incident.repo}` |",
           f"| Window | {window} |", f"| Confidence | {r.confidence:.0%} |",
           f"| Generated | {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `{model}`: {len(inv.audit)} tool calls, "
           f"{inv.usage.get('input_tokens', 0):,} input / {inv.usage.get('output_tokens', 0):,} output tokens, "
           f"{inv.usage.get('seconds', 0)} s |", "",
           "## Summary", r.summary, "", "## Root cause", r.root_cause, "", f"**File:** `{r.root_cause_file}`", "",
           "## Evidence", *[f"- {e}" for e in r.evidence], "", "## Suggested fix", r.suggested_fix, ""]
    if r.suggested_patch.strip():
        out += ["Suggested patch (not applied):", "", "```diff", r.suggested_patch.rstrip(), "```", ""]
    if r.tests_to_add:
        out += ["## Tests to add", *[f"- {t}" for t in r.tests_to_add], ""]
    if inv.suspects:
        out += ["## Suspect commits", "", "| Commit | Author | Date | Message | Score | Why |", "|---|---|---|---|---|---|"]
        out += [f"| `{c.id[:10]}` | {_cell(c.author)} | {c.date:%Y-%m-%d %H:%M} | {_cell(c.message.splitlines()[0])} | "
                f"{c.score:.2f} | {_cell(c.reason)} |" for c in inv.suspects]
        out.append("")
    if groups:
        out += ["## Error groups", "", "| Exception | Message | Count | First seen | Last seen |", "|---|---|---|---|---|"]
        out += [f"| `{g.exception_type}` | {_cell(g.message[:150])} | {g.count} | {g.first_seen or ''} | "
                f"{g.last_seen or ''} |" for g in groups[:10]]
        out += ["", "Sample stack trace of the top group:", "", "```", groups[0].sample_stack_trace, "```", ""]
    if inv.db_findings:
        out += ["## Database findings", "", "| Collection | Filter | Matches |", "|---|---|---|"]
        out += [f"| {f['collection']} | `{_cell(f['filter'])}` | {f['total_matches']} |" for f in inv.db_findings]
        out.append("")
    if inv.audit:
        out += ["## Agent audit trail", "", "| Time | Tool | Input | Result | ms |", "|---|---|---|---|---|"]
        out += [f"| {a['time'][11:19]} | `{a['tool']}` | `{_cell(a['input'][:120])}` | "
                f"{'ERROR ' if a['error'] else ''}{_cell(a['output'][:120])} | {a['ms']} |" for a in inv.audit]
        out.append("")
    out += ["---", "_Drafted by IncidentPilot. These are suggestions: nothing is changed without human approval._"]
    return "\n".join(out) + "\n"


def review(folder: Path, approve: bool, reviewer: str, notes: str = "") -> str:
    """Record a human decision on a DRAFT report. Returns the new status."""
    report = folder / "report.md"
    text = report.read_text(encoding="utf-8")
    match = STATUS_LINE.search(text)
    if match is None:
        raise ValueError(f"{report} has no **Status:** line")
    if match["status"] != "DRAFT":
        raise ValueError(f"this report is already {match['status']}")
    if not reviewer.strip():
        raise ValueError("a reviewer name is required")
    if not approve and not notes.strip():
        raise ValueError("a reason is required to reject")
    status, now = ("APPROVED" if approve else "REJECTED"), datetime.now(UTC)
    line = f"**Status:** {status} by {reviewer} on {now:%Y-%m-%d %H:%M} UTC"
    line += f": {' '.join(notes.split())}" if notes.strip() else ""
    report.write_text(text[:match.start()] + line + text[match.end():], encoding="utf-8")

    record_path = folder / "investigation.json"
    if record_path.exists():
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record |= {"status": status, "reviewed_by": reviewer, "reviewed_at": now.isoformat(), "review_notes": notes}
        record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return status
