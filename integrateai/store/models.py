"""App data tables.

Nested data (mappings, test results, review, audit trail) is stored in JSON
columns: it is always read and written as a whole with its integration, so
separate tables would add joins without adding value. Note that SQLAlchemy does
not track in-place mutation of JSON values: always assign a new list/dict
(e.g. `row.audit_trail = [*row.audit_trail, entry]`).
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, Enum, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from integrateai.store.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes, even on SQLite.

    SQLite has no timezone support and returns naive datetimes; without this,
    a value would serialize as "...Z" when created but without it once reloaded.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class IntegrationStatus(str, enum.Enum):
    NEW = "NEW"
    RUNNING = "RUNNING"
    DRAFT = "DRAFT"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class Integration(Base):
    __tablename__ = "integrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)  # where the spec came from
    target_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    source_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    target_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    status: Mapped[IntegrationStatus] = mapped_column(
        Enum(IntegrationStatus, native_enum=False, length=20),
        default=IntegrationStatus.NEW,
    )
    mapping: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # current MappingSet
    # Review loop (see integrateai.review): every saved mapping is a version; comments
    # are overall or per line; a line approval is the fingerprint of the approved content.
    review_stage: Mapped[str] = mapped_column(String(20), default="MAPPING")
    mapping_versions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    comments: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    line_approvals: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    generated_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_tests: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_results: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    review: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    audit_trail: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
