#!/usr/bin/env python3
"""Log Analyzer skill script. Standard library only.

The log file and the default time window come from the environment (set by IncidentPilot), so the caller can
only analyze the incident's own log:
    INCIDENTPILOT_LOG_FILE        path of the log file (required)
    INCIDENTPILOT_WINDOW_START    optional ISO-8601 default start
    INCIDENTPILOT_WINDOW_END      optional ISO-8601 default end

Usage:
    analyze_logs.py analyze [--start ISO] [--end ISO] [--top N]
    analyze_logs.py search TEXT [--limit N]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

FRAMEWORK_PREFIXES = (
    "java.", "javax.", "jakarta.", "jdk.", "sun.", "com.sun.", "org.springframework.", "org.apache.",
    "org.hibernate.", "com.fasterxml.", "io.netty.", "reactor.", "org.mongodb.", "com.mongodb.", "kotlin.",
    "kotlinx.", "scala.", "io.micrometer.", "org.slf4j.", "ch.qos.logback.",
)
SOURCE_SUFFIXES = (".java", ".kt", ".scala", ".groovy")
MAX_TRACE_LINES = 30

_TS = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"
# Spring Boot: "2026-11-20T10:15:30.123Z ERROR 1 --- [app] [exec-1] c.d.o.OrderService : message"
_SPRING = re.compile(rf"^(?P<ts>{_TS})\s+(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s+(?P<rest>.*)$")
# Logback: "2026-11-20 10:15:30,123 [main] ERROR c.d.o.OrderService - message"
_LOGBACK = re.compile(rf"^(?P<ts>{_TS})\s+\[[^\]]*\]\s+(?P<level>[A-Z]+)\s+(?P<logger>\S+)\s+-\s?(?P<msg>.*)$")
_BRACKETED = re.compile(r"\[[^\]]*\]\s*")
_EXCEPTION = re.compile(r"^(?:Caused by:\s+)?(?P<type>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)(?::\s?(?P<msg>.*))?$")
_FRAME = re.compile(r"^\s+at\s+(?:[\w.$@-]+/)?(?P<method>[\w$.<>]+)\((?P<loc>[^)]*)\)")
_NORMALIZE = (
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE), "<uuid>"),
    (re.compile(r"\b[0-9a-f]{24}\b", re.IGNORECASE), "<id>"),
    (re.compile(r"\d+"), "<n>"),
)


@dataclass
class LogEntry:
    timestamp: datetime | None
    level: str
    logger: str
    message: str
    exception_type: str | None = None
    exception_message: str | None = None
    stack_trace: list[str] = field(default_factory=list)


@dataclass
class ErrorGroup:
    signature: str
    exception_type: str
    message: str
    count: int
    first_seen: datetime | None
    last_seen: datetime | None
    files_in_trace: list[str]
    sample_stack_trace: str

    def to_dict(self) -> dict:
        data = asdict(self)
        data["first_seen"] = self.first_seen.isoformat() if self.first_seen else None
        data["last_seen"] = self.last_seen.isoformat() if self.last_seen else None
        return data


def normalize(text: str) -> str:
    """Replace ids and numbers so that the same error from different requests compares equal."""
    for pattern, replacement in _NORMALIZE:
        text = pattern.sub(replacement, text)
    return text


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw.strip().replace(",", ".").replace(" ", "T", 1))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _attach_trace(entry: LogEntry, lines: Iterable[str]) -> None:
    for line in lines:
        if _FRAME.match(line) or line.strip().startswith("..."):
            entry.stack_trace.append(line.rstrip())
        elif (match := _EXCEPTION.match(line.strip())) and (line.startswith("Caused by:") or not entry.exception_type):
            # The innermost "Caused by" is the root cause, so the last one wins.
            entry.exception_type = match["type"]
            entry.exception_message = (match["msg"] or "").strip()
            entry.stack_trace.append(line.rstrip())


def _parse_json_line(line: str) -> LogEntry | None:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None

    def pick(*keys: str):
        return next((obj[k] for k in keys if obj.get(k) not in (None, "")), None)

    entry = LogEntry(
        timestamp=parse_timestamp(str(pick("@timestamp", "timestamp", "time") or "")),
        level=str(pick("level", "severity") or "INFO").upper(),
        logger=str(pick("logger_name", "logger") or ""),
        message=str(pick("message", "msg") or ""),
    )
    trace = pick("stack_trace", "stackTrace", "exception")
    if isinstance(trace, str):
        _attach_trace(entry, trace.splitlines())
    return entry


def parse_lines(lines: Iterable[str]) -> list[LogEntry]:
    """Parse log lines; lines that do not start an entry (exceptions, frames) belong to the previous entry."""
    entries: list[LogEntry] = []
    continuation: list[str] = []

    def begin(entry: LogEntry) -> None:
        if entries and continuation:
            _attach_trace(entries[-1], continuation)
        continuation.clear()
        entries.append(entry)

    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.lstrip().startswith("{") and (json_entry := _parse_json_line(line.strip())):
            begin(json_entry)
        elif match := _SPRING.match(line):
            head, _, message = match["rest"].partition(" : ")
            head = head.split("---", 1)[-1].strip()
            while bracket := _BRACKETED.match(head):  # drop "[app] [thread]", keep brackets inside the logger
                head = head[bracket.end():]
            begin(LogEntry(parse_timestamp(match["ts"]), match["level"], head.strip(), message))
        elif match := _LOGBACK.match(line):
            begin(LogEntry(parse_timestamp(match["ts"]), match["level"], match["logger"], match["msg"]))
        elif entries:
            continuation.append(line)
    if entries and continuation:
        _attach_trace(entries[-1], continuation)
    return entries


def app_frames(entry: LogEntry) -> list[tuple[str, str]]:
    """(Class.method, File.java) for the root cause's application frames, top of the stack first."""
    headers = [i for i, line in enumerate(entry.stack_trace)
               if not _FRAME.match(line) and not line.strip().startswith("...")]
    frames = entry.stack_trace[headers[-1] + 1:] if headers else entry.stack_trace
    return [(m["method"], m["loc"].split(":")[0]) for line in frames
            if (m := _FRAME.match(line)) and not m["method"].startswith(FRAMEWORK_PREFIXES)]


