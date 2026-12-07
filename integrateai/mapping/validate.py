"""Check a MappingSet against the two parsed specs.

Severity policy:
- error   → the mapping cannot work (unknown entity/field/endpoint). Blocks saving.
- warning → probably wrong but the reviewer may know better (required target left
            unmapped, type mismatch, low confidence). Shown, never blocking.
- Unmapped fields are normal and only listed, because many fields on either side
  simply have no counterpart.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from integrateai.mapping.models import MappingSet
from integrateai.specs import Entity, SystemSpec

_SCALARS = {"string", "integer", "number", "boolean"}
# Transforms that pass the value through unchanged, so types must already agree.
_PASS_THROUGH = {"copy", "strip", "lowercase", "uppercase"}
_CONVERTERS = {"integer": "to_int", "number": "to_float", "string": "to_string", "boolean": "to_bool"}


class Issue(BaseModel):
    level: Literal["error", "warning"]
    message: str
    line: int | None = None  # 1-based mapping line number
    field: str | None = None


class ValidationReport(BaseModel):
    issues: list[Issue] = []
    unmapped_source: list[str] = []
    unmapped_target: list[str] = []
    low_confidence_lines: list[int] = []

    @property
    def ok(self) -> bool:
        return not any(i.level == "error" for i in self.issues)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]


def validate_mapping(
    mapping: MappingSet,
    source: SystemSpec,
    target: SystemSpec,
    low_confidence_threshold: float = 0.7,
) -> ValidationReport:
    report = ValidationReport()
    issue = lambda level, msg, line=None, field=None: report.issues.append(  # noqa: E731
        Issue(level=level, message=msg, line=line, field=field)
    )

    src_entity = source.entity(mapping.source_entity)
    tgt_entity = target.entity(mapping.target_entity)
    if src_entity is None:
        issue("error", f"{source.name} has no entity {mapping.source_entity!r}")
    if tgt_entity is None:
        issue("error", f"{target.name} has no entity {mapping.target_entity!r}")

    _check_endpoints(mapping, source, target, issue)

    # Fields read by filters or conditions count as used, even though they feed no target.
    used_sources: set[str] = {rule.field for rule in mapping.filters}
    for rule in mapping.filters:
        if src_entity and src_entity.field(rule.field) is None:
            issue("error", f"filter uses unknown source field {rule.field!r}", field=rule.field)

    used_targets: set[str] = set()
    for number, line in enumerate(mapping.mappings, start=1):
        used_sources.update(line.sources)
        used_targets.update(line.targets)
        if line.condition:
            used_sources.add(line.condition.field)
        if line.confidence < low_confidence_threshold:
            report.low_confidence_lines.append(number)
            issue("warning", f"low confidence ({line.confidence:.2f}): please check", line=number)
        if src_entity:
            for path in [*line.sources, *([line.condition.field] if line.condition else [])]:
                if src_entity.field(path) is None:
                    issue("error", f"unknown source field {path!r}", line=number, field=path)
        if tgt_entity:
            for path in line.targets:
                if tgt_entity.field(path) is None:
                    issue("error", f"unknown target field {path!r}", line=number, field=path)
        if src_entity and tgt_entity:
            _check_types(line, number, src_entity, tgt_entity, issue)

    if src_entity:
        report.unmapped_source = [f.path for f in src_entity.fields if f.path not in used_sources]
    if tgt_entity:
        report.unmapped_target = [f.path for f in tgt_entity.fields if f.path not in used_targets]
        for field in tgt_entity.fields:
            if field.required and field.path not in used_targets:
                issue("warning", f"required target field {field.path!r} is not mapped", field=field.path)
    return report


def _check_endpoints(mapping: MappingSet, source: SystemSpec, target: SystemSpec, issue) -> None:
    if mapping.source_endpoint:
        ref = mapping.source_endpoint
        endpoint = source.endpoint(ref.method, ref.path)
        if endpoint is None:
            issue("error", f"{source.name} has no endpoint {ref.method.upper()} {ref.path}")
        elif endpoint.response_entity != mapping.source_entity:
            issue("warning", f"{ref.method.upper()} {ref.path} returns {endpoint.response_entity!r}, "
                             f"not {mapping.source_entity!r}")
    if mapping.target_endpoint:
        ref = mapping.target_endpoint
        endpoint = target.endpoint(ref.method, ref.path)
        if endpoint is None:
            issue("error", f"{target.name} has no endpoint {ref.method.upper()} {ref.path}")
        elif endpoint.request_entity != mapping.target_entity:
            issue("warning", f"{ref.method.upper()} {ref.path} accepts {endpoint.request_entity!r}, "
                             f"not {mapping.target_entity!r}")


def _check_types(line, number: int, src_entity: Entity, tgt_entity: Entity, issue) -> None:
    if line.transform not in _PASS_THROUGH:
        return
    src = src_entity.field(line.sources[0])
    tgt = tgt_entity.field(line.targets[0])
    if src is None or tgt is None:
        return
    if src.type in _SCALARS and tgt.type in _SCALARS and src.type != tgt.type:
        if not (src.type == "integer" and tgt.type == "number"):
            issue("warning", f"type mismatch: {src.path} is {src.type}, {tgt.path} is {tgt.type} "
                             f"(consider {_CONVERTERS[tgt.type]})", line=number)
    elif src.format == "date-time" and tgt.format == "date":
        issue("warning", f"{src.path} is a date-time but {tgt.path} is a date (consider date_format)",
              line=number)
