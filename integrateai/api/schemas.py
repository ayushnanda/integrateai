"""Pydantic v2 request/response models for the REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from integrateai.store.models import IntegrationStatus


class FieldMapping(BaseModel):
    source_field: str
    target_field: str
    transform: str = "copy"
    confidence: float = Field(ge=0.0, le=1.0)
    from_memory: bool = False


class TestResults(BaseModel):
    __test__ = False  # not a pytest test class, despite the name

    passed: int = 0
    failed: int = 0
    attempts: int = 0
    last_error: str | None = None


class Review(BaseModel):
    reviewer: str | None = None
    notes: str | None = None
    decided_at: datetime | None = None


class AuditEntry(BaseModel):
    node: str
    input_summary: str = ""
    output_summary: str = ""
    duration_ms: float = 0.0
    tokens: int = 0
    at: datetime


class IntegrationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    source_spec: dict[str, Any]
    target_spec: dict[str, Any]

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("source_spec", "target_spec")
    @classmethod
    def _looks_like_openapi(cls, spec: dict[str, Any]) -> dict[str, Any]:
        # A cheap shape check so obvious mistakes fail at upload time.
        # Full parsing (and its errors) happens in integrateai.specs.
        if "openapi" not in spec:
            raise ValueError("spec must be an OpenAPI 3 document (missing 'openapi' key)")
        if not isinstance(spec.get("paths"), dict):
            raise ValueError("spec must contain a 'paths' object")
        return spec


class IntegrationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: IntegrationStatus
    created_at: datetime


class IntegrationDetail(IntegrationSummary):
    source_spec: dict[str, Any]
    target_spec: dict[str, Any]
    mappings: list[FieldMapping] = []
    generated_code: str | None = None
    generated_tests: str | None = None
    test_results: TestResults | None = None
    review: Review | None = None
    audit_trail: list[AuditEntry] = []
