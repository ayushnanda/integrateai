"""The mapping: the reviewable, storable source of truth for an integration.

A MappingSet is what the LLM proposes, what the reviewer edits (drag-and-drop
lines in the UI), what the knowledge graph remembers, and what codegen renders.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, Field, model_validator


class TransformInfo(NamedTuple):
    # one: 1 source → 1 target; split: 1 → 2+; concat: 2+ → 1; constant: 0 → 1;
    # case: ordered "if value X then A" rules over any source fields → 1 target
    kind: Literal["one", "split", "concat", "constant", "case"]
    required_params: frozenset[str] = frozenset()
    optional_params: frozenset[str] = frozenset()
    description: str = ""


def _t(kind, required=(), optional=(), description=""):
    return TransformInfo(kind, frozenset(required), frozenset(optional), description)


# Each key is also the name of a function in integrateai.mapping.runtime.
TRANSFORMS: dict[str, TransformInfo] = {
    "copy": _t("one", description="Use the value as is (rename)"),
    "lowercase": _t("one", description="Lower-case text"),
    "uppercase": _t("one", description="Upper-case text"),
    "strip": _t("one", description="Trim surrounding whitespace"),
    "to_string": _t("one", description="Convert to text"),
    "to_int": _t("one", description="Convert to a whole number"),
    "to_float": _t("one", description="Convert to a number"),
    "to_bool": _t("one", description="Convert yes/no, 1/0, true/false"),
    "date_format": _t("one", ["to_format"], ["from_format"],
                      "Re-format a date: iso | date | epoch | strftime pattern"),
    "map_values": _t("one", ["values"], ["fallback"], "Look up each value in a table"),
    "split": _t("split", optional=["separator"], description="Split one field into several"),
    "concat": _t("concat", optional=["separator"], description="Join several fields into one"),
    "constant": _t("constant", ["value"], description="Always the same value"),
    "case": _t("case", ["rules"], description=(
        "Ordered rules: the first whose `when` holds gives the value; none → the line's default. "
        'rules: [{"when": {condition}, "then": {"value": X} or {"field": "source.path"}}]'
    )),
}

TransformName = Literal[
    "copy", "lowercase", "uppercase", "strip", "to_string", "to_int", "to_float", "to_bool",
    "date_format", "map_values", "split", "concat", "constant", "case",
]

ConditionOp = Literal[
    "equals", "not_equals", "empty", "not_empty", "contains", "in", "not_in", "gt", "gte", "lt", "lte",
]
_UNARY_OPS = {"empty", "not_empty"}
_LIST_OPS = {"in", "not_in"}


class Condition(BaseModel):
    """A safe, declarative rule: never free-form code."""

    field: str = Field(min_length=1)  # source field path
    op: ConditionOp
    value: Any = None

    @model_validator(mode="after")
    def _value_matches_op(self) -> Condition:
        if self.op in _UNARY_OPS:
            if self.value is not None:
                raise ValueError(f"operator {self.op!r} takes no value")
        elif self.op in _LIST_OPS:
            if not isinstance(self.value, list):
                raise ValueError(f"operator {self.op!r} needs a list value")
        elif self.value is None:
            raise ValueError(f"operator {self.op!r} needs a value")
        return self


class FieldMapping(BaseModel):
    """One line in the editor: sources → targets through a transform."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    sources: list[str] = []
    targets: list[str] = Field(min_length=1)
    transform: TransformName = "copy"
    params: dict[str, Any] = {}
    condition: Condition | None = None  # apply this line only when the rule holds
    default: Any = None  # used when the result is empty
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    from_memory: bool = False
    rationale: str = ""

    @model_validator(mode="after")
    def _shape_matches_transform(self) -> FieldMapping:
        info = TRANSFORMS[self.transform]
        if info.kind == "case":
            self._check_case_rules()
        n_src, n_tgt = len(self.sources), len(self.targets)
        expected = {
            "one": (n_src == 1 and n_tgt == 1, "exactly 1 source and 1 target"),
            "split": (n_src == 1 and n_tgt >= 2, "1 source and at least 2 targets"),
            "concat": (n_src >= 2 and n_tgt == 1, "at least 2 sources and 1 target"),
            "constant": (n_src == 0 and n_tgt == 1, "no sources and 1 target"),
            "case": (n_tgt == 1, "exactly 1 target"),
        }
        ok, wanted = expected[info.kind]
        if not ok:
            raise ValueError(f"transform {self.transform!r} needs {wanted} (got {n_src} → {n_tgt})")
        if len(set(self.targets)) != n_tgt:
            raise ValueError("a line cannot write the same target twice")

        missing = info.required_params - self.params.keys()
        if missing:
            raise ValueError(f"transform {self.transform!r} is missing params: {sorted(missing)}")
        unknown = self.params.keys() - info.required_params - info.optional_params
        if unknown:
            raise ValueError(f"transform {self.transform!r} does not take params: {sorted(unknown)}")
        self._check_param_types()
        return self

    def _check_case_rules(self) -> None:
        rules = self.params.get("rules")
        if not isinstance(rules, list) or not rules:
            raise ValueError("case needs a non-empty list of rules")
        read: list[str] = []
        for number, rule in enumerate(rules, start=1):
            if not isinstance(rule, dict) or set(rule) != {"when", "then"}:
                raise ValueError(f"case rule {number} must have exactly 'when' and 'then'")
            when = Condition.model_validate(rule["when"])
            then = rule["then"]
            has_field = isinstance(then, dict) and then.get("field") is not None
            has_value = isinstance(then, dict) and "value" in then
            if has_field == has_value:
                raise ValueError(f"case rule {number}: 'then' needs either a 'value' or a 'field'")
            read += [when.field] + ([then["field"]] if has_field else [])
        # The fields the rules read *are* this line's sources (the editor draws them
        # as lines). Merged deterministically, so re-validating gives the same result.
        self.sources = list(dict.fromkeys([*self.sources, *read]))

    def fingerprint(self) -> str:
        """Hash of what the line *does*; an approval is only valid for this exact content."""
        content = self.model_dump(
            mode="json", include={"sources", "targets", "transform", "params", "condition", "default"}
        )
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]

    def _check_param_types(self) -> None:
        p = self.params
        for key in ("to_format", "from_format"):
            if key in p and not (isinstance(p[key], str) and p[key]):
                raise ValueError(f"{key} must be a non-empty string")
        if "values" in p and not isinstance(p["values"], dict):
            raise ValueError("values must be an object of {source value: target value}")
        if "separator" in p and p["separator"] is not None:
            if not isinstance(p["separator"], str):
                raise ValueError("separator must be a string")
            if self.transform == "split" and p["separator"] == "":
                raise ValueError("split separator cannot be empty (omit it to split on whitespace)")


class EndpointRef(BaseModel):
    method: str
    path: str


class MappingSet(BaseModel):
    """All lines for one source entity → one target entity."""

    source_entity: str
    target_entity: str
    source_endpoint: EndpointRef | None = None  # where records are read (e.g. GET /customers)
    target_endpoint: EndpointRef | None = None  # where payloads are sent (e.g. POST /accounts)
    filters: list[Condition] = []  # skip a record unless every filter holds
    mappings: list[FieldMapping] = []

    @model_validator(mode="after")
    def _each_target_written_once(self) -> MappingSet:
        seen: dict[str, int] = {}
        for index, line in enumerate(self.mappings):
            for target in line.targets:
                if target in seen:
                    raise ValueError(
                        f"target {target!r} is written by line {seen[target] + 1} and line {index + 1}"
                    )
                seen[target] = index
        ids = [line.id for line in self.mappings]
        if len(set(ids)) != len(ids):
            raise ValueError("mapping line ids must be unique")
        return self
