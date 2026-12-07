"""Pydantic v2 request/response models for the REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from integrateai.mapping import MappingSet, ValidationReport
from integrateai.review import MappingDiff
from integrateai.review.refine import CommentReply, LineChange
from integrateai.specs import SystemSpec, parse_openapi
from integrateai.store.models import IntegrationStatus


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
    def _parseable_openapi(cls, spec: dict[str, Any]) -> dict[str, Any]:
        # Parse at upload time so a broken spec fails now, not halfway through a run.
        # SpecError is a ValueError, so Pydantic turns it into a 422 with the message.
        parse_openapi(spec)
        return spec


class Systems(BaseModel):
    source: SystemSpec
    target: SystemSpec


class MappingResponse(BaseModel):
    mapping: MappingSet | None = None
    validation: ValidationReport | None = None
    version: int = 0
    stage: str = "MAPPING"
    line_approved: dict[str, bool] = {}  # line id → approved (False once the line changes)
    codegen_error: str | None = None  # set if code had to be regenerated and that failed


class RefineRequest(BaseModel):
    comment_ids: list[str] | None = None  # None = all open comments


class RefineResponse(MappingResponse):
    diff: MappingDiff
    changes: list[LineChange]
    replies: list[CommentReply]
    tokens: int


class Decision(BaseModel):
    reviewer: str = Field(default="reviewer", min_length=1, max_length=100)
    notes: str = Field(default="", max_length=4000)


class Rejection(BaseModel):
    reviewer: str = Field(default="reviewer", min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=4000)


class CommentStatusUpdate(BaseModel):
    status: Literal["open", "resolved"]


class PreviewRequest(BaseModel):
    # Omit to preview against a sample record built from the source spec.
    record: dict[str, Any] | None = None


class PreviewResponse(BaseModel):
    input: dict[str, Any]
    output: dict[str, Any] | None
    skipped: bool  # True when a filter excluded the record


class IntegrationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: IntegrationStatus
    review_stage: str
    created_at: datetime


class IntegrationDetail(IntegrationSummary):
    source_spec: dict[str, Any]
    target_spec: dict[str, Any]
    mapping: MappingSet | None = None
    generated_code: str | None = None
    generated_tests: str | None = None
    test_results: TestResults | None = None
    review: Review | None = None
    audit_trail: list[AuditEntry] = []
