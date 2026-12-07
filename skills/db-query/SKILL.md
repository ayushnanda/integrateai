---
name: db-query
description: Read-only MongoDB queries against the affected service's database, to check which records are affected and confirm what triggers the error (for example orders missing a field the code assumes). Sensitive fields are masked. Use it after the logs and code point to a data condition.
---

# DB Query (read-only)

Runs `find`, `count`, `aggregate` and `describe` against the service's MongoDB. The connection, database, allowed
collections and masked fields are set by IncidentPilot from `services.yaml`. You only choose the query.

## Guardrails (enforced by the script, not by you)

- Only the collections listed in `services.yaml` for this service.
- Read-only: `$out`, `$merge`, `$where`, `$function`, `$accumulator`, `$lookup`, `$graphLookup` and `$unionWith`
  are refused, and aggregation stages must be read-only (`$match`, `$group`, `$project`, `$sort`, `$limit`, `$count`,
  `$unwind`, `$addFields`, ...).
- At most 50 documents are returned and every query has a 5 second server-side time limit.
- Sensitive fields (email, phone, token, card numbers...) are replaced with `"***"` at any depth.
- The connection itself should use a MongoDB user that only has the `read` role.

## Commands

Run with `run_skill_script` (skill `db-query`, script `query_db.py`). Filters and pipelines are JSON strings
(MongoDB Extended JSON, so dates are `{"$date": "2026-11-03T10:00:00Z"}`).

| Goal | args |
|---|---|
| Field names and a masked sample document | `["describe", "orders"]` |
| How many records match | `["count", "orders", "--filter", "{\"discountCode\": null, \"status\": \"FAILED\"}"]` |
| Some matching records | `["find", "orders", "--filter", "{\"status\": \"FAILED\"}", "--limit", "5"]` |
| Only some fields | `["find", "orders", "--filter", "{}", "--projection", "{\"status\": 1, \"discountCode\": 1}"]` |
| Group / count by a field | `["aggregate", "orders", "--pipeline", "[{\"$group\": {\"_id\": \"$status\", \"n\": {\"$sum\": 1}}}]"]` |

Start with `describe` if you do not know the field names.

## Output

JSON: `{"collection": "orders", "total_matches": 38, "returned": 5, "documents": [...]}` for `find`,
`{"collection": "orders", "count": 38}` for `count`, `{"documents": [...]}` for `aggregate`.
Errors are printed as `{"error": "..."}` with a non-zero exit code; a refused query explains why.

## How to use the result

- Compare affected vs unaffected records (e.g. failed orders with and without a discount code) to confirm the trigger.
- Report the blast radius as a number (how many records, since when) in the RCA evidence.
- Never put masked values or personal data in the RCA.

## Running it yourself

```bash
INCIDENTPILOT_MONGO_URI=mongodb://readonly:***@localhost:27017 INCIDENTPILOT_MONGO_DB=orders_service \
INCIDENTPILOT_ALLOWED_COLLECTIONS=orders,customers python skills/db-query/scripts/query_db.py describe orders
```
