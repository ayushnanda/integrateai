from __future__ import annotations

import copy

import pytest

from integrateai.specs import SpecError, parse_openapi


def doc(schemas=None, paths=None, **extra):
    return {
        "openapi": "3.0.3",
        "info": {"title": "Test", "version": "1"},
        "paths": paths or {},
        "components": {"schemas": schemas or {}},
        **extra,
    }


def fields_by_path(entity):
    return {f.path: f for f in entity.fields}


# -- real FastAPI output -------------------------------------------------------


def test_minicrm_system_basics(crm_spec):
    system = parse_openapi(crm_spec)
    assert system.name == "MiniCRM"
    assert system.version == "1.0.0"
    assert system.base_url == "http://127.0.0.1:8001"
    assert {(e.method, e.path) for e in system.endpoints} == {
        ("GET", "/customers"),
        ("GET", "/customers/{customer_id}"),
        ("GET", "/contacts"),
    }


def test_minicrm_customer_fields(crm_spec):
    customer = parse_openapi(crm_spec).entity("Customer")
    fields = fields_by_path(customer)

    assert set(fields) == {
        "id", "full_name", "email_address", "phone", "created", "status",
        "address.city", "address.country",
    }
    assert fields["full_name"].type == "string"
    assert fields["full_name"].required
    assert fields["full_name"].example == "Ada Lovelace"
    assert fields["full_name"].description.startswith("First and last")
    assert fields["created"].format == "date-time"
    # FastAPI writes Optional[str] as anyOf [string, null]
    assert fields["phone"].type == "string"
    assert fields["phone"].nullable
    assert not fields["phone"].required
    # nested object flattened; parent not required → children not required
    assert fields["address.country"].type == "string"
    assert not fields["address.country"].required


def test_list_endpoint_points_at_entity(crm_spec):
    system = parse_openapi(crm_spec)
    listing = system.endpoint("get", "/customers")
    assert listing.response_entity == "Customer"
    assert listing.response_is_list
    assert listing.operation_id == "listCustomers"
    single = system.endpoint("GET", "/customers/{customer_id}")
    assert single.response_entity == "Customer"
    assert not single.response_is_list


def test_minibilling_request_entity_and_enum(billing_spec):
    system = parse_openapi(billing_spec)
    create = system.endpoint("POST", "/accounts")
    assert create.request_entity == "AccountCreate"
    assert create.response_entity == "Account"

    fields = fields_by_path(system.entity("AccountCreate"))
    assert fields["signup_date"].format == "date"
    assert fields["signup_date"].required
    assert fields["plan"].enum == ["basic", "pro"]  # resolved through $ref to the Plan enum
    assert fields["plan"].required
    assert not fields["last_name"].required
    # The Plan enum itself is not an entity (no properties).
    assert system.entity("Plan") is None


def test_parse_does_not_mutate_input(crm_spec):
    before = copy.deepcopy(crm_spec)
    parse_openapi(crm_spec)
    assert crm_spec == before


# -- schema features -----------------------------------------------------------


def test_all_of_merges_properties_and_required():
    system = parse_openapi(doc({
        "Base": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        "User": {"allOf": [
            {"$ref": "#/components/schemas/Base"},
            {"type": "object", "properties": {"name": {"type": "string"}}},
        ]},
    }))
    fields = fields_by_path(system.entity("User"))
    assert set(fields) == {"id", "name"}
    assert fields["id"].required and not fields["name"].required


@pytest.mark.parametrize("schema", [
    {"type": "string", "nullable": True},                     # OpenAPI 3.0
    {"type": ["string", "null"]},                              # OpenAPI 3.1
    {"anyOf": [{"type": "string"}, {"type": "null"}]},         # FastAPI
])
def test_nullable_spellings(schema):
    system = parse_openapi(doc({"T": {"type": "object", "properties": {"x": schema}}}))
    field = system.entity("T").field("x")
    assert field.type == "string"
    assert field.nullable


