---
name: log-analyzer
description: Groups the errors in the incident's application log by root cause (exception type + top application stack frames) and searches the log for specific text. Use it first in every investigation, to learn what failed, how often, since when, and which source files are in the stack trace.
---

# Log Analyzer

Parses Spring Boot / Logback text logs and JSON-lines logs (Logstash encoder style). ERROR entries are grouped by a
**signature**: the root-cause exception type plus the top 3 application stack frames. Framework frames (`java.`,
`org.springframework.`, `jakarta.` ...) are ignored and numbers / ids are normalized, so the same bug hit by many
requests forms one group.

The incident's log file is provided automatically. You never pass a file path.

## Commands

Run with `run_skill_script` (skill `log-analyzer`, script `analyze_logs.py`):

| Goal | args |
|---|---|
| Error groups in the incident window | `["analyze"]` |
| Error groups in a narrower window | `["analyze", "--start", "2026-11-03T16:00:00Z", "--end", "2026-11-03T17:00:00Z"]` |
| Only the 3 most frequent groups | `["analyze", "--top", "3"]` |
| Lines containing some text (case-insensitive) | `["search", "discountCode"]` |
| ... at most 20 lines | `["search", "ord_12345", "--limit", "20"]` |

## Output

`analyze` prints JSON:

```json
{"total_entries": 412, "error_groups": [{
  "signature": "java.lang.NullPointerException | com.demo.orders.DiscountService.applyDiscount | ...",
  "exception_type": "java.lang.NullPointerException",
  "message": "Cannot invoke \"String.trim()\" because \"discountCode\" is null",
  "count": 38, "first_seen": "2026-11-03T16:02:11+00:00", "last_seen": "2026-11-03T17:58:40+00:00",
  "files_in_trace": ["DiscountService.java", "OrderService.java", "OrderController.java"],
  "sample_stack_trace": "java.lang.NullPointerException: ...\n\tat com.demo.orders.DiscountService..."}]}
```

`search` prints `{"matches": ["<line number>: <line>", ...]}`.

## How to use the result

- `files_in_trace` is ordered from the top of the stack: the first file is usually where the exception was thrown.
  Pass these names to `find_commits`.
- `first_seen` is when the problem started. Commits made after it cannot be the cause.
- Several groups with different signatures usually mean several problems. Investigate the most frequent first.

## Running it yourself

```bash
INCIDENTPILOT_LOG_FILE=app.log INCIDENTPILOT_WINDOW_START=2026-11-03T15:00:00Z \
  python skills/log-analyzer/scripts/analyze_logs.py analyze
```
 