# IncidentPilot

**An AI on-call agent for backend incidents.** You give it the error log of a failing service. The agent:

1. analyzes the logs (Log Analyzer skill),
2. checks the database for affected records (DB Query skill, read-only),
3. finds the recent git commit that most likely caused the error,
4. drafts a root cause analysis (RCA) with a suggested fix.

A human then reviews it and approves or rejects it. Reports go out by email: drafts to the reviewers, approved reports to the team.

It works with **Claude or OpenAI** (or any OpenAI-compatible model server), selected by one environment variable.

```text
$ incidentpilot analyze --service demo-orders-service --log logs/demo-orders-service.log --title "Checkout failing"
Investigating with anthropic claude-opus-5-5 (up to 10 tool calls)...

Root cause (90% confidence): applyDiscount now dereferences the discount code without a null check ...
Most likely commit: 266aa1d316 "Normalize discount codes and round discounted totals" by Priya Sharma

Draft report: rca/20261208-101500-checkout-failing/report.md
Emailed to reviewers: oncall@example.com
Review it, then: incidentpilot approve rca/20261208-101500-checkout-failing --by <name>   (or reject)
```

## How it works

```mermaid
flowchart LR
    U[Engineer] -- "analyze --service X --log file" --> W[Workflow]
    W --> A{{Agent loop<br/>Claude or OpenAI}}
    A -- load_skill / run_skill_script --> S1[log-analyzer skill]
    A -- load_skill / run_skill_script --> S2[db-query skill<br/>read-only MongoDB]
    A -- find_commits / get_commit_diff --> G[(Git history)]
    A -- submit_rca --> V[Validate RCA<br/>commits must exist]
    V --> R[report.md + investigation.json<br/>status DRAFT]
    R -- email --> RV[Reviewers]
    RV -- "approve / reject" --> R
    R -- approved: email --> T[Team]
```

- **The model drives the investigation.** It decides which skill to use, which queries to run and which diffs to read, and when it has enough evidence.
- **The code enforces the rules.** The model is not trusted with these:
  - a hard tool-call budget;
  - read-only tools only;
  - schema validation of the RCA;
  - every blamed commit must exist in git (one corrective retry);
  - a full audit trail of every tool call.
- **Nothing is applied automatically.** The fix is a suggestion in the report. A person edits the report, then approves or rejects it.

### Skills

The two capabilities are [agent skills](skills/): folders holding a `SKILL.md` (front matter plus instructions) and scripts, the same format Claude Code uses.

The agent works in three steps:

1. It first sees only each skill's name and description.
2. It loads the full instructions with `load_skill` when it decides a skill is relevant.
3. It runs the skill's scripts with `run_skill_script`.

| Skill | What it does |
|---|---|
| [log-analyzer](skills/log-analyzer/SKILL.md) | Groups errors by root cause (exception type + top application frames) for Spring Boot/Logback text logs and JSON logs. Reports count, first/last seen and the source files in the stack trace. Can also search the log. |
| [db-query](skills/db-query/SKILL.md) | Read-only MongoDB `describe` / `count` / `find` / `aggregate` against an allowlist of collections. Write and cross-collection operators are rejected, and results are size- and time-bounded with sensitive fields masked. |

Skill scripts run as separate processes:

- with no shell and a fixed interpreter;
- only scripts inside the skill's own `scripts/` folder can run;
- a minimal environment: API keys and SMTP passwords are not passed through, and the incident context comes in as `INCIDENTPILOT_*` variables;
- a timeout and bounded output.

To add a capability, add a folder: the agent discovers it on the next run.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

ant auth login            # or: export ANTHROPIC_API_KEY=...   (or set LLM_PROVIDER=openai, see below)

python -m demo            # builds repos/demo-orders-service (a service with 10 seeded bugs) and a log file
incidentpilot analyze --service demo-orders-service --log logs/demo-orders-service.log \
    --title "Checkout failing" --from 2026-11-03T15:00:00Z --to 2026-11-04T00:00:00Z --no-db --no-email
