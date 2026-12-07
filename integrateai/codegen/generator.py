"""Render a connector + its pytest tests from an approved mapping, using Jinja2 templates.

Design notes:
- Python logic (which call to emit for each line) lives here; templates only lay
  code out. That keeps templates easy to customise without breaking correctness.
- Every value that reaches the generated source goes through `py_literal` (repr of
  plain JSON data), and every spec-derived string in a comment goes through
  `comment_text`. Spec content is untrusted: it must never become live code.
- Custom templates are code you run, so only point INTEGRATEAI_TEMPLATE_DIR at a
  folder you trust.
"""

from __future__ import annotations

import ast
import math
import pprint
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, StrictUndefined, TemplateError

from integrateai.mapping import MappingError, MappingSet, sample_record, transform_record, validate_mapping
from integrateai.mapping.models import TRANSFORMS, FieldMapping
from integrateai.specs import SystemSpec

DEFAULT_TEMPLATE_DIR = Path(__file__).parent / "templates"
RUNTIME_SOURCE = Path(__file__).parent.parent / "mapping" / "runtime.py"
CONNECTOR_TEMPLATE = "connector.py.j2"
TESTS_TEMPLATE = "test_connector.py.j2"


class CodegenError(ValueError):
    """The mapping cannot be rendered into working code (the message says why)."""


@dataclass(frozen=True)
class GeneratedCode:
    connector: str
    tests: str

    def files(self) -> dict[str, str]:
        return {"connector.py": self.connector, "test_connector.py": self.tests}


# -- safe rendering of values ------------------------------------------------------


