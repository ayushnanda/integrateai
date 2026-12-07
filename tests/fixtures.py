"""Shared test data: the MiniCRM customer → MiniBilling account mapping."""

from __future__ import annotations

from integrateai.mapping import MappingSet


def crm_to_billing_mapping(**overrides) -> MappingSet:
    data = {
        "source_entity": "Customer",
        "target_entity": "AccountCreate",
        "source_endpoint": {"method": "GET", "path": "/customers"},
        "target_endpoint": {"method": "POST", "path": "/accounts"},
        "filters": [{"field": "status", "op": "equals", "value": "active"}],
        "mappings": [
            {"id": "name", "sources": ["full_name"], "targets": ["first_name", "last_name"],
             "transform": "split", "confidence": 0.9},
            {"id": "email", "sources": ["email_address"], "targets": ["email"],
             "transform": "lowercase", "confidence": 0.95},
            {"id": "phone", "sources": ["phone"], "targets": ["mobile"], "confidence": 0.6},
            {"id": "date", "sources": ["created"], "targets": ["signup_date"],
             "transform": "date_format", "params": {"to_format": "date"}, "confidence": 0.85},
            {"id": "plan", "targets": ["plan"], "transform": "constant",
             "params": {"value": "basic"}, "confidence": 0.8},
            {"id": "country", "sources": ["address.country"], "targets": ["country_code"],
             "transform": "uppercase", "confidence": 0.75},
        ],
    }
    data.update(overrides)
    return MappingSet.model_validate(data)


def case_mapping() -> MappingSet:
    """'If value X then A, if value Y then B' rules (case transform)."""
    return crm_to_billing_mapping(filters=[], mappings=[
        {"id": "name", "sources": ["full_name"], "targets": ["first_name", "last_name"], "transform": "split"},
        {"id": "plan", "targets": ["plan"], "transform": "case", "default": "basic", "params": {"rules": [
            {"when": {"field": "address.country", "op": "in", "value": ["US", "CA"]}, "then": {"value": "pro"}},
            {"when": {"field": "status", "op": "equals", "value": "vip"}, "then": {"value": "pro"}},
        ]}},
        {"id": "cc", "targets": ["country_code"], "transform": "case", "params": {"rules": [
            {"when": {"field": "address.country", "op": "equals", "value": "GB"}, "then": {"value": "UK"}},
            {"when": {"field": "address.country", "op": "not_empty"}, "then": {"field": "address.country"}},
        ]}},
    ])


class FakeLLM:
    """Scripted stand-in for a real model: returns (or raises) the queued answers in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []

    def generate_json(self, system, prompt, schema):
        import json

        from integrateai.llm import LLMResponse

        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResponse(answer if isinstance(answer, str) else json.dumps(answer), 120, 80)


def refine_answer(mapping: MappingSet, changes=(), replies=()) -> dict:
    return {
        "mapping_json": mapping.model_dump_json(),
        "changes": [{"line_id": i, "summary": s} for i, s in changes],
        "replies": [{"comment_id": c, "resolved": r, "reply": t} for c, r, t in replies],
    }


def propose_answer(mapping: MappingSet, notes: str = "Mapped customers to accounts.", drop_endpoints=True) -> dict:
    """What a model returns from a proposal (endpoints left out by default, to test the fill-in)."""
    data = mapping.model_dump(mode="json")
    if drop_endpoints:
        data["source_endpoint"] = data["target_endpoint"] = None
    import json

    return {"mapping_json": json.dumps(data), "notes": notes}


def ada_record() -> dict:
    from demo.minicrm import CUSTOMERS

    return CUSTOMERS[0].model_dump(mode="json")
