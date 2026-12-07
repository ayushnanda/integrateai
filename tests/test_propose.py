"""The agent writes the first mapping from the two specs (LLM mocked)."""

from __future__ import annotations

import json

import pytest

from integrateai.llm import LLMError
from integrateai.mapping.propose import (
    ProposeError,
    build_propose_prompt,
    propose_mapping,
    source_candidates,
    target_candidates,
)
from integrateai.specs import parse_openapi
from tests.fixtures import FakeLLM, crm_to_billing_mapping, propose_answer


@pytest.fixture(scope="module")
def systems(crm_spec, billing_spec):
    return parse_openapi(crm_spec), parse_openapi(billing_spec)


# -- unit ----------------------------------------------------------------------------------------


def test_candidates_are_readable_and_writable_entities(systems):
    source, target = systems
    assert [e.name for e in source_candidates(source)] == ["Customer", "Contact"]
    assert [e.name for e in target_candidates(target)] == ["AccountCreate", "InvoiceCreate"]


def test_prompt_describes_both_apis(systems):
    source, target = systems
    prompt = build_propose_prompt(source, target, source_candidates(source), target_candidates(target),
                                  "only active customers")
    assert "- GET /customers returns list of Customer" in prompt
    assert "- POST /accounts accepts AccountCreate returns Account" in prompt
    assert '<entity name="Customer">' in prompt and '<entity name="InvoiceCreate">' in prompt
    assert '- full_name: string (required, e.g. "Ada Lovelace") - First and last name in one string' in prompt
    assert '- plan: string (required, one of ["basic", "pro"]) - Billing plan' in prompt
    assert "only active customers" in prompt
    assert "- split [1 source -> 2+ targets]" in prompt


def test_proposal_success_fills_endpoints(systems):
    proposed = crm_to_billing_mapping()
    proposed.mappings[0].from_memory = True  # the model cannot claim memory
    llm = FakeLLM(propose_answer(proposed, notes="Plan defaulted to basic."))

    result = propose_mapping(llm, *systems)

    assert result.attempts == 1 and result.tokens == 200
    assert result.notes == "Plan defaulted to basic."
    assert (result.mapping.source_endpoint.method, result.mapping.source_endpoint.path) == ("GET", "/customers")
    assert (result.mapping.target_endpoint.method, result.mapping.target_endpoint.path) == ("POST", "/accounts")
    assert not any(line.from_memory for line in result.mapping.mappings)


def test_pinned_entities_limit_the_prompt(systems):
    llm = FakeLLM(propose_answer(crm_to_billing_mapping()))
    propose_mapping(llm, *systems, source_entity="Customer", target_entity="AccountCreate")
    assert '<entity name="Contact">' not in llm.prompts[0]
    assert '<entity name="InvoiceCreate">' not in llm.prompts[0]


def test_wrong_entity_choice_is_retried(systems):
    wrong = crm_to_billing_mapping(target_entity="Account")  # response model, not a writable one
    llm = FakeLLM(propose_answer(wrong), propose_answer(crm_to_billing_mapping()))

    result = propose_mapping(llm, *systems)

    assert result.attempts == 2
    assert "target_entity one of ['AccountCreate', 'InvoiceCreate']" in llm.prompts[1]


def test_unknown_fields_are_retried(systems):
    bad = json.loads(crm_to_billing_mapping().model_dump_json())
    bad["mappings"][1]["sources"] = ["email"]  # target name used on the source side
    llm = FakeLLM({"mapping_json": json.dumps(bad), "notes": ""}, propose_answer(crm_to_billing_mapping()))
    assert propose_mapping(llm, *systems).attempts == 2
    assert "unknown source field 'email'" in llm.prompts[1]


def test_invalid_twice_raises(systems):
    with pytest.raises(ProposeError, match="invalid twice") as info:
        propose_mapping(FakeLLM("garbage", {"mapping_json": "[]", "notes": ""}), *systems)
    assert info.value.tokens == 400


# -- API -----------------------------------------------------------------------------------------


@pytest.fixture
def llm():
    return FakeLLM()


