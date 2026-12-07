"""Pydantic v2 request/response models for the REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    """Give each system as a URL (its Swagger page or spec URL) or as the spec itself."""

    name: str | None = Field(default=None, max_length=200)  # default: "Source → Target"
    source_url: str | None = None
    target_url: str | None = None
    source_spec: dict[str, Any] | None = None
    target_spec: dict[str, Any] | None = None
    # Let the agent write the first mapping now. None = the AUTO_PROPOSE setting (default on).
    propose: bool | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("source_spec", "target_spec")
    @classmethod
    def _parseable_openapi(cls, spec: dict[str, Any] | None) -> dict[str, Any] | None:
        # Parse at upload time so a broken spec fails now, not halfway through a run.
        # SpecError is a ValueError, so Pydantic turns it into a 422 with the message.
        if spec is not None:
            parse_openapi(spec)
        return spec

    @model_validator(mode="after")
    def _one_source_per_side(self) -> IntegrationCreate:
        for side in ("source", "target"):
            has_url = bool(getattr(self, f"{side}_url"))
            has_spec = getattr(self, f"{side}_spec") is not None
            if has_url == has_spec:
                raise ValueError(f"give either {side}_url or {side}_spec (exactly one)")
        return self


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


class ProposeRequest(BaseModel):
    source_entity: str | None = None  # pin the entities, or let the agent choose
    target_entity: str | None = None
    instructions: str = Field(default="", max_length=4000)  # e.g. "only active customers"
    replace: bool = False  # required to overwrite an existing mapping


class ProposeResponse(MappingResponse):
    notes: str  # the agent's notes for the reviewer
    tokens: int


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
    source_url: str | None = None
    target_url: str | None = None
    source_spec: dict[str, Any]
    target_spec: dict[str, Any]
    mapping: MappingSet | None = None
    generated_code: str | None = None
    generated_tests: str | None = None
    test_results: TestResults | None = None
    review: Review | None = None
    audit_trail: list[AuditEntry] = []
