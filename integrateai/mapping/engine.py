"""Apply a MappingSet to records in-process (preview, and the oracle for generated tests).

All value logic lives in `runtime`; this module only wires mapping lines to it.
Codegen renders the same calls as Python source, so the two cannot drift apart.
"""

from __future__ import annotations

from typing import Any

from integrateai.mapping import runtime as rt
from integrateai.mapping.models import TRANSFORMS, FieldMapping, MappingSet


class MappingError(ValueError):
    """A line failed on a specific record; the message says which line and why."""


def evaluate_line(line: FieldMapping, record: dict[str, Any]) -> list[Any]:
    """Raw output values of one line, one per target (before defaults/omission)."""
    fn = getattr(rt, line.transform)
    kind = TRANSFORMS[line.transform].kind
    if kind == "one":
        return [fn(rt.get_path(record, line.sources[0]), **line.params)]
    if kind == "split":
        return fn(rt.get_path(record, line.sources[0]), parts=len(line.targets), **line.params)
    if kind == "concat":
        return [fn([rt.get_path(record, s) for s in line.sources], **line.params)]
    if kind == "case":
        return [fn(record, **line.params)]
    return [fn(**line.params)]  # constant


def passes_filters(mapping: MappingSet, record: dict[str, Any]) -> bool:
    return all(rt.check(record, f.field, f.op, f.value) for f in mapping.filters)


def transform_record(mapping: MappingSet, record: dict[str, Any]) -> dict[str, Any] | None:
    """Target payload for one source record, or None if a filter skips it."""
    if not passes_filters(mapping, record):
        return None
    out: dict[str, Any] = {}
    for number, line in enumerate(mapping.mappings, start=1):
        if line.condition and not rt.check(record, line.condition.field, line.condition.op, line.condition.value):
            continue
        try:
            values = evaluate_line(line, record)
        except (rt.TransformError, TypeError, ValueError) as exc:
            arrow = f"{', '.join(line.sources) or '(constant)'} → {', '.join(line.targets)}"
            raise MappingError(f"line {number} ({arrow}, {line.transform}): {exc}") from exc
        for target, value in zip(line.targets, values):
            rt.put(out, target, value, line.default)
    return out