def test_self_reference_does_not_recurse_forever():
    system = parse_openapi(doc({
        "Category": {"type": "object", "properties": {
            "name": {"type": "string"},
            "parent": {"$ref": "#/components/schemas/Category"},
        }},
    }))
    fields = fields_by_path(system.entity("Category"))
    assert fields["parent"].type == "object"
    assert set(fields) == {"name", "parent"}


def test_mutual_recursion_terminates():
    system = parse_openapi(doc({
        "A": {"type": "object", "properties": {"b": {"$ref": "#/components/schemas/B"}}},
        "B": {"type": "object", "properties": {"a": {"$ref": "#/components/schemas/A"}, "v": {"type": "integer"}}},
    }))
    assert set(fields_by_path(system.entity("A"))) == {"b.a", "b.v"}


def test_deep_nesting_is_capped():
    leaf = {"type": "object", "properties": {"x": {"type": "string"}}}
    for name in ["d", "c", "b", "a"]:
        leaf = {"type": "object", "properties": {name: leaf}}
    system = parse_openapi(doc({"Deep": leaf}))
    paths = set(fields_by_path(system.entity("Deep")))
    assert paths == {"a.b.c.d"}  # 4 levels kept, 5th kept as a single object field


def test_arrays_are_single_fields():
    system = parse_openapi(doc({"T": {"type": "object", "properties": {
        "tags": {"type": "array", "items": {"type": "string"}},
    }}}))
    assert system.entity("T").field("tags").type == "array"


def test_inline_request_body_gets_a_name():
    system = parse_openapi(doc(paths={"/orders": {"post": {
        "operationId": "create_order",
        "requestBody": {"content": {"application/json": {"schema": {
            "type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"],
        }}}},
        "responses": {"201": {"description": "ok"}},
    }}}))
    endpoint = system.endpoint("POST", "/orders")
    assert endpoint.request_entity == "CreateOrderRequest"
    assert endpoint.response_entity is None
    assert system.entity("CreateOrderRequest").field("total").required


def test_description_next_to_ref_wins():
    system = parse_openapi(doc({
        "Plan": {"type": "string", "enum": ["basic", "pro"], "title": "Plan", "description": "shared"},
        "Account": {"type": "object", "properties": {
            "plan": {"$ref": "#/components/schemas/Plan", "description": "Billing plan", "example": "pro"},
            "backup": {"$ref": "#/components/schemas/Plan"},
        }},
    }))
    entity = system.entity("Account")
    assert entity.field("plan").description == "Billing plan"
    assert entity.field("plan").example == "pro"
    assert entity.field("backup").description == "shared"


def test_3_1_examples_list_is_used():
    system = parse_openapi(doc({"T": {"type": "object", "properties": {
        "x": {"type": "string", "examples": ["first", "second"]},
    }}}))
    assert system.entity("T").field("x").example == "first"


# -- errors --------------------------------------------------------------------


@pytest.mark.parametrize("bad, message", [
    ([], "JSON object"),
    ({"swagger": "2.0", "info": {"title": "x"}, "paths": {}}, "OpenAPI 3"),
    ({"openapi": "3.0.0", "paths": {}}, "info.title"),
    ({"openapi": "3.0.0", "info": {"title": "  "}, "paths": {}}, "info.title"),
    ({"openapi": "3.0.0", "info": {"title": "x"}}, "paths"),
])
def test_invalid_documents(bad, message):
    with pytest.raises(SpecError, match=message):
        parse_openapi(bad)


def test_external_ref_rejected():
    with pytest.raises(SpecError, match="local"):
        parse_openapi(doc({"T": {"type": "object", "properties": {"x": {"$ref": "other.yaml#/X"}}}}))


def test_dangling_ref_rejected():
    with pytest.raises(SpecError, match="unresolvable"):
        parse_openapi(doc({"T": {"type": "object", "properties": {"x": {"$ref": "#/components/schemas/Nope"}}}}))
