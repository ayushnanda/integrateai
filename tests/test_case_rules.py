"""'If value X then A, if value Y then B' lines (the case transform)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from integrateai.codegen import generate
from integrateai.mapping import FieldMapping, transform_record, validate_mapping
from integrateai.specs import parse_openapi
from tests.fixtures import ada_record, case_mapping


def test_rule_fields_become_line_sources():
    mapping = case_mapping()
    plan = next(line for line in mapping.mappings if line.id == "plan")
    assert plan.sources == ["address.country", "status"]
    # re-validating the dumped line gives the same sources (no duplicates)
    assert FieldMapping.model_validate(plan.model_dump()).sources == plan.sources


@pytest.mark.parametrize("country, status, expected_plan, expected_cc", [
    ("US", "active", "pro", "US"),     # first rule
    ("GB", "vip", "pro", "UK"),        # second rule; cc rule 1 maps GB → UK
    ("FR", "active", "basic", "FR"),   # no plan rule → line default; cc falls to rule 2 (copy field)
    (None, "active", "basic", None),   # nothing matches, no default → country_code left out
])
def test_first_matching_rule_wins(country, status, expected_plan, expected_cc):
    record = ada_record() | {"status": status, "address": {"country": country}}
    output = transform_record(case_mapping(), record)
    assert output["plan"] == expected_plan
    assert output.get("country_code") == expected_cc


@pytest.mark.parametrize("params, message", [
    ({"rules": []}, "non-empty list"),
    ({"rules": [{"when": {"field": "a", "op": "equals", "value": 1}}]}, "exactly 'when' and 'then'"),
    ({"rules": [{"when": {"field": "a", "op": "equals", "value": 1}, "then": {}}]}, "either a 'value' or a 'field'"),
    ({"rules": [{"when": {"field": "a", "op": "equals", "value": 1}, "then": {"value": 1, "field": "b"}}]},
     "either a 'value' or a 'field'"),
    ({"rules": [{"when": {"field": "a", "op": "bogus"}, "then": {"value": 1}}]}, "op"),
])
def test_invalid_rules(params, message):
    with pytest.raises(ValidationError, match=message):
        FieldMapping.model_validate({"targets": ["t"], "transform": "case", "params": params})


def test_rules_on_unknown_fields_fail_validation(crm_spec, billing_spec):
    mapping = case_mapping()
    mapping.mappings[1] = FieldMapping.model_validate({
        "id": "plan", "targets": ["plan"], "transform": "case", "params": {"rules": [
            {"when": {"field": "tier", "op": "equals", "value": "gold"}, "then": {"value": "pro"}},
        ]},
    })
    report = validate_mapping(mapping, parse_openapi(crm_spec), parse_openapi(billing_spec))
    assert any("unknown source field 'tier'" in issue.message for issue in report.errors)


def test_case_renders_as_if_elif_else(crm_spec, billing_spec):
    code = generate(case_mapping(), parse_openapi(crm_spec), parse_openapi(billing_spec))
    assert "    if check(record, 'address.country', 'in', ['US', 'CA']):" in code.connector
    assert "    elif check(record, 'status', 'equals', 'vip'):" in code.connector
    assert "        put(out, 'plan', None, default='basic')" in code.connector
    assert "put(out, 'country_code', get_path(record, 'address.country'))" in code.connector