def group_errors(entries: Iterable[LogEntry], start: datetime | None = None,
                 end: datetime | None = None) -> list[ErrorGroup]:
    groups: dict[str, ErrorGroup] = {}
    for entry in entries:
        if entry.level not in ("ERROR", "FATAL") and not entry.exception_type:
            continue
        if entry.timestamp and ((start and entry.timestamp < start) or (end and entry.timestamp > end)):
            continue
        frames = app_frames(entry)
        parts = [normalize(method) for method, _ in frames[:3]] or [normalize(entry.message)[:120]]
        signature = " | ".join([entry.exception_type or f"{entry.level}:{entry.logger}", *parts])
        group = groups.get(signature)
        if group is None:
            files = list(dict.fromkeys(f for _, f in frames if f.endswith(SOURCE_SUFFIXES)))
            group = groups[signature] = ErrorGroup(
                signature=signature, exception_type=entry.exception_type or "(none)",
                message=(entry.exception_message or entry.message)[:500], count=0,
                first_seen=entry.timestamp, last_seen=entry.timestamp, files_in_trace=files,
                sample_stack_trace="\n".join(entry.stack_trace[:MAX_TRACE_LINES]))
        group.count += 1
        if entry.timestamp:
            group.first_seen = min(group.first_seen or entry.timestamp, entry.timestamp)
            group.last_seen = max(group.last_seen or entry.timestamp, entry.timestamp)
    return sorted(groups.values(), key=lambda g: g.count, reverse=True)


def analyze(path: Path, start: datetime | None = None, end: datetime | None = None) -> tuple[int, list[ErrorGroup]]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        entries = parse_lines(handle)
    return len(entries), group_errors(entries, start, end)


def search(path: Path, text: str, limit: int = 50) -> list[str]:
    """Case-insensitive substring search (deliberately not regex: no ReDoS)."""
    needle, matches = text.lower(), []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            if needle in line.lower():
                matches.append(f"{number}: {line.rstrip()[:300]}")
                if len(matches) >= limit:
                    break
    return matches


def _timestamp_arg(value: str) -> datetime:
    parsed = parse_timestamp(value)
    if parsed is None:
        raise argparse.ArgumentTypeError(f"not an ISO-8601 timestamp: {value}")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Group and search errors in the incident log.")
    commands = parser.add_subparsers(dest="command", required=True)
    analyze_cmd = commands.add_parser("analyze")
    analyze_cmd.add_argument("--start", type=_timestamp_arg)
    analyze_cmd.add_argument("--end", type=_timestamp_arg)
    analyze_cmd.add_argument("--top", type=int, default=10)
    search_cmd = commands.add_parser("search")
    search_cmd.add_argument("text")
    search_cmd.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)

    log_file = os.environ.get("INCIDENTPILOT_LOG_FILE")
    if not log_file or not Path(log_file).is_file():
        print(json.dumps({"error": "INCIDENTPILOT_LOG_FILE is not set or is not a file"}), file=sys.stderr)
        return 2
    path = Path(log_file)

    if args.command == "analyze":
        start = args.start or parse_timestamp(os.environ.get("INCIDENTPILOT_WINDOW_START"))
        end = args.end or parse_timestamp(os.environ.get("INCIDENTPILOT_WINDOW_END"))
        total, groups = analyze(path, start, end)
        result = {"total_entries": total, "error_groups": [g.to_dict() for g in groups[:max(1, args.top)]]}
    else:
        result = {"matches": search(path, args.text, max(1, min(args.limit, 200)))}
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
