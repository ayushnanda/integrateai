"""Exception hierarchy. Every error a user can cause or fix derives from IncidentPilotError."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .agent import AuditEntry


class IncidentPilotError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(IncidentPilotError):
    """Invalid or missing configuration (environment variables, services.yaml)."""


class SkillError(IncidentPilotError):
    """A skill is missing, malformed, or was invoked with invalid arguments."""


class RepositoryError(IncidentPilotError):
    """The git repository cannot be opened or the requested object does not exist."""


class LLMError(IncidentPilotError):
    """The LLM provider failed (authentication, rate limit, network, refusal...)."""


class InvestigationError(IncidentPilotError):
    """The agent could not produce a valid RCA. Carries the audit trail collected so far."""

    def __init__(self, message: str, audit_trail: list[AuditEntry] | None = None):
        super().__init__(message)
        self.audit_trail = audit_trail or []


class ReviewError(IncidentPilotError):
    """A review action is not allowed (e.g. approving a report that is already decided)."""
