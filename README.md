# IncidentPilot

An AI on-call agent for backend services. Give it a production log and the service's git repository and it:

1. **Reads the logs** and groups the errors by root cause (Log Analyzer skill)
2. **Checks the database** read-only to see which data is affected (DB Query skill)
3. **Finds the commit** that most likely introduced the bug, by reading the git history and diffs
4. **Writes a root cause analysis** with evidence and a suggested fix, which a person reviews, edits and approves or rejects

The agent only reads. It never changes the database, the repository or the code; the suggested patch is applied by a human after approval, or not at all.

## How it works

```mermaid
flowchart LR
    U[Engineer] -->|log file + repo| CLI[incidentpilot analyze]
    CLI --> A{Claude agent<br/>tool loop}
    A -->|analyze_logs / search_logs| L[Log Analyzer skill]
    A -->|query_database| D[(MongoDB<br/>read-only)]
    A -->|find_commits / get_commit_diff| G[(Git repo<br/>read-only)]
    A -->|RCA JSON, validated| R[rca/&lt;id&gt;/report.md<br/>Status: DRAFT]
    R --> H[Engineer reviews and edits]
    H -->|approve / reject| R2[Status: APPROVED or REJECTED]
```

Claude decides which skill to call next, reads the results, and calls more until it has enough evidence. A typical investigation:
analyze the logs → find the commits that touched the stack-trace files before the errors started → read the
plausible diffs → query the database to confirm the trigger and size the impact → write the RCA.

| Part | File | What it does |
|---|---|---|
| Log Analyzer skill | [log_analyzer.py](incidentpilot/log_analyzer.py) | Parses Spring Boot / Logback text and JSON logs. Groups errors by *exception type + top 3 application stack frames*, ignoring framework frames and normalizing ids and line numbers, so the same bug from different requests forms one group. |
| DB Query skill | [db_query.py](incidentpilot/db_query.py) | Read-only MongoDB queries with an allowlist of collections, refusal of writes and `$where` / `$lookup`, max 50 documents, 5 s timeout, and masking of sensitive fields (email, phone, token...). |
| Git tools | [git_tools.py](incidentpilot/git_tools.py) | Commits in a time window that touched given files, and their diffs. Only repositories under `repos/`. |
| Agent | [agent.py](incidentpilot/agent.py) | The Claude tool loop, tool budget, audit trail and RCA validation. |
| Report + review | [report.py](incidentpilot/report.py) | Writes `report.md` + `investigation.json`; `approve` / `reject` record the human decision. |
| Evaluation | [eval/run.py](eval/run.py) | Accuracy on 10 incidents with known culprit commits. |

## Guardrails

| Risk | Guardrail |
|---|---|
| Agent changes data | DB skill only runs `find` and allowlisted aggregation stages; `$out`, `$merge`, `$where`, `$function`, `$lookup` are refused in code. Also connect with a Mongo user that has the `read` role only. |
| Sensitive data reaches the model | Fields like `email`, `phone`, `token`, `cardNumber` are masked at any depth before results are returned. |
| Runaway queries | At most 50 documents and a 5 s server-side timeout per query. |
| Agent reads arbitrary files | Git access is limited to repositories under `repos/`; commit ids and paths are validated. |
| Runaway agent / cost | At most 10 tool calls per investigation, **enforced in code**: after that the model can only write its answer. |
| Untraceable decisions | Every tool call (input, result, duration, errors) is in the report's audit trail. |
| Hallucinated output | The RCA must match a JSON schema (structured outputs), confidence must be 0-1, and every blamed commit must exist in the repo. One retry with the validation error, then the investigation fails loudly. |
| Prompt injection via logs or commits | The system prompt treats log lines, commit messages, diffs and documents as evidence, never instructions; and the agent has no write tools to misuse. |
| Fix applied blindly | Never: the patch is only a suggestion and every report starts as DRAFT until a human approves it. |

## Run it

Requires Python 3.11+ and git.

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
ant auth login     # or: export ANTHROPIC_API_KEY=...
```

Optional, for the DB Query skill: a local MongoDB (`docker run -d -p 27017:27017 mongo:7`), or set `MONGO_URI`.

```bash
# 1. Build the demo service repo + its production log (and seed MongoDB if it is running)
python -m incidentpilot demo

# 2. Investigate (the demo command prints this line with the right time window)
python -m incidentpilot analyze --log logs/demo-orders-service.log --repo demo-orders-service \
    --service demo-orders-service --title "Checkout failing" \
    --from 2026-11-03T15:00:00+00:00 --to 2026-11-04T00:00:00+00:00      # add --no-db without MongoDB

# 3. Review rca/<id>/report.md (edit it if you like), then decide
python -m incidentpilot approve rca/<id> --by "Your Name" --notes "Verified the diff"
python -m incidentpilot reject  rca/<id> --by "Your Name" --reason "Wrong commit"
```

Settings (model, effort, tool budget, allowlists, masked fields) are in [config.toml](config.toml). Secrets come only from environment variables.

## The demo service

`python -m incidentpilot demo` builds `repos/demo-orders-service`, a small Spring Boot + MongoDB order service with a real git history of dated commits by four developers. Ten commits each introduce a different bug (a missing null check, a non-terminating `BigDecimal` division, an empty-list `get(0)`, an inverted guard, a wrong date format, ...), and each bug has a production log in Spring Boot or JSON format.

To make it a real test, **six of the bugs are followed by a harmless commit to the same file** ("Add debug logging"). Picking "the newest commit that touched the file in the stack trace" then gets the wrong answer, so the agent has to read the diffs.

## Evaluation

`python -m eval.run --mode baseline` (free) and `python -m eval.run --mode agent` (calls Claude) write [eval/results.md](eval/results.md).

| | Culprit ranked #1 | Culprit in top 3 | Root-cause file |
|---|---|---|---|
| Baseline: file overlap + recency, no LLM | 40% | 100% | 100% |
| Agent (`claude-opus-5-5`) | _run `python -m eval.run --mode agent`_ | | |

The baseline is right only when no decoy commit follows the bug. The agent's job is the other six.

## Tests

```bash
pytest        # 42 tests, no API key or database needed
```

The agent tests replace Claude with a scripted fake client, so they check the loop itself: tools are called with the right inputs, parallel results come back in one message, the tool budget holds, tool errors are reported back to the model and audited, invalid RCAs are retried exactly once, and refusals fail cleanly. The DB tests try writes, JavaScript and cross-collection reads and check each one is refused.

## Design decisions

- **A manual tool loop instead of an SDK helper.** The code has to enforce the budget, audit every call and stop the agent from writing; a loop of about 30 lines makes those rules explicit and testable.
- **Structured output plus code validation.** The schema guarantees well-formed JSON; the code still checks what a schema cannot, such as whether the blamed commit actually exists.
- **The model chooses its tools.** A fixed pipeline would be cheaper but could not decide to read a second diff or check the database only when it matters. The baseline in the eval shows what the fixed approach gets.
- **Read-only by construction.** The safest agent is one with no write tools at all, plus database permissions that would refuse writes anyway.
- **Server-side fallback** (`fallbacks = true`): if the main model declines a request, the API retries on a fallback model in the same call.

## Limitations

- Stack-trace parsing targets JVM services (Java/Kotlin); other languages need another frame pattern.
- The commit search matches files by name, so two files with the same name in different folders can be confused.
- Analysis runs once per command; there is no server, queue or dashboard.
