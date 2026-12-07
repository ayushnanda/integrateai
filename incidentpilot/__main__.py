"""Command line:

    python -m incidentpilot demo                                   # build the demo repo, log and data
    python -m incidentpilot analyze --log LOG --repo REPO [--from T] [--to T] [--title ...] [--no-db]
    python -m incidentpilot approve rca/<id> --by NAME [--notes ...]
    python -m incidentpilot reject  rca/<id> --by NAME --reason ...
"""
import argparse
import sys
from pathlib import Path

from .config import load_config
from .log_analyzer import analyze_file, parse_timestamp


def _time(value: str):
    ts = parse_timestamp(value)
    if ts is None:
        raise argparse.ArgumentTypeError(f"not an ISO-8601 timestamp: {value}")
    return ts


def cmd_analyze(args, config) -> int:
    import anthropic  # credentials: ANTHROPIC_API_KEY, or an `ant auth login` profile
    from pymongo import MongoClient

    from .agent import Incident, IncidentAgent, InvestigationFailed
    from .db_query import DbQuery
    from .git_tools import GitTools
    from .report import save

    git = GitTools(config)
    git.open(args.repo).close()  # fail fast on a bad repo path
    incident = Incident(args.title or f"{args.service} incident", args.service, Path(args.log), args.repo,
                        args.start, args.end)
    groups = analyze_file(incident.log_path, incident.start, incident.end)
    print(f"Log analyzer: {len(groups)} error group(s)" + (f", top: {groups[0].exception_type} x{groups[0].count}"
                                                           if groups else ""))
    db = None
    if not args.no_db:
        client = MongoClient(config.mongo_uri, serverSelectionTimeoutMS=3000, tz_aware=True)
        db = DbQuery(client[config.database], config)

    agent = IncidentAgent(anthropic.Anthropic(), config, db, git)
    print(f"Agent investigating with {config.model} (max {config.max_tool_calls} tool calls)...")
    try:
        investigation = agent.investigate(incident)
    except InvestigationFailed as e:
        print(f"Investigation failed: {e}", file=sys.stderr)
        for a in e.audit:
            print(f"  {a['tool']} {a['input'][:80]} -> {a['output'][:80]}", file=sys.stderr)
        return 1
    folder = save(incident, investigation, groups, config.reports_dir, config.model)
    rca = investigation.rca
    print(f"\nRoot cause ({rca.confidence:.0%} confidence): {rca.root_cause}")
    if investigation.suspects:
        top = investigation.suspects[0]
        print(f"Most likely commit: {top.id[:10]} {top.message.splitlines()[0]!r} by {top.author}")
    print(f"\nDraft report: {folder / 'report.md'}")
    print(f"Review it, then: python -m incidentpilot approve {folder.as_posix()} --by <name>   (or reject)")
    return 0


def cmd_review(args, config) -> int:
    from .report import review
    try:
        notes = getattr(args, "notes", "") or getattr(args, "reason", "")
        status = review(Path(args.folder), args.command == "approve", args.by, notes)
    except (ValueError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"Report {status}.")
    return 0


def cmd_demo(args, config) -> int:
    import shutil

    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    from demo.scenarios import DEMO_SCENARIO, REPO_NAME, build
    from demo.seed import seed

    repo_dir = config.repos_dir / REPO_NAME
    shutil.rmtree(repo_dir, ignore_errors=True)
    demo = next(b for b in build(repo_dir) if b.scenario is DEMO_SCENARIO)
    log_path = Path("logs") / f"{REPO_NAME}.log"
    log_path.parent.mkdir(exist_ok=True)
    log_path.write_text(demo.log_text, encoding="utf-8")
    print(f"Built {repo_dir} and {log_path} (culprit commit: {demo.bug_commit[:10]})")
    try:
        with MongoClient(config.mongo_uri, serverSelectionTimeoutMS=3000) as client:
            print(f"Seeded {config.database}: {seed(client[config.database])}")
    except PyMongoError as e:
        print(f"MongoDB not reachable ({type(e).__name__}); skipping seed data. Use --no-db when analyzing.")
    print(f"\nNext: python -m incidentpilot analyze --log {log_path.as_posix()} --repo {REPO_NAME} "
          f"--service {REPO_NAME} --title \"Checkout failing\" --from {demo.window_from.isoformat()} "
          f"--to {demo.window_to.isoformat()}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="incidentpilot", description="AI on-call agent that drafts an RCA.")
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)

    a = sub.add_parser("analyze", help="investigate an incident and draft an RCA")
    a.add_argument("--log", required=True, help="application log file (Spring Boot/Logback text or JSON lines)")
    a.add_argument("--repo", required=True, help="repository folder name under repos_dir")
    a.add_argument("--service", default="service")
    a.add_argument("--title")
    a.add_argument("--from", dest="start", type=_time, help="ISO-8601 start of the error window")
    a.add_argument("--to", dest="end", type=_time, help="ISO-8601 end of the error window")
    a.add_argument("--no-db", action="store_true", help="skip the database skill")

    for name in ("approve", "reject"):
        r = sub.add_parser(name, help=f"{name} a DRAFT report")
        r.add_argument("folder", help="report folder, e.g. rca/20261208-101500-checkout-failing")
        r.add_argument("--by", required=True, help="reviewer name")
        if name == "approve":
            r.add_argument("--notes", default="")
        else:
            r.add_argument("--reason", required=True)

    sub.add_parser("demo", help="build the demo repo, log and seed data")

    args = parser.parse_args(argv)
    config = load_config(args.config)
    handler = {"analyze": cmd_analyze, "approve": cmd_review, "reject": cmd_review, "demo": cmd_demo}[args.command]
    try:
        return handler(args, config)
    except (ValueError, FileNotFoundError) as e:  # bad repo, missing log file, ...
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
