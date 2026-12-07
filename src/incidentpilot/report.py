"""RCA reports on disk and the human review step.

Each investigation writes a folder `<reports_dir>/<timestamp>-<slug>/` with:
  report.md            the review artifact; reviewers may edit it freely
  investigation.json   the full record (RCA, suspects, error groups, audit trail, usage, review decision)

Approving or rejecting rewrites only the report's status line, so reviewer edits are preserved.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agent import IncidentContext, Investigation
from .errors import ReviewError

STATUS_LINE = re.compile(r"^\*\*Status:\*\* (?P<status>[A-Z]+).*$", re.MULTILINE)
DRAFT, APPROVED, REJECTED = "DRAFT", "APPROVED", "REJECTED"


def write_report(ctx: IncidentContext, investigation: Investigation, error_groups: list[dict[str, Any]],
                 reports_dir: Path) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", ctx.title.lower()).strip("-")[:48] or "incident"
    folder = reports_dir / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{slug}"
    folder.mkdir(parents=True)
    (folder / "report.md").write_text(render_markdown(ctx, investigation, error_groups, folder), encoding="utf-8")
    record = {"status": DRAFT, "title": ctx.title, "service": ctx.service, "log_file": str(ctx.log_file),
              "repository": str(ctx.repo.path), "error_groups": error_groups, **investigation.to_dict()}
    _write_json(folder / "investigation.json", record)
    return folder


def render_markdown(ctx: IncidentContext, inv: Investigation, error_groups: list[dict[str, Any]], folder: Path) -> str:
    r, u = inv.rca, inv.usage
    window = f"{ctx.window_start or 'start of log'} to {ctx.window_end or 'end of log'}"
    lines = [
        f"# RCA: {ctx.title}", "",
        f"**Status:** {DRAFT}. Review and edit this file, then run "
        f"`incidentpilot approve {folder.as_posix()} --by <name>` or `incidentpilot reject ...`.", "",
        "| | |", "|---|---|",
        f"| Service | {_cell(ctx.service)} |", f"| Window | {window} |", f"| Confidence | {r.confidence:.0%} |",
        f"| Root-cause file | `{_cell(r.root_cause_file or 'unknown')}` |",
        f"| Generated | {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by {inv.provider} `{inv.model}`, {u.tool_calls} tool "
        f"calls, {u.input_tokens:,} input / {u.output_tokens:,} output tokens, {u.seconds} s |", "",
        "## Summary", r.summary, "", "## Root cause", r.root_cause, "",
        "## Evidence", *[f"- {e}" for e in r.evidence], "",
        "## Suggested fix", r.suggested_fix, "",
    ]
    if r.suggested_patch.strip():
        lines += ["Suggested patch (not applied):", "", "```diff", r.suggested_patch.rstrip(), "```", ""]
    if r.tests_to_add:
        lines += ["## Tests to add", *[f"- {t}" for t in r.tests_to_add], ""]
    if inv.suspects:
        lines += ["## Suspect commits", "", "| Commit | Author | Date | Message | Likelihood | Why |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| `{c.id[:10]}` | {_cell(c.author)} | {c.date:%Y-%m-%d %H:%M} | {_cell(c.title)} | {c.score:.0%} | "
                  f"{_cell(c.reason)} |" for c in inv.suspects]
        lines.append("")
    if error_groups:
        lines += ["## Error groups", "", "| Exception | Message | Count | First seen | Last seen |", "|---|---|---|---|---|"]
        lines += [f"| `{_cell(g['exception_type'])}` | {_cell(g['message'][:150])} | {g['count']} | {g['first_seen']} | "
                  f"{g['last_seen']} |" for g in error_groups]
        lines += ["", "Stack trace of the most frequent group:", "", "```", error_groups[0]["sample_stack_trace"], "```", ""]
    if inv.audit_trail:
        lines += ["## Agent audit trail", "", "| Time | Tool | Arguments | Result | ms |", "|---|---|---|---|---|"]
        lines += [f"| {a.timestamp[11:19]} | `{a.tool}` | `{_cell(a.arguments[:150])}` | "
                  f"{'**error** ' if a.is_error else ''}{_cell(a.result[:150])} | {a.duration_ms} |"
                  for a in inv.audit_trail]
        lines.append("")
    lines += ["---", "_Drafted by IncidentPilot. These are suggestions: nothing is changed without human approval._"]
    return "\n".join(lines) + "\n"


def record_review(folder: Path, approved: bool, reviewer: str, notes: str = "") -> str:
    """Record a human decision on a DRAFT report and return the new status."""
    report = folder / "report.md"
    if not report.is_file():
        raise ReviewError(f"no report at {report}")
    if not reviewer.strip():
        raise ReviewError("a reviewer name is required")
    if not approved and not notes.strip():
        raise ReviewError("a reason is required to reject a report")
    text = report.read_text(encoding="utf-8")
    match = STATUS_LINE.search(text)
    if match is None:
        raise ReviewError(f"{report} has no '**Status:**' line")
    if match["status"] != DRAFT:
        raise ReviewError(f"this report is already {match['status']}")

    status, now = (APPROVED if approved else REJECTED), datetime.now(UTC)
    line = f"**Status:** {status} by {reviewer.strip()} on {now:%Y-%m-%d %H:%M} UTC"
    if notes.strip():
        line += f". {' '.join(notes.split())}"
    report.write_text(text[:match.start()] + line + text[match.end():], encoding="utf-8")

    record_path = folder / "investigation.json"
    if record_path.is_file():
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record |= {"status": status, "reviewed_by": reviewer.strip(), "reviewed_at": now.isoformat(), "review_notes": notes}
        _write_json(record_path, record)
    return status


def report_title(folder: Path) -> str:
    first = (folder / "report.md").read_text(encoding="utf-8").splitlines()[0]
    return first.removeprefix("# RCA: ").strip()


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)  # atomic on the same filesystem
