"""Skill 1 - Log Analyzer.

Parses Spring Boot / Logback text logs and JSON logs, then groups errors by root signature:
exception type + top 3 application stack frames (framework frames ignored, numbers and ids normalized)."""
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

FRAMEWORK_PREFIXES = (
    "java.", "javax.", "jakarta.", "jdk.", "sun.", "com.sun.", "org.springframework.", "org.apache.",
    "org.hibernate.", "com.fasterxml.", "io.netty.", "reactor.", "org.mongodb.", "com.mongodb.", "kotlin.",
    "scala.", "io.micrometer.", "org.slf4j.", "ch.qos.logback.",
)

_TS = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"
# Spring Boot: "2026-11-20T10:15:30.123Z ERROR 1 --- [app] [exec-1] c.d.o.OrderService : message"
_SPRING = re.compile(rf"^(?P<ts>{_TS})\s+(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s+(?P<rest>.*)$")
# Logback: "2026-11-20 10:15:30,123 [main] ERROR c.d.o.OrderService - message"
_LOGBACK = re.compile(rf"^(?P<ts>{_TS})\s+\[[^\]]*\]\s+(?P<level>[A-Z]+)\s+(?P<logger>\S+)\s+-\s?(?P<msg>.*)$")
_BRACKETED = re.compile(r"\[[^\]]*\]\s*")
_EXCEPTION = re.compile(r"^(?:Caused by:\s+)?(?P<type>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)(?::\s?(?P<msg>.*))?$")
_FRAME = re.compile(r"^\s+at\s+(?:[\w.$@-]+/)?(?P<method>[\w$.<>]+)\((?P<loc>[^)]*)\)")
_NORMALIZE = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b[0-9a-f]{24}\b", re.I), "<id>"),
    (re.compile(r"\d+"), "<n>"),
]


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
        d = asdict(self)
        d["first_seen"] = self.first_seen.isoformat() if self.first_seen else None
        d["last_seen"] = self.last_seen.isoformat() if self.last_seen else None
        return d


def normalize(text: str) -> str:
    for pattern, replacement in _NORMALIZE:
        text = pattern.sub(replacement, text)
    return text


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw.replace(",", ".").replace(" ", "T", 1))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _attach_trace(entry: LogEntry, lines: list[str]) -> None:
    for line in lines:
        if _FRAME.match(line) or line.strip().startswith("..."):
            entry.stack_trace.append(line.rstrip())
        elif (m := _EXCEPTION.match(line.strip())) and (line.startswith("Caused by:") or not entry.exception_type):
            # The last "Caused by" is the root cause, so it wins.
            entry.exception_type, entry.exception_message = m["type"], (m["msg"] or "").strip()
            entry.stack_trace.append(line.rstrip())


def _parse_json(line: str) -> LogEntry | None:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None

    def pick(*keys):
        return next((obj[k] for k in keys if obj.get(k) not in (None, "")), None)

    entry = LogEntry(parse_timestamp(str(pick("@timestamp", "timestamp", "time") or "")),
                     str(pick("level", "severity") or "INFO").upper(),
                     str(pick("logger_name", "logger") or ""), str(pick("message", "msg") or ""))
    trace = pick("stack_trace", "stackTrace", "exception")
    if isinstance(trace, str):
        _attach_trace(entry, trace.splitlines())
    return entry


def parse_lines(lines) -> list[LogEntry]:
    entries: list[LogEntry] = []
    pending: list[str] = []  # continuation lines (exception + stack frames) of the current entry

    def start(entry: LogEntry) -> None:
        if entries and pending:
            _attach_trace(entries[-1], pending)
        pending.clear()
        entries.append(entry)

    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.lstrip().startswith("{") and (entry := _parse_json(line.strip())):
            start(entry)
        elif m := _SPRING.match(line):
            head, _, msg = m["rest"].partition(" : ")
            head = head.split("---", 1)[-1].strip()
            while b := _BRACKETED.match(head):  # drop "[app] [thread]", keep brackets inside the logger name
                head = head[b.end():]
            start(LogEntry(parse_timestamp(m["ts"]), m["level"], head.strip(), msg))
        elif m := _LOGBACK.match(line):
            start(LogEntry(parse_timestamp(m["ts"]), m["level"], m["logger"], m["msg"]))
        elif entries:
            pending.append(line)
    if entries and pending:
        _attach_trace(entries[-1], pending)
    return entries


def app_frames(entry: LogEntry) -> list[tuple[str, str]]:
    """(Class.method, File.java) of the root cause's application frames, top of stack first."""
    headers = [i for i, ln in enumerate(entry.stack_trace) if not _FRAME.match(ln) and not ln.strip().startswith("...")]
    frames = entry.stack_trace[(headers[-1] + 1 if headers else 0):]
    return [(m["method"], m["loc"].split(":")[0]) for ln in frames
            if (m := _FRAME.match(ln)) and not m["method"].startswith(FRAMEWORK_PREFIXES)]


def group_errors(entries: list[LogEntry], start: datetime | None = None, end: datetime | None = None) -> list[ErrorGroup]:
    groups: dict[str, ErrorGroup] = {}
    for e in entries:
        if e.level not in ("ERROR", "FATAL") and not e.exception_type:
            continue
        if e.timestamp and ((start and e.timestamp < start) or (end and e.timestamp > end)):
            continue
        frames = app_frames(e)
        sig = " | ".join([e.exception_type or f"{e.level}:{e.logger}",
                          *([normalize(f) for f, _ in frames[:3]] or [normalize(e.message)[:120]])])
        if sig not in groups:
            files = list(dict.fromkeys(file for _, file in frames if file.endswith((".java", ".kt", ".py"))))
            groups[sig] = ErrorGroup(sig, e.exception_type or "(none)", (e.exception_message or e.message)[:500], 0,
                                     e.timestamp, e.timestamp, files, "\n".join(e.stack_trace[:30]))
        g = groups[sig]
        g.count += 1
        if e.timestamp:
            g.first_seen = min(g.first_seen or e.timestamp, e.timestamp)
            g.last_seen = max(g.last_seen or e.timestamp, e.timestamp)
    return sorted(groups.values(), key=lambda g: g.count, reverse=True)


def analyze_file(path: Path, start: datetime | None = None, end: datetime | None = None) -> list[ErrorGroup]:
    with open(path, encoding="utf-8", errors="replace") as f:
        return group_errors(parse_lines(f), start, end)


def search_file(path: Path, query: str, limit: int = 50) -> list[str]:
    """Case-insensitive substring search (no regex, so no ReDoS). Returns 'lineNo: text'."""
    needle, hits = query.lower(), []
    with open(path, encoding="utf-8", errors="replace") as f:
        for number, line in enumerate(f, 1):
            if needle in line.lower():
                hits.append(f"{number}: {line.rstrip()[:300]}")
                if len(hits) >= limit:
                    break
    return hits
