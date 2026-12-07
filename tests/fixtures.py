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


def ada_record() -> dict:
    from demo.minicrm import CUSTOMERS

    return CUSTOMERS[0].model_dump(mode="json")
