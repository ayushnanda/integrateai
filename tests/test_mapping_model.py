from __future__ import annotations

import pytest
from pydantic import ValidationError

from integrateai.mapping import TRANSFORMS, Condition, FieldMapping, MappingError, MappingSet, transform_record
from integrateai.mapping import runtime as rt
from tests.fixtures import ada_record, crm_to_billing_mapping

# -- line shapes ---------------------------------------------------------------


@pytest.mark.parametrize("line", [
    {"sources": ["a"], "targets": ["b"]},                                          # 1:1
    {"sources": ["a"], "targets": ["b", "c"], "transform": "split"},               # 1:N
    {"sources": ["a", "b"], "targets": ["c"], "transform": "concat"},              # N:1
    {"targets": ["c"], "transform": "constant", "params": {"value": 0}},           # 0:1
])
def test_valid_shapes(line):
    FieldMapping.model_validate(line)


@pytest.mark.parametrize("line, message", [
    ({"sources": ["a", "b"], "targets": ["c"]}, "exactly 1 source"),
    ({"sources": ["a"], "targets": ["b"], "transform": "split"}, "at least 2 targets"),
    ({"sources": ["a"], "targets": ["c"], "transform": "concat"}, "at least 2 sources"),
    ({"sources": ["a"], "targets": ["c"], "transform": "constant", "params": {"value": 1}}, "no sources"),
    ({"sources": ["a"], "targets": []}, "at least 1"),
    ({"sources": ["a"], "targets": ["b", "b"], "transform": "split"}, "same target twice"),
    ({"sources": ["a"], "targets": ["b"], "transform": "date_format"}, "missing params"),
    ({"sources": ["a"], "targets": ["b"], "params": {"oops": 1}}, "does not take params"),
    ({"sources": ["a"], "targets": ["b"], "transform": "map_values", "params": {"values": [1]}}, "values must be"),
    ({"sources": ["a"], "targets": ["b", "c"], "transform": "split", "params": {"separator": ""}}, "cannot be empty"),
    ({"sources": ["a"], "targets": ["b"], "transform": "eval"}, "transform"),
    ({"sources": ["a"], "targets": ["b"], "confidence": 1.5}, "confidence"),
])
def test_invalid_lines(line, message):
    with pytest.raises(ValidationError, match=message):
        FieldMapping.model_validate(line)


def test_every_transform_has_a_runtime_function():
    for name in TRANSFORMS:
        assert callable(getattr(rt, name)), name


@pytest.mark.parametrize("rule, ok", [
    ({"field": "x", "op": "empty"}, True),
    ({"field": "x", "op": "empty", "value": 1}, False),
    ({"field": "x", "op": "equals", "value": "US"}, True),
    ({"field": "x", "op": "equals"}, False),
    ({"field": "x", "op": "in", "value": ["US"]}, True),
    ({"field": "x", "op": "in", "value": "US"}, False),
    ({"field": "x", "op": "matches", "value": ".*"}, False),
])
def test_condition_rules(rule, ok):
    if ok:
        Condition.model_validate(rule)
    else:
        with pytest.raises(ValidationError):
            Condition.model_validate(rule)


def test_target_written_by_two_lines_rejected():
    with pytest.raises(ValidationError, match="line 1 and line 2"):
        MappingSet.model_validate({
            "source_entity": "A", "target_entity": "B",
            "mappings": [
                {"sources": ["x"], "targets": ["t"]},
                {"sources": ["y"], "targets": ["t"]},
            ],
        })


def test_line_ids_generated_and_unique():
    ms = MappingSet.model_validate({
        "source_entity": "A", "target_entity": "B",
        "mappings": [{"sources": ["x"], "targets": ["t"]}, {"sources": ["y"], "targets": ["u"]}],
    })
    assert len({line.id for line in ms.mappings}) == 2


# -- applying the mapping --------------------------------------------------------


def test_crm_customer_to_billing_account():
    output = transform_record(crm_to_billing_mapping(), ada_record())
    assert output == {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "mobile": "+44 20 7946 0000",
        "signup_date": "2024-01-15",
        "plan": "basic",
        "country_code": "GB",
    }


def test_filter_skips_record():
    record = ada_record() | {"status": "churned"}
    assert transform_record(crm_to_billing_mapping(), record) is None


def test_unmapped_and_empty_fields_are_left_out():
    record = ada_record() | {"phone": None, "address": {}}
    output = transform_record(crm_to_billing_mapping(), record)
    assert "mobile" not in output
    assert "country_code" not in output
    # source fields with no line (id, address.city) never appear in the output
    assert "id" not in output and "city" not in output


def test_line_condition_and_default():
    mapping = crm_to_billing_mapping(filters=[], mappings=[
        {"sources": ["full_name"], "targets": ["first_name", "last_name"], "transform": "split",
         "default": "-"},
        {"targets": ["plan"], "transform": "constant", "params": {"value": "pro"},
         "condition": {"field": "address.country", "op": "equals", "value": "US"}},
    ])
    gb = transform_record(mapping, ada_record() | {"full_name": "Cher"})
    us = transform_record(mapping, ada_record() | {"address": {"country": "US"}})
    assert gb == {"first_name": "Cher", "last_name": "-"}
    assert us["plan"] == "pro"


def test_concat_many_to_one():
    mapping = MappingSet.model_validate({
        "source_entity": "A", "target_entity": "B",
        "mappings": [{"sources": ["address.city", "address.country"], "targets": ["location"],
                      "transform": "concat", "params": {"separator": ", "}}],
    })
    assert transform_record(mapping, ada_record()) == {"location": "London, GB"}


def test_failure_names_the_line():
    mapping = crm_to_billing_mapping()
    with pytest.raises(MappingError, match=r"line 4 \(created → signup_date, date_format\)"):
        transform_record(mapping, ada_record() | {"created": "last tuesday"})