```

Open the printed `report.md`, edit it if needed, then:

```bash
incidentpilot approve rca/<report-folder> --by "Your Name" --notes "Fix in PR #123"
incidentpilot reject  rca/<report-folder> --by "Your Name" --reason "Wrong commit, see ..."
```

To let the agent query the database, run MongoDB, set `DEMO_MONGO_URI=mongodb://localhost:27017` and rerun `python -m demo` to seed it. Then drop `--no-db`.

## Configuration

### Which repository and database? `services.yaml`

Each service maps to its git repository (a local clone, or a git URL that is mirrored read-only into `.cache/repos`). Optionally it also maps to its MongoDB database:

```yaml
services:
  orders-service:
    repo: https://github.com/your-org/orders-service.git
    database:
      uri_env: ORDERS_MONGO_URI          # the env variable holding the URI; secrets never go in this file
      name: orders
      allowed_collections: [orders, customers, payments]
      masked_fields: [email, phone, cardNumber]
```

For a one-off run without a registry entry, use `incidentpilot analyze --repo ../some-service --log app.log`. No database is used in that case.

### Environment variables

See [.env.example](.env.example). Secrets are read only from the environment.

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER` | `anthropic` (default) or `openai` |
| `LLM_MODEL` | Model id. Default `claude-opus-5-5` for Anthropic; required for OpenAI. |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | Provider credentials. Instead of an Anthropic key you can run `ant auth login`. |
| `OPENAI_BASE_URL` | Any OpenAI-compatible server: Azure OpenAI, Ollama, vLLM... |
| `LLM_EFFORT` | Anthropic effort level (default `high`) |
| `INCIDENTPILOT_MAX_TOOL_CALLS` | Tool budget per investigation (default 10) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` | Email delivery. Skipped if host or sender is empty. |
| `EMAIL_REVIEWERS`, `EMAIL_TEAM` | Comma-separated recipients of drafts and of approved reports |

The full list is in [settings.py](src/incidentpilot/settings.py). Invalid values fail at startup with a clear message.

## Evaluation

[eval/run.py](eval/run.py) replays 10 seeded incidents from the demo service, each with a known culprit commit. In six of them a harmless commit touches the same file *after* the bug. That makes "blame the newest commit on the stack trace" wrong, so the agent has to read the diffs.

```bash
python -m eval.run --mode baseline   # heuristic only, no LLM, free
python -m eval.run --mode agent      # the full agent with your configured LLM (costs tokens)
```

| | Culprit ranked #1 | Culprit in top 3 | Root-cause file |
|---|---|---|---|
| Baseline heuristic (no LLM) | 40% | 100% | 100% |
| Agent | run `--mode agent`; results are written to [eval/results.md](eval/results.md) | | |

## Project layout

```text
skills/                     the agent's skills (SKILL.md + scripts)
src/incidentpilot/
  agent.py                  the tool-calling loop, budget, RCA validation, audit trail
  llm/                      provider-neutral interface + Anthropic and OpenAI adapters
  skills.py                 skill discovery and sandboxed script execution
  git_tools.py              read-only git history, diffs and the suspect-commit heuristic
  report.py                 report.md / investigation.json, approve / reject
  notify.py                 SMTP email
  workflow.py, cli.py       the use cases and the command line
demo/                       the demo service with 10 seeded bugs, its logs and database seed
eval/                       the evaluation harness
tests/                      unit and end-to-end tests (no network: scripted LLM, mongomock, fake SMTP)
```

## Development

```bash
ruff check . && pytest --cov
```

CI runs lint, the tests (Linux and Windows, Python 3.11 to 3.13) and the baseline evaluation on every push.

## Security

- **Read-only by construction.** The agent has no write tools. The database skill rejects write and cross-collection operators, and you should still connect with a user that has only the `read` role.
- **Logs, diffs and database documents are treated as untrusted data.** The system prompt says so. The worst a prompt injection can do is skew a draft that a human must approve.
- **Data stays bounded.** Sensitive fields are masked before the model sees them. Results are size-limited. Skill processes do not inherit credentials.
