"""Command-line interface.

    incidentpilot analyze --service orders-service --log checkout.log [--from ISO] [--to ISO] [--title T]
    incidentpilot analyze --repo ../orders-service --log checkout.log          # ad hoc, no services.yaml entry
    incidentpilot approve rca/<report> --by NAME [--notes TEXT]
    incidentpilot reject  rca/<report> --by NAME --reason TEXT
    incidentpilot skills | services
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .errors import IncidentPilotError, InvestigationError
from .services import ServiceConfig, load_services
from .settings import Settings
from .workflow import IncidentPilot


def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO-8601 timestamp: {value}") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="incidentpilot",
                                     description="AI on-call agent: investigates a production error and drafts an RCA.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    commands = parser.add_subparsers(dest="command", required=True)

    analyze = commands.add_parser("analyze", help="investigate an incident and draft an RCA")
    target = analyze.add_mutually_exclusive_group(required=True)
    target.add_argument("--service", help="service name from services.yaml")
    target.add_argument("--repo", help="path or git URL of the service repository (ad hoc, no database)")
    analyze.add_argument("--log", required=True, type=Path, help="log file (Spring Boot/Logback text or JSON lines)")
    analyze.add_argument("--title", help="short incident title (default: '<service> incident')")
    analyze.add_argument("--from", dest="start", type=_timestamp, help="ISO-8601 start of the error window")
    analyze.add_argument("--to", dest="end", type=_timestamp, help="ISO-8601 end of the error window")
    analyze.add_argument("--no-db", action="store_true", help="do not query the database")
    analyze.add_argument("--no-email", action="store_true", help="do not email the draft to reviewers")

    for name in ("approve", "reject"):
        review = commands.add_parser(name, help=f"{name} a DRAFT report")
        review.add_argument("report", type=Path, help="report folder, e.g. rca/20261208-101500-checkout-failing")
        review.add_argument("--by", required=True, help="reviewer name")
        if name == "approve":
            review.add_argument("--notes", default="")
        else:
            review.add_argument("--reason", required=True)
        review.add_argument("--no-email", action="store_true")

    commands.add_parser("skills", help="list the agent's skills")
    commands.add_parser("services", help="list the services in services.yaml")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env()
        logging.basicConfig(level="DEBUG" if args.verbose else settings.log_level, stream=sys.stderr,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        return _COMMANDS[args.command](args, settings)
    except InvestigationError as exc:
        print(f"Investigation failed: {exc}", file=sys.stderr)
        for entry in exc.audit_trail:
            print(f"  {entry.tool} {entry.arguments[:80]} -> {entry.result[:100]}", file=sys.stderr)
        return 1
    except (IncidentPilotError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _analyze(args: argparse.Namespace, settings: Settings) -> int:
    if args.service:
        services = load_services(settings.services_file)
        if args.service not in services:
            raise IncidentPilotError(f"unknown service {args.service!r}; known: {', '.join(services)}")
        service = services[args.service]
    else:
        service = ServiceConfig(name=Path(args.repo.rstrip("/")).name.removesuffix(".git"), repo=args.repo)

    pilot = IncidentPilot(settings)
    print(f"Investigating with {settings.llm_provider} {settings.llm_model} "
          f"(up to {settings.max_tool_calls} tool calls)...")
    outcome = pilot.investigate(service, args.log, args.title or f"{service.name} incident", args.start, args.end,
                                use_database=not args.no_db, send_email=not args.no_email)
    inv = outcome.investigation
    print(f"\nRoot cause ({inv.rca.confidence:.0%} confidence): {inv.rca.root_cause}")
    if inv.suspects:
        top = inv.suspects[0]
        print(f"Most likely commit: {top.id[:10]} \"{top.title}\" by {top.author}")
    print(f"\nDraft report: {outcome.folder / 'report.md'}")
    if outcome.emailed:
        print(f"Emailed to reviewers: {', '.join(settings.smtp.reviewers)}")
    print(f"Review it, then: incidentpilot approve {outcome.folder.as_posix()} --by <name>   (or reject)")
    return 0


def _review(args: argparse.Namespace, settings: Settings) -> int:
    approved = args.command == "approve"
    status = IncidentPilot(settings).review(args.report, approved, args.by,
                                            args.notes if approved else args.reason, send_email=not args.no_email)
    print(f"Report {status}.")
    return 0


def _skills(_: argparse.Namespace, settings: Settings) -> int:
    for skill in IncidentPilot(settings).skills:
        print(f"{skill.name}  ({', '.join(skill.scripts) or 'no scripts'})\n  {skill.description}\n")
    return 0


def _services(_: argparse.Namespace, settings: Settings) -> int:
    for service in load_services(settings.services_file).values():
        db = service.database
        database = f"{db.name} via ${db.uri_env} ({', '.join(db.allowed_collections)})" if db else "none"
        print(f"{service.name}\n  repo: {service.repo}\n  database: {database}\n")
    return 0


_COMMANDS = {"analyze": _analyze, "approve": _review, "reject": _review, "skills": _skills, "services": _services}
