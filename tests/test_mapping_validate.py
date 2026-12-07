from __future__ import annotations

import pytest

from integrateai.mapping import sample_record, transform_record, validate_mapping
from integrateai.specs import parse_openapi
from tests.fixtures import crm_to_billing_mapping


@pytest.fixture(scope="module")
def systems(crm_spec, billing_spec):
    return parse_openapi(crm_spec), parse_openapi(billing_spec)


def messages(report, level):
    return [i.message for i in report.issues if i.level == level]


def test_demo_mapping_is_valid(systems):
    report = validate_mapping(crm_to_billing_mapping(), *systems)
    assert report.ok, report.errors
    # unmapped fields are listed, not errors
    assert set(report.unmapped_source) == {"id", "address.city"}
    assert report.unmapped_target == []
    # phone → mobile has confidence 0.6
    assert report.low_confidence_lines == [3]


def test_unknown_fields_and_entities_are_errors(systems):
    mapping = crm_to_billing_mapping(
        mappings=[{"sources": ["nope"], "targets": ["also_nope"]}],
        filters=[{"field": "ghost", "op": "empty"}],
    )
    errors = messages(validate_mapping(mapping, *systems), "error")
    assert any("unknown source field 'nope'" in e for e in errors)
    assert any("unknown target field 'also_nope'" in e for e in errors)
    assert any("'ghost'" in e for e in errors)

    bad_entity = crm_to_billing_mapping(source_entity="Lead")
    assert any("no entity 'Lead'" in e for e in messages(validate_mapping(bad_entity, *systems), "error"))


def test_condition_field_must_exist(systems):
    mapping = crm_to_billing_mapping(mappings=[{
        "sources": ["phone"], "targets": ["mobile"],
        "condition": {"field": "phone_type", "op": "equals", "value": "mobile"},
    }])
    assert not validate_mapping(mapping, *systems).ok


def test_unknown_endpoint_is_error_and_wrong_entity_is_warning(systems):
    mapping = crm_to_billing_mapping(target_endpoint={"method": "DELETE", "path": "/accounts"})
    assert any("no endpoint DELETE /accounts" in e for e in messages(validate_mapping(mapping, *systems), "error"))

    mapping = crm_to_billing_mapping(source_endpoint={"method": "GET", "path": "/contacts"})
    report = validate_mapping(mapping, *systems)
    assert report.ok
    assert any("returns 'Contact'" in w for w in messages(report, "warning"))


def test_missing_required_target_is_warning_not_error(systems):
    mapping = crm_to_billing_mapping(mappings=[{"sources": ["email_address"], "targets": ["email"]}])
    report = validate_mapping(mapping, *systems)
    assert report.ok
    warnings = messages(report, "warning")
    for required in ("first_name", "signup_date", "plan"):
        assert any(f"required target field '{required}'" in w for w in warnings)
    assert not any("'last_name'" in w for w in warnings)  # optional target, silently unmapped


def test_type_hints(systems):
    mapping = crm_to_billing_mapping(mappings=[
        {"sources": ["created"], "targets": ["signup_date"]},  # date-time copied into a date
        {"sources": ["id"], "targets": ["first_name"]},        # integer into string
    ])
    warnings = messages(validate_mapping(mapping, *systems), "warning")
    assert any("consider date_format" in w for w in warnings)
    assert any("consider to_string" in w for w in warnings)


def test_sample_record_feeds_the_mapping(systems):
    source, _ = systems
    record = sample_record(source.entity("Customer"))
    assert record["full_name"] == "Ada Lovelace"  # from the spec example
    assert record["address"]["country"] == "GB"
    output = transform_record(crm_to_billing_mapping(), record)
    assert output["first_name"] == "Ada"
    assert output["signup_date"] == "2024-01-15"
