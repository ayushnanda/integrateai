"""The review report: everything a reviewer needs about one integration, as JSON or Markdown.

Stands in for the UI: each mapping line is shown as `sources → targets` with a symbol,
a plain-English rule, its condition, confidence, approval, comments, and what it does
to a sample record.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel

from integrateai.mapping import MappingError, sample_record, transform_record, validate_mapping
from integrateai.mapping import runtime as rt
from integrateai.mapping.engine import evaluate_line
from integrateai.mapping.models import TRANSFORMS, Condition, FieldMapping, MappingSet
from integrateai.review import service
from integrateai.store.models import Integration

SYMBOLS = {
    "copy": "→ rename", "split": "✂ split", "concat": "⊕ combine", "date_format": "📅 date",
    "map_values": "⇄ lookup", "constant": "= constant", "case": "◇ rules",
    "lowercase": "Aa lowercase", "uppercase": "AA uppercase", "strip": "␣ trim",
    "to_string": "⚙ to text", "to_int": "⚙ to integer", "to_float": "⚙ to number", "to_bool": "⚙ to yes/no",
}
_OPS = {
    "equals": "=", "not_equals": "≠", "in": "is one of", "not_in": "is not one of", "contains": "contains",
    "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "empty": "is empty", "not_empty": "is not empty",
}
_DATE_NAMES = {"iso": "ISO date-time", "date": "YYYY-MM-DD", "epoch": "Unix seconds"}


# -- report models ------------------------------------------------------------------------------


class CommentBrief(BaseModel):
    id: str
    author: str
    text: str
    scope: str
    status: str
    replies: list[str] = []


class ReportLine(BaseModel):
    number: int
    id: str
    mapping: str  # "full_name → first_name, last_name"
    shape: Literal["1:1", "1:N", "N:1", "0:1", "rules"]
    symbol: str
    rule: str  # plain-English description of the transform
    condition: str | None = None
    default: Any = None
    confidence: float
    low_confidence: bool
    from_memory: bool
    approved: bool
    rationale: str = ""
    sample: str  # what this line does to the sample record
    comments: list[CommentBrief] = []


class FieldBrief(BaseModel):
    path: str
    type: str
    required: bool


class Summary(BaseModel):
    lines: int = 0
    approved_lines: int = 0
    low_confidence_lines: int = 0
    open_comments: int = 0
    errors: int = 0
    warnings: int = 0
    unmapped_required_targets: int = 0


class CodeStatus(BaseModel):
    generated: bool
    connector_lines: int = 0
    test_lines: int = 0
    test_results: dict[str, Any] | None = None


class ReviewReport(BaseModel):
    id: int
    name: str
    status: str
    stage: str
    version: int
    source: str  # "MiniCRM 1.0.0 / Customer (http://...)"
    target: str
    summary: Summary
    next_steps: list[str]
    filters: list[str] = []
    lines: list[ReportLine] = []
    unmapped_source: list[FieldBrief] = []
    unmapped_target: list[FieldBrief] = []
    issues: list[str] = []
    overall_comments: list[CommentBrief] = []
    sample_input: dict[str, Any] | None = None
    sample_output: dict[str, Any] | None = None
    sample_error: str | None = None
    code: CodeStatus
    versions: list[str] = []


# -- building -----------------------------------------------------------------------------------


def _value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def describe_condition(c: Condition | dict) -> str:
    c = c if isinstance(c, Condition) else Condition.model_validate(c)
    if c.op in ("empty", "not_empty"):
        return f"{c.field} {_OPS[c.op]}"
    return f"{c.field} {_OPS[c.op]} {_value(c.value)}"


def describe_rule(line: FieldMapping) -> str:
    p = line.params
    t = line.transform
    if t == "copy":
        return "copied as is"
    if t == "split":
        on = f"on {_value(p['separator'])}" if p.get("separator") else "on spaces"
        return f"split {on} into {len(line.targets)} parts (the last part keeps the rest)"
    if t == "concat":
        return f"joined with {_value(p.get('separator', ' '))}, skipping empty values"
    if t == "date_format":
        src = _DATE_NAMES.get(p.get("from_format", "iso"), p.get("from_format"))
        dst = _DATE_NAMES.get(p["to_format"], p["to_format"])
        return f"date converted from {src} to {dst}"
    if t == "map_values":
        pairs = ", ".join(f"{_value(k)}→{_value(v)}" for k, v in p["values"].items())
        fallback = f"; anything else → {_value(p['fallback'])}" if "fallback" in p else "; anything else → left out"
        return f"looked up: {pairs}{fallback}"
    if t == "constant":
        return f"always {_value(p['value'])}"
    if t == "case":
        parts = []
        for i, rule in enumerate(p["rules"]):
            then = rule["then"]
            result = f"value of {then['field']}" if then.get("field") is not None else _value(then.get("value"))
            parts.append(f"{'if' if i == 0 else 'else if'} {describe_condition(rule['when'])} → {result}")
        otherwise = _value(line.default) if line.default is not None else "left out"
        return "; ".join(parts) + f"; otherwise {otherwise}"
    return TRANSFORMS[t].description.lower()


def _shape(line: FieldMapping) -> str:
    return {"one": "1:1", "split": "1:N", "concat": "N:1", "constant": "0:1", "case": "rules"}[TRANSFORMS[line.transform].kind]


def _sample_effect(line: FieldMapping, record: dict) -> str:
    if line.condition and not rt.check(record, line.condition.field, line.condition.op, line.condition.value):
        return "condition not met → line skipped"
    try:
        values = evaluate_line(line, record)
    except (rt.TransformError, TypeError, ValueError) as exc:
        return f"ERROR: {exc}"
    inputs = ", ".join(_value(rt.get_path(record, s)) for s in line.sources)
    outputs = []
    for target, value in zip(line.targets, values):
        if rt.is_empty(value):
            value = line.default
        outputs.append(f"{target}={_value(value)}" if not rt.is_empty(value) else f"{target} left out")
    return f"{inputs or '(no input)'} → {', '.join(outputs)}"


def _brief(comment) -> CommentBrief:
    return CommentBrief(id=comment.id, author=comment.author, text=comment.text, scope=comment.scope,
                        status=comment.status, replies=[f"{r.author}: {r.text}" for r in comment.replies])


def build_report(integration: Integration, low_confidence_threshold: float = 0.7) -> ReviewReport:
    source, target = service.parse_systems(integration)
    mapping: MappingSet | None = service.load_mapping(integration)
    comments = service.load_comments(integration)
    versions = service.load_versions(integration)

    def system_label(system, entity, url):
        return f"{system.name} {system.version}" + (f" / {entity}" if entity else "") + (f" ({url})" if url else "")

    code = CodeStatus(
        generated=bool(integration.generated_code),
        connector_lines=len((integration.generated_code or "").splitlines()),
        test_lines=len((integration.generated_tests or "").splitlines()),
        test_results=integration.test_results,
    )
    report = ReviewReport(
        id=integration.id, name=integration.name, status=integration.status.value,
        stage=integration.review_stage, version=len(versions),
        source=system_label(source, mapping and mapping.source_entity, integration.source_url),
        target=system_label(target, mapping and mapping.target_entity, integration.target_url),
        summary=Summary(open_comments=sum(c.status == "open" for c in comments)),
        next_steps=[], code=code,
        overall_comments=[_brief(c) for c in comments if c.line_id is None],
        versions=[f"v{v.version} by {v.author}: {v.summary}" for v in versions],
    )
    if mapping is None:
        report.next_steps = ["Add a mapping: PUT /mapping (fields: GET /systems)"]
        return report

    validation = validate_mapping(mapping, source, target, low_confidence_threshold)
    approved = service.line_status(integration, mapping)
    src_entity = source.entity(mapping.source_entity)
    tgt_entity = target.entity(mapping.target_entity)
    sample = sample_record(src_entity)
    by_line: dict[str, list] = {}
    for c in comments:
        if c.line_id:
            by_line.setdefault(c.line_id, []).append(_brief(c))

    report.filters = [describe_condition(f) for f in mapping.filters]
    report.lines = [
        ReportLine(
            number=n, id=line.id,
            mapping=f"{', '.join(line.sources) or '(constant)'} → {', '.join(line.targets)}",
            shape=_shape(line), symbol=SYMBOLS[line.transform], rule=describe_rule(line),
            condition=describe_condition(line.condition) if line.condition else None,
            default=line.default, confidence=line.confidence,
            low_confidence=line.confidence < low_confidence_threshold,
            from_memory=line.from_memory, approved=approved[line.id], rationale=line.rationale,
            sample=_sample_effect(line, sample), comments=by_line.get(line.id, []),
        )
        for n, line in enumerate(mapping.mappings, start=1)
    ]
    report.unmapped_source = [FieldBrief(path=f.path, type=f.type, required=f.required)
                              for f in src_entity.fields if f.path in validation.unmapped_source]
    report.unmapped_target = [FieldBrief(path=f.path, type=f.type, required=f.required)
                              for f in tgt_entity.fields if f.path in validation.unmapped_target]
    report.issues = [f"{i.level.upper()}" + (f" (line {i.line})" if i.line else "") + f": {i.message}"
                     for i in validation.issues]
    report.sample_input = sample
    try:
        report.sample_output = transform_record(mapping, sample)
    except MappingError as exc:
        report.sample_error = str(exc)

    report.summary = Summary(
        lines=len(mapping.mappings),
        approved_lines=sum(approved.values()),
        low_confidence_lines=len(validation.low_confidence_lines),
        open_comments=report.summary.open_comments,
        errors=len(validation.errors),
        warnings=sum(i.level == "warning" for i in validation.issues),
        unmapped_required_targets=sum(f.required for f in report.unmapped_target),
    )
    report.next_steps = _next_steps(report)
    return report


def _next_steps(r: ReviewReport) -> list[str]:
    s = r.summary
    if r.status == "APPROVED":
        return ["Done. Download the connector: GET /download"]
    steps = []
    if s.open_comments:
        steps.append(f"Address {s.open_comments} open comment(s): POST /refine (agent) or edit with PUT /mapping")
    if s.low_confidence_lines:
        low = ", ".join(str(line.number) for line in r.lines if line.low_confidence)
        steps.append(f"Check low-confidence line(s) {low}")
    if s.unmapped_required_targets:
        names = ", ".join(f.path for f in r.unmapped_target if f.required)
        steps.append(f"Required target field(s) not mapped: {names} (map them or give a constant)")
    if r.sample_error:
        steps.append("Fix the line that fails on the sample record (see sample_error)")
    if r.stage == "MAPPING":
        steps.append("When happy: approve lines (POST /mapping/lines/{id}/approve) or all at once (POST /mapping/approve)")
    else:
        steps.append("Review the generated code (GET /download); comment with scope=code, then POST /approve or /reject")
    return steps


# -- markdown -----------------------------------------------------------------------------------


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_markdown(r: ReviewReport) -> str:
    s = r.summary
    out = [
        f"# Review: {r.name}",
        "",
        f"**Status:** {r.status} · **Stage:** {r.stage} · **Version:** {r.version}",
        "",
        f"- **Source:** {r.source}",
        f"- **Target:** {r.target}",
        "",
        "## Summary",
        "",
        f"{s.lines} lines · {s.approved_lines} approved · {s.low_confidence_lines} low confidence · "
        f"{s.open_comments} open comments · {s.errors} errors · {s.warnings} warnings",
        "",
        "## Next steps",
        "",
        *[f"{i}. {step}" for i, step in enumerate(r.next_steps, start=1)],
    ]
    if r.filters:
        out += ["", "## Records are skipped unless", "", *[f"- {f}" for f in r.filters]]
    if r.lines:
        out += ["", "## Mapping", "",
                "| # | Mapping | Type | Rule | Condition | Confidence | ✓ | Sample |",
                "|---|---|---|---|---|---|---|---|"]
        for line in r.lines:
            conf = f"{line.confidence:.2f}" + (" ⚠" if line.low_confidence else "") + (" 🧠" if line.from_memory else "")
            out.append(
                f"| {line.number} | `{_cell(line.mapping)}` | {line.symbol} | {_cell(line.rule)} | "
                f"{_cell(line.condition or '')} | {conf} | {'✅' if line.approved else '⬜'} | {_cell(line.sample)} |"
            )
        line_comments = [(line, c) for line in r.lines for c in line.comments]
        if line_comments:
            out += ["", "### Comments on lines", ""]
            for line, c in line_comments:
                out.append(f"- **Line {line.number}** [{c.status}] {c.author}: {c.text}")
                out += [f"  - ↳ {reply}" for reply in c.replies]
    if r.overall_comments:
        out += ["", "## Overall comments", ""]
        for c in r.overall_comments:
            out.append(f"- [{c.status}] ({c.scope}) {c.author}: {c.text}")
            out += [f"  - ↳ {reply}" for reply in c.replies]
    if r.issues:
        out += ["", "## Warnings and errors", "", *[f"- {i}" for i in r.issues]]
    if r.unmapped_source or r.unmapped_target:
        out += ["", "## Unmapped fields", ""]
        if r.unmapped_source:
            out.append("- **Source (ignored):** " + ", ".join(f"`{f.path}`" for f in r.unmapped_source))
        if r.unmapped_target:
            out.append("- **Target (left out):** " + ", ".join(
                f"`{f.path}`" + (" **(required)**" if f.required else "") for f in r.unmapped_target))
    if r.sample_input is not None:
        out += ["", "## Sample", "", "Input:", "```json", json.dumps(r.sample_input, indent=2, ensure_ascii=False), "```"]
        if r.sample_error:
            out += ["", f"**Error:** {r.sample_error}"]
        else:
            out += ["Output:", "```json", json.dumps(r.sample_output, indent=2, ensure_ascii=False), "```"]
    out += ["", "## Code", ""]
    if r.code.generated:
        out.append(f"Generated: connector {r.code.connector_lines} lines, tests {r.code.test_lines} lines.")
    else:
        out.append("Not generated yet (generated when the mapping is approved).")
    if r.versions:
        out += ["", "## History", "", *[f"- {v}" for v in r.versions]]
    return "\n".join(out) + "\n"