def _check_plain_data(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CodegenError(f"cannot render non-finite number {value!r}")
        return
    if isinstance(value, list):
        for item in value:
            _check_plain_data(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CodegenError(f"object keys must be strings, got {key!r}")
            _check_plain_data(item)
        return
    raise CodegenError(f"cannot render value of type {type(value).__name__}")


def py_literal(value: Any) -> str:
    """A Python literal for plain JSON data (safe: repr of str/int/float/bool/None/list/dict)."""
    _check_plain_data(value)
    return repr(value)


def py_block(value: Any) -> str:
    """Like py_literal, but pretty-printed over several lines."""
    _check_plain_data(value)
    return pprint.pformat(value, width=88, sort_dicts=False)


def comment_text(value: Any) -> str:
    """Text that is safe inside a `#` comment: one line, printable characters only."""
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


# -- one mapping line → Python statements ---------------------------------------------


def _kwargs(params: dict[str, Any]) -> str:
    return "".join(f", {key}={py_literal(params[key])}" for key in sorted(params))


def _source(path: str) -> str:
    return f"get_path(record, {py_literal(path)})"


def render_line(line: FieldMapping) -> dict[str, Any]:
    kind = TRANSFORMS[line.transform].kind
    default = f", default={py_literal(line.default)}" if line.default is not None else ""
    if line.transform == "copy":  # a plain rename needs no function call
        statements = [f"put(out, {py_literal(line.targets[0])}, {_source(line.sources[0])}{default})"]
    elif kind == "one":
        call = f"{line.transform}({_source(line.sources[0])}{_kwargs(line.params)})"
        statements = [f"put(out, {py_literal(line.targets[0])}, {call}{default})"]
    elif kind == "split":
        call = f"split({_source(line.sources[0])}, parts={len(line.targets)}{_kwargs(line.params)})"
        statements = [f"parts = {call}"] + [
            f"put(out, {py_literal(target)}, parts[{i}]{default})" for i, target in enumerate(line.targets)
        ]
    elif kind == "concat":
        values = ", ".join(_source(s) for s in line.sources)
        call = f"concat([{values}]{_kwargs(line.params)})"
        statements = [f"put(out, {py_literal(line.targets[0])}, {call}{default})"]
    elif kind == "case":
        # Rendered as a plain if/elif/else chain: the clearest form for a reader.
        target = py_literal(line.targets[0])
        statements = []
        for i, rule in enumerate(line.params["rules"]):
            when, then = rule["when"], rule["then"]
            keyword = "if" if i == 0 else "elif"
            test = (f"check(record, {py_literal(when['field'])}, {py_literal(when['op'])}, "
                    f"{py_literal(when.get('value'))})")
            value = _source(then["field"]) if then.get("field") is not None else py_literal(then.get("value"))
            statements += [f"{keyword} {test}:", f"    put(out, {target}, {value}{default})"]
        if line.default is not None:
            statements += ["else:", f"    put(out, {target}, None{default})"]
    else:  # constant
        call = f"constant({_kwargs(line.params).lstrip(', ')})"
        statements = [f"put(out, {py_literal(line.targets[0])}, {call}{default})"]

    condition = None
    if line.condition:
        c = line.condition
        condition = f"check(record, {py_literal(c.field)}, {py_literal(c.op)}, {py_literal(c.value)})"

    arrow = f"{', '.join(line.sources) or '(constant)'} -> {', '.join(line.targets)}"
    flag = "  [from memory]" if line.from_memory else ""
    return {
        "comment": comment_text(f"{arrow}  ({line.transform}, confidence {line.confidence:.2f}){flag}"),
        "condition": condition,
        "statements": statements,
    }


# -- whole files -------------------------------------------------------------------------


def _environment(template_dir: Path | None) -> Environment:
    loaders = [FileSystemLoader(str(template_dir))] if template_dir else []
    loaders.append(FileSystemLoader(str(DEFAULT_TEMPLATE_DIR)))
    env = Environment(
        loader=ChoiceLoader(loaders),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        autoescape=False,  # we are generating Python, not HTML
    )
    env.filters["py"] = py_literal
    env.filters["pyblock"] = py_block
    env.filters["comment"] = comment_text
    return env


def generate(
    mapping: MappingSet,
    source: SystemSpec,
    target: SystemSpec,
    *,
    name: str = "",
    template_dir: Path | None = None,
) -> GeneratedCode:
    report = validate_mapping(mapping, source, target)
    if not report.ok:
        raise CodegenError("mapping has errors: " + "; ".join(i.message for i in report.errors))

    source_entity = source.entity(mapping.source_entity)
    target_entity = target.entity(mapping.target_entity)
    sample = sample_record(source_entity)
    try:
        # The in-process engine is the oracle the generated tests are checked against.
        expected = transform_record(mapping, sample)
    except MappingError as exc:
        raise CodegenError(f"the mapping fails on the sample record: {exc}") from exc

    unconditional_targets = {t for line in mapping.mappings if not line.condition for t in line.targets}
    context = {
        "name": name or f"{source.name} {mapping.source_entity} to {target.name} {mapping.target_entity}",
        "source": source,
        "target": target,
        "mapping": mapping,
        "source_endpoint": _endpoint(mapping.source_endpoint),
        "target_endpoint": _endpoint(mapping.target_endpoint),
        "filters": [
            f"check(record, {py_literal(f.field)}, {py_literal(f.op)}, {py_literal(f.value)})"
            for f in mapping.filters
        ],
        "steps": [render_line(line) for line in mapping.mappings],
        "runtime": RUNTIME_SOURCE.read_text(encoding="utf-8"),
        "sample": sample,
        "expected": expected,
        "required_targets": [
            f.path for f in target_entity.fields if f.required and f.path in unconditional_targets
        ],
    }

    env = _environment(template_dir)
    code = GeneratedCode(
        connector=_render(env, CONNECTOR_TEMPLATE, context),
        tests=_render(env, TESTS_TEMPLATE, context),
    )
    return code


def _endpoint(ref) -> list[str] | None:
    return [ref.method.upper(), ref.path] if ref else None


def _render(env: Environment, template_name: str, context: dict[str, Any]) -> str:
    try:
        text = env.get_template(template_name).render(**context)
    except TemplateError as exc:
        raise CodegenError(f"template {template_name} failed: {exc}") from exc
    try:
        ast.parse(text)  # parse only, never execute
    except SyntaxError as exc:
        raise CodegenError(f"template {template_name} produced invalid Python at line {exc.lineno}: {exc.msg}") from exc
    return text
