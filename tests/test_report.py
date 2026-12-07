"""The review report (JSON + Markdown) that stands in for the UI."""

from __future__ import annotations

import pytest

from integrateai.mapping import FieldMapping
from integrateai.review.report import describe_condition, describe_rule
from tests.fixtures import case_mapping, crm_to_billing_mapping


@pytest.fixture
def iid(client, crm_spec, billing_spec):
    return client.post("/api/integrations", json={"source_spec": crm_spec, "target_spec": billing_spec}).json()["id"]


def put(client, iid, mapping):
    response = client.put(f"/api/integrations/{iid}/mapping", json=mapping.model_dump(mode="json"))
    assert response.status_code == 200, response.text


def report(client, iid, fmt="json"):
    response = client.get(f"/api/integrations/{iid}/report", params={"format": fmt})
    assert response.status_code == 200, response.text
    return response.json() if fmt == "json" else response.text


def test_report_without_mapping(client, iid):
    body = report(client, iid)
    assert body["lines"] == [] and body["version"] == 0
    assert body["next_steps"] == ["Add a mapping: PUT /mapping (fields: GET /systems)"]
    assert body["source"].startswith("MiniCRM 1.0.0")


def test_report_lines(client, iid):
    put(client, iid, crm_to_billing_mapping())
    client.post(f"/api/integrations/{iid}/comments", json={"text": "use mobile only for US", "line_id": "phone"})
    client.post(f"/api/integrations/{iid}/mapping/lines/email/approve")

    body = report(client, iid)
    lines = {line["id"]: line for line in body["lines"]}

    assert lines["name"]["mapping"] == "full_name → first_name, last_name"
    assert lines["name"]["shape"] == "1:N" and lines["name"]["symbol"] == "✂ split"
    assert lines["name"]["sample"] == '"Ada Lovelace" → first_name="Ada", last_name="Lovelace"'
    assert lines["date"]["rule"] == "date converted from ISO date-time to YYYY-MM-DD"
    assert lines["plan"]["shape"] == "0:1" and lines["plan"]["rule"] == 'always "basic"'
    assert lines["phone"]["low_confidence"] is True
    assert lines["phone"]["comments"][0]["text"] == "use mobile only for US"
    assert lines["email"]["approved"] is True and lines["name"]["approved"] is False
    assert body["filters"] == ['status = "active"']
    assert body["summary"] == {
        "lines": 6, "approved_lines": 1, "low_confidence_lines": 1, "open_comments": 1,
        "errors": 0, "warnings": 1, "unmapped_required_targets": 0,
    }
    assert [f["path"] for f in body["unmapped_source"]] == ["id", "address.city"]
    assert body["sample_output"]["first_name"] == "Ada"
    assert any("open comment" in step for step in body["next_steps"])
    assert any("low-confidence line(s) 3" in step for step in body["next_steps"])


def test_report_shows_case_rules_and_unmapped_required(client, iid):
    put(client, iid, case_mapping())
    lines = {line["id"]: line for line in report(client, iid)["lines"]}
    assert lines["plan"]["rule"] == (
        'if address.country is one of ["US", "CA"] → "pro"; else if status = "vip" → "pro"; otherwise "basic"'
    )
    assert lines["plan"]["shape"] == "rules"
    body = report(client, iid)
    assert body["summary"]["unmapped_required_targets"] == 2
    assert any("email, signup_date" in step for step in body["next_steps"])


def test_report_marks_condition_skips(client, iid):
    put(client, iid, crm_to_billing_mapping(mappings=[
        {"id": "m", "sources": ["phone"], "targets": ["mobile"],
         "condition": {"field": "address.country", "op": "equals", "value": "US"}},
    ]))
    line = report(client, iid)["lines"][0]
    assert line["condition"] == 'address.country = "US"'
    assert line["sample"] == "condition not met → line skipped"


def test_markdown_report(client, iid):
    put(client, iid, crm_to_billing_mapping())
    client.post(f"/api/integrations/{iid}/comments", json={"text": "check phones"})

    text = report(client, iid, "markdown")

    assert text.startswith("# Review: MiniCRM → MiniBilling")
    for heading in ("## Next steps", "## Records are skipped unless", "## Mapping", "## Overall comments",
                    "## Unmapped fields", "## Sample", "## Code", "## History"):
        assert heading in text
    assert '| 1 | `full_name → first_name, last_name` | ✂ split |' in text
    assert "0.60 ⚠" in text
    assert "- [open] (mapping) reviewer: check phones" in text


def test_report_after_approval(client, iid):
    put(client, iid, crm_to_billing_mapping())
    client.post(f"/api/integrations/{iid}/mapping/approve")
    body = report(client, iid)
    assert body["stage"] == "CODE" and body["code"]["generated"] is True
    assert body["summary"]["approved_lines"] == 6
    client.post(f"/api/integrations/{iid}/approve", json={})
    assert report(client, iid)["next_steps"] == ["Done. Download the connector: GET /download"]


def test_unknown_format_is_422(client, iid):
    assert client.get(f"/api/integrations/{iid}/report", params={"format": "pdf"}).status_code == 422


@pytest.mark.parametrize("line, expected", [
    ({"sources": ["s"], "targets": ["t"], "transform": "map_values",
      "params": {"values": {"active": "ACTIVE"}, "fallback": "OTHER"}},
     'looked up: "active"→"ACTIVE"; anything else → "OTHER"'),
    ({"sources": ["a", "b"], "targets": ["t"], "transform": "concat", "params": {"separator": ", "}},
     'joined with ", ", skipping empty values'),
    ({"sources": ["s"], "targets": ["a", "b"], "transform": "split", "params": {"separator": ","}},
     'split on "," into 2 parts (the last part keeps the rest)'),
    ({"sources": ["s"], "targets": ["t"], "transform": "to_int"}, "convert to a whole number"),
])
def test_rule_descriptions(line, expected):
    assert describe_rule(FieldMapping.model_validate(line)) == expected


def test_condition_descriptions():
    assert describe_condition({"field": "email", "op": "not_empty"}) == "email is not empty"
    assert describe_condition({"field": "n", "op": "gte", "value": 3}) == "n ≥ 3"
