"""State changes on an Integration during review, in one place.

Every route that changes the mapping goes through `save_mapping`, so versions,
approvals and generated code can never drift apart:
- each save appends a version (with a diff against the previous one);
- line approvals are fingerprints, so a changed line is automatically unapproved;
- in the MAPPING stage code is cleared; in the CODE stage it is regenerated.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from integrateai.codegen import CodegenError, generate
from integrateai.mapping import MappingSet
from integrateai.review.models import Comment, MappingDiff, MappingVersion, ReviewStage, diff_mappings
from integrateai.specs import SystemSpec, parse_openapi
from integrateai.store.models import Integration, IntegrationStatus, utcnow


def parse_systems(integration: Integration) -> tuple[SystemSpec, SystemSpec]:
    return parse_openapi(integration.source_spec), parse_openapi(integration.target_spec)


def load_mapping(integration: Integration) -> MappingSet | None:
    return MappingSet.model_validate(integration.mapping) if integration.mapping else None


def load_versions(integration: Integration) -> list[MappingVersion]:
    return [MappingVersion.model_validate(v) for v in integration.mapping_versions]


def load_comments(integration: Integration) -> list[Comment]:
    return [Comment.model_validate(c) for c in integration.comments]


def store_comments(integration: Integration, comments: list[Comment]) -> None:
    integration.comments = [c.model_dump(mode="json") for c in comments]


def add_audit(integration: Integration, node: str, input_summary: str = "", output_summary: str = "",
              duration_ms: float = 0.0, tokens: int = 0) -> None:
    entry = {
        "node": node, "input_summary": input_summary, "output_summary": output_summary,
        "duration_ms": round(duration_ms, 1), "tokens": tokens, "at": utcnow().isoformat(),
    }
    integration.audit_trail = [*integration.audit_trail, entry]


def line_status(integration: Integration, mapping: MappingSet) -> dict[str, bool]:
    approvals = integration.line_approvals or {}
    return {line.id: approvals.get(line.id) == line.fingerprint() for line in mapping.mappings}


def approve_lines(integration: Integration, mapping: MappingSet, line_ids: list[str]) -> None:
    by_id = {line.id: line for line in mapping.mappings}
    integration.line_approvals = {**(integration.line_approvals or {}),
                                  **{i: by_id[i].fingerprint() for i in line_ids}}


def regenerate(integration: Integration, template_dir: str | None) -> str | None:
    """(Re)build code from the current mapping. Returns an error message, or None."""
    mapping = load_mapping(integration)
    try:
        code = generate(
            mapping, *parse_systems(integration), name=integration.name,
            template_dir=Path(template_dir) if template_dir else None,
        )
    except CodegenError as exc:
        clear_code(integration)
        add_audit(integration, "generate_code", f"{len(mapping.mappings)} lines", f"failed: {exc}")
        return str(exc)
    integration.generated_code = code.connector
    integration.generated_tests = code.tests
    integration.test_results = None  # new code, not yet tested
    add_audit(integration, "generate_code", f"{len(mapping.mappings)} lines",
              f"connector {len(code.connector.splitlines())} lines, tests {len(code.tests.splitlines())} lines")
    return None


def clear_code(integration: Integration) -> None:
    integration.generated_code = None
    integration.generated_tests = None
    integration.test_results = None


@dataclass(frozen=True)
class SaveOutcome:
    version: int
    diff: MappingDiff
    codegen_error: str | None


def save_mapping(integration: Integration, mapping: MappingSet, *, author: str, summary: str,
                 template_dir: str | None = None) -> SaveOutcome:
    diff = diff_mappings(load_mapping(integration), mapping)
    version = len(integration.mapping_versions) + 1
    record: dict[str, Any] = MappingVersion(
        version=version, author=author, summary=summary[:500], created_at=utcnow(), diff=diff, mapping=mapping,
    ).model_dump(mode="json")
    integration.mapping = mapping.model_dump(mode="json")
    integration.mapping_versions = [*integration.mapping_versions, record]
    integration.status = IntegrationStatus.DRAFT
    # Forget approvals of lines that no longer exist (changed lines fail the fingerprint check).
    keep = {line.id for line in mapping.mappings}
    integration.line_approvals = {k: v for k, v in (integration.line_approvals or {}).items() if k in keep}

    codegen_error = None
    if integration.review_stage == ReviewStage.CODE.value:
        codegen_error = regenerate(integration, template_dir)
    else:
        clear_code(integration)
    return SaveOutcome(version=version, diff=diff, codegen_error=codegen_error)
