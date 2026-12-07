"""Plausible sample records built from a spec (used for preview and generated tests)."""

from __future__ import annotations

from typing import Any

from integrateai.mapping import runtime as rt
from integrateai.specs import Entity, FieldSpec

# Checked in order against the lower-cased field name.
_NAME_HINTS = [
    ("first", "Jane"),
    ("last", "Doe"),
    ("full", "Jane Doe"),
    ("email", "jane.doe@example.com"),
    ("phone", "+1 555 0100"),
    ("mobile", "+1 555 0100"),
    ("country", "US"),
    ("city", "Springfield"),
    ("currency", "USD"),
    ("url", "https://example.com"),
    ("name", "Jane Doe"),
]


def sample_value(field: FieldSpec) -> Any:
    if field.example is not None:
        return field.example
    if field.enum:
        return field.enum[0]
    if field.format == "date-time":
        return "2024-01-15T10:30:00+00:00"
    if field.format == "date":
        return "2024-01-15"
    if field.format == "email":
        return "jane.doe@example.com"
    if field.type == "string":
        name = field.name.lower()
        for hint, value in _NAME_HINTS:
            if hint in name:
                return value
        return f"sample {field.name}"
    return {"integer": 42, "number": 9.99, "boolean": True, "array": [], "object": {}}.get(field.type)


def sample_record(entity: Entity) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for field in entity.fields:
        value = sample_value(field)
        if value is not None:
            rt.put(record, field.path, value)
    return record
