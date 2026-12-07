# IntegrateAI

An AI agent that connects two systems from their API specs.

Give it two Swagger / OpenAPI URLs (a **source** and a **target**). It reads both APIs, lets
an AI propose a **field mapping** with a confidence score per line, and lets a human review
it (comments, edits, AI refine). Once the mapping is approved, it generates a Python
**connector + pytest tests** from templates.

```
source URL ─┐
            ├─► parse specs ─► AI proposes mapping ─► human review ─► approve ─► generate code
target URL ─┘                 (confidence per line)   (comment / edit /           (connector.py
                                                       AI refine / versions)        + tests)
```

## Quick start

Requires Python 3.11+.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt

set ANTHROPIC_API_KEY=sk-...      # Windows  (macOS/Linux: export ANTHROPIC_API_KEY=sk-...)
uvicorn integrateai.main:app --reload
```

Open http://127.0.0.1:8000/docs for the interactive API.

### Try it with the demo systems

Two small sample APIs live in `demo/`: MiniCRM (source) and MiniBilling (target).

```bash
uvicorn demo.minicrm:app --port 8001
uvicorn demo.minibilling:app --port 8002
```

Then create an integration:

```bash
curl -X POST http://127.0.0.1:8000/api/integrations \
  -H "Content-Type: application/json" \
  -d '{"source_url": "http://127.0.0.1:8001/docs", "target_url": "http://127.0.0.1:8002/docs"}'
```

The AI writes the first mapping right away. Read it with
`GET /api/integrations/{id}/report?format=markdown`.

## How it works

1. **Create:** give two URLs (a Swagger `/docs` page or the spec JSON itself). The app
   fetches and parses both into systems, entities and fields.
2. **Propose:** the LLM maps source fields to target fields. Each line has a transform,
   a confidence score and a rationale. Lines under 0.7 confidence are flagged.
3. **Review:** comment on the whole mapping or on one line, edit the mapping directly, or ask
   the AI to **refine** it from the open comments. Every save is a version you can diff and
   restore. Lines can be approved one by one.
4. **Approve mapping:** code is generated from the mapping with Jinja2 templates. If the
   mapping changes later, the code is regenerated.
5. **Final approve / reject:** download a zip with `connector.py`, `test_connector.py`,
   `mapping.json` and `REVIEW.md`.

The **mapping (JSON)** is the source of truth; code is always generated from it.

### Mapping lines

| Kind | Transforms |
|---|---|
| 1 → 1 | `copy`, `lowercase`, `uppercase`, `strip`, `to_string`, `to_int`, `to_float`, `to_bool`, `date_format`, `map_values` |
| 1 → many | `split` (e.g. `full_name` → `first_name` + `last_name`) |
| many → 1 | `concat` |
| 0 → 1 | `constant` |
| rules | `case`: "if X then A, if Y then B, otherwise default" |

Each line can also have a `condition` (apply the line only if it holds), and the mapping can
have `filters` (skip records). Fields can stay unmapped. Only an unmapped **required** target
field gives a warning.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/integrations` | Create from two URLs (or inline specs) |
| GET | `/api/integrations` · `/{id}` | List / details |
| GET | `/api/integrations/{id}/systems` | Parsed source + target fields |
| POST | `/api/integrations/{id}/propose` | AI writes the mapping |
| GET / PUT | `/api/integrations/{id}/mapping` | Read / replace the mapping (+ validation) |
| POST | `/api/integrations/{id}/preview` | Run the mapping on a sample record |
| GET | `/api/integrations/{id}/report` | Review report (`?format=markdown`) |
| GET / POST / PATCH | `/api/integrations/{id}/comments[/{cid}]` | Comments (overall or per line) |
| POST / DELETE | `/api/integrations/{id}/mapping/lines/{line}/approve` | Approve one line |
| POST | `/api/integrations/{id}/refine` | AI revises the mapping from open comments |
| GET / POST | `/api/integrations/{id}/versions[/{n}[/restore]]` | Version history / restore |
| POST | `/api/integrations/{id}/mapping/approve` | Approve mapping → generate code |
| POST | `/api/integrations/{id}/generate` | Regenerate code |
| POST | `/api/integrations/{id}/approve` · `/reject` | Final decision |
| GET | `/api/integrations/{id}/download` | Zip of the generated files |
| GET | `/health` | Health check (no auth) |

## Configuration

All settings come from environment variables (see [.env.example](.env.example)).

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Needed for the AI features |
| `INTEGRATEAI_API_KEY` | none | If set, `/api` calls need the header `X-API-Key` |
| `INTEGRATEAI_DB_URL` | `sqlite:///./integrateai.db` | Database |
| `LLM_PROVIDER` / `LLM_MODEL` | `anthropic` / `claude-opus-5-5` | LLM choice |
| `AUTO_PROPOSE` | `true` | AI proposes the mapping on create |
| `INTEGRATEAI_TEMPLATE_DIR` | none | Your own Jinja2 templates (override the defaults) |

## Project structure

```
integrateai/
├── main.py         # entry point: uvicorn integrateai.main:app
├── app.py          # app factory (settings, DB, routes, auth, error handling)
├── config.py       # settings from environment variables
├── observability.py# logging + safe error responses
├── api/            # HTTP routes, request/response schemas, API-key check
├── specs/          # fetch + parse OpenAPI specs into fields
├── mapping/        # mapping model, transforms, validation, AI proposal
├── review/         # comments, versions, AI refine, review report
├── codegen/        # Jinja2 templates → connector + tests
├── llm/            # LLM client interface + Anthropic provider
└── store/          # SQLite / SQLAlchemy models
demo/               # MiniCRM + MiniBilling sample APIs
tests/              # pytest suite (LLM is mocked)
```

## Safety

- Secrets come from environment variables only; nothing is hardcoded.
- Generated code is never imported into the app. Every value written into it is escaped,
  and the result is syntax-checked.
- Internal errors return a generic message; details go to the server log only.

## Tests

```bash
pytest -q
```

The LLM is replaced by a fake in all tests, so no API key is needed.

## Status

Done: spec parsing, mapping model, AI proposal, review loop, review report, code generation.
Next: knowledge graph (memory of approved mappings), test runner + AI fix loop, background
agent runs, demo eval, web UI. See [CLAUDE.md](CLAUDE.md) for the full plan.