def create(client, crm_spec, billing_spec, **extra):
    response = client.post("/api/integrations", json={"source_spec": crm_spec, "target_spec": billing_spec, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def test_create_proposes_the_mapping(client, llm, crm_spec, billing_spec):
    llm.answers.append(propose_answer(crm_to_billing_mapping(), notes="Plan defaulted to basic."))

    body = create(client, crm_spec, billing_spec, propose=True)

    assert body["status"] == "DRAFT"
    assert len(body["mapping"]["mappings"]) == 6
    assert body["audit_trail"][-1]["node"] == "propose_mapping"
    assert body["audit_trail"][-1]["tokens"] == 200
    versions = client.get(f"/api/integrations/{body['id']}/versions").json()
    assert versions[0]["author"] == "agent"
    assert versions[0]["summary"] == "proposed by agent. Plan defaulted to basic."
    report = client.get(f"/api/integrations/{body['id']}/report").json()
    assert report["lines"][0]["mapping"] == "full_name → first_name, last_name"


def test_create_without_propose_flag_uses_setting(client, llm, crm_spec, billing_spec):
    body = create(client, crm_spec, billing_spec)  # tests run with auto_propose off
    assert body["status"] == "NEW" and body["mapping"] is None
    assert llm.prompts == []


def test_failed_proposal_still_creates_then_retry(client, llm, crm_spec, billing_spec):
    llm.answers.append(LLMError("Anthropic credentials missing or invalid"))

    body = create(client, crm_spec, billing_spec, propose=True)

    assert body["status"] == "FAILED"
    assert "credentials" in body["audit_trail"][-1]["output_summary"]

    llm.answers.append(propose_answer(crm_to_billing_mapping()))
    retried = client.post(f"/api/integrations/{body['id']}/propose", json={})
    assert retried.status_code == 200
    assert client.get(f"/api/integrations/{body['id']}").json()["status"] == "DRAFT"


def test_propose_endpoint(client, llm, crm_spec, billing_spec):
    iid = create(client, crm_spec, billing_spec)["id"]
    llm.answers.append(propose_answer(crm_to_billing_mapping(), notes="ok"))

    body = client.post(f"/api/integrations/{iid}/propose",
                       json={"source_entity": "Customer", "target_entity": "AccountCreate",
                             "instructions": "skip churned customers"}).json()

    assert body["notes"] == "ok" and body["version"] == 1 and body["stage"] == "MAPPING"
    assert "skip churned customers" in llm.prompts[0]


def test_propose_does_not_overwrite_without_replace(client, llm, crm_spec, billing_spec):
    llm.answers.append(propose_answer(crm_to_billing_mapping()))
    iid = create(client, crm_spec, billing_spec, propose=True)["id"]
    client.post(f"/api/integrations/{iid}/mapping/approve")

    assert client.post(f"/api/integrations/{iid}/propose", json={}).status_code == 409

    llm.answers.append(propose_answer(crm_to_billing_mapping(filters=[])))
    body = client.post(f"/api/integrations/{iid}/propose", json={"replace": True}).json()
    assert body["version"] == 2
    assert body["stage"] == "MAPPING"  # review restarts
    assert not any(body["line_approved"].values())


def test_propose_unknown_entity_is_422(client, crm_spec, billing_spec):
    iid = create(client, crm_spec, billing_spec)["id"]
    response = client.post(f"/api/integrations/{iid}/propose", json={"source_entity": "Lead"})
    assert response.status_code == 422 and "Lead" in response.json()["detail"]


def test_propose_invalid_twice_is_502_and_failed(client, llm, crm_spec, billing_spec):
    iid = create(client, crm_spec, billing_spec)["id"]
    llm.answers += ["nope", "still nope"]

    response = client.post(f"/api/integrations/{iid}/propose", json={})

    assert response.status_code == 502
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "FAILED"


def test_urls_in_reviewed_connector_out(client, llm, crm_spec, billing_spec):
    """The whole point: two specs in → agent mapping → review → approve → code."""
    llm.answers.append(propose_answer(crm_to_billing_mapping()))
    iid = create(client, crm_spec, billing_spec, propose=True)["id"]

    markdown = client.get(f"/api/integrations/{iid}/report", params={"format": "markdown"}).text
    assert "✂ split" in markdown and "📅 date" in markdown

    assert client.post(f"/api/integrations/{iid}/mapping/approve").status_code == 200
    assert client.post(f"/api/integrations/{iid}/approve", json={"reviewer": "me"}).json()["status"] == "APPROVED"
    assert client.get(f"/api/integrations/{iid}/download").status_code == 200
