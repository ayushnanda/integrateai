"""Review data: comments (overall or per line, on mapping or code) and mapping versions."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from integrateai.mapping import MappingSet


class ReviewStage(str, enum.Enum):
    MAPPING = "MAPPING"  # reviewing lines; code not generated yet
    CODE = "CODE"  # mapping approved; code generated and kept in sync with the mapping


class Reply(BaseModel):
    author: str
    text: str
    at: datetime


class CommentCreate(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    author: str = Field(default="reviewer", min_length=1, max_length=100)
    scope: Literal["mapping", "code"] = "mapping"
    line_id: str | None = None  # None = overall comment

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("comment must not be blank")
        return value.strip()


class Comment(CommentCreate):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: Literal["open", "resolved"] = "open"
    created_at: datetime
    replies: list[Reply] = []
    resolved_in_version: int | None = None


class MappingDiff(BaseModel):
    added: list[str] = []  # line ids
    removed: list[str] = []
    changed: list[str] = []
    filters_changed: bool = False
    endpoints_changed: bool = False

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.filters_changed or self.endpoints_changed)


class VersionSummary(BaseModel):
    version: int
    author: Literal["human", "agent"]
    summary: str
    created_at: datetime
    diff: MappingDiff


class MappingVersion(VersionSummary):
    mapping: MappingSet


def diff_mappings(old: MappingSet | None, new: MappingSet) -> MappingDiff:
    if old is None:
        return MappingDiff(added=[line.id for line in new.mappings], filters_changed=bool(new.filters))
    before = {line.id: line.fingerprint() for line in old.mappings}
    after = {line.id: line.fingerprint() for line in new.mappings}
    return MappingDiff(
        added=[i for i in after if i not in before],
        removed=[i for i in before if i not in after],
        changed=[i for i in after if i in before and after[i] != before[i]],
        filters_changed=old.filters != new.filters,
        endpoints_changed=(old.source_endpoint, old.target_endpoint) != (new.source_endpoint, new.target_endpoint),
    )
