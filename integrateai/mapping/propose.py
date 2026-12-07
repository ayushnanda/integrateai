"""The agent's core job: read two APIs and write the first mapping.

1. Narrow the candidates deterministically: records are *read* from the source
   (entities returned by GET endpoints) and *written* to the target (request bodies
   of POST/PUT/PATCH endpoints). The reviewer can pin the entities instead.
2. One LLM call picks the entity pair and writes every line, with a confidence and
   a reason per line (structured JSON, validated against both specs, retried once).
3. Missing endpoints are filled in deterministically from the chosen entities.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from integrateai.llm import LLMClient
from integrateai.mapping.models import EndpointRef, MappingSet
from integrateai.mapping.validate import validate_mapping
from integrateai.review.prompts import describe_entity, describe_transforms
from integrateai.specs import Entity, SystemSpec

MAX_ATTEMPTS = 2

PROPOSE_SYSTEM = """\
You are a forward-deployed integration engineer. Given two API descriptions, you design \
the field mapping that moves records from the source system into the target system.

How to map:
- Map by meaning, not only by name: email_address → email, phone → mobile, created → signup_date.
- Use transforms where the shapes differ: split one field into several (full name → first and \
last name), concat several into one, date_format between date styles, map_values or case \
rules where values must be translated, conversions where types differ.
- Leave a field unmapped when nothing on the other side means the same thing. Never invent \
field paths: use only the paths listed.
- A required target field with no source counterpart: use a constant only when one value is \
clearly right for every record (e.g. a default plan); otherwise leave it unmapped and say so \
in your notes.
- Add record filters only when the data clearly calls for them.
- confidence per line: 0.9-1.0 same meaning and format; 0.7-0.9 very likely; below 0.7 a \
plausible guess the reviewer must check. Give each line a one-sentence rationale.

Return `mapping_json` as the complete mapping, serialized as a JSON string."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "mapping_json": {"type": "string", "description": "The complete mapping as a JSON string"},
        "notes": {"type": "string", "description": "Short notes for the reviewer: choices, gaps, open questions"},
    },
    "required": ["mapping_json", "notes"],
    "additionalProperties": False,
}


class ProposeAnswer(BaseModel):
    mapping_json: str
    notes: str


class ProposeError(ValueError):
    def __init__(self, message: str, tokens: int = 0):
        super().__init__(message)
        self.tokens = tokens


@dataclass(frozen=True)
class ProposeResult:
    mapping: MappingSet
    notes: str
    tokens: int
    attempts: int


def source_candidates(system: SystemSpec) -> list[Entity]:
    """Entities records can be read from (GET responses; list endpoints first)."""
    names = [e.response_entity for e in sorted(system.endpoints, key=lambda e: not e.response_is_list)
             if e.method == "GET" and e.response_entity]
    return _entities(system, names)


def target_candidates(system: SystemSpec) -> list[Entity]:
    """Entities records can be written as (request bodies of POST/PUT/PATCH)."""
    names = [e.request_entity for e in system.endpoints
             if e.method in ("POST", "PUT", "PATCH") and e.request_entity]
    return _entities(system, names)


def _entities(system: SystemSpec, names: list[str]) -> list[Entity]:
    unique = list(dict.fromkeys(names)) or list(system.entities)  # no endpoints → every entity
    return [system.entities[n] for n in unique if n in system.entities]


def fill_endpoints(mapping: MappingSet, source: SystemSpec, target: SystemSpec) -> MappingSet:
    """Pick the read/write endpoints for the chosen entities when the model left them out."""
    updates = {}
    if mapping.source_endpoint is None:
        reads = sorted((e for e in source.endpoints if e.method == "GET" and e.response_entity == mapping.source_entity),
                       key=lambda e: (not e.response_is_list, "{" in e.path))
        if reads:
            updates["source_endpoint"] = EndpointRef(method="GET", path=reads[0].path)
    if mapping.target_endpoint is None:
        writes = sorted((e for e in target.endpoints if e.request_entity == mapping.target_entity
                         and e.method in ("POST", "PUT", "PATCH")), key=lambda e: e.method != "POST")
        if writes:
            updates["target_endpoint"] = EndpointRef(method=writes[0].method, path=writes[0].path)
    return mapping.model_copy(update=updates) if updates else mapping


def _endpoint_lines(system: SystemSpec) -> str:
    lines = []
    for e in system.endpoints:
        reads = f" returns {'list of ' if e.response_is_list else ''}{e.response_entity}" if e.response_entity else ""
        writes = f" accepts {e.request_entity}" if e.request_entity else ""
        lines.append(f"- {e.method} {e.path}{writes}{reads}" + (f" - {e.summary}" if e.summary else ""))
    return "\n".join(lines) or "(none)"


def build_propose_prompt(source: SystemSpec, target: SystemSpec, sources: list[Entity], targets: list[Entity],
                         instructions: str = "") -> str:
    def block(entities):
        return "\n\n".join(f"<entity name={json.dumps(e.name)}>\n{describe_entity(e)}\n</entity>" for e in entities)

    example = {
        "source_entity": "<one source entity>", "target_entity": "<one target entity>",
        "source_endpoint": {"method": "GET", "path": "<path>"}, "target_endpoint": {"method": "POST", "path": "<path>"},
        "filters": [],
        "mappings": [{"id": "l1", "sources": ["<source path>"], "targets": ["<target path>"], "transform": "copy",
                      "params": {}, "condition": None, "default": None, "confidence": 0.9, "rationale": "<why>"}],
    }
    extra = f"\n<reviewer_instructions>\n{instructions}\n</reviewer_instructions>\n" if instructions.strip() else ""
    return f"""\
<source_system name={json.dumps(source.name)} version={json.dumps(source.version)}>
{source.description}
Endpoints:
{_endpoint_lines(source)}

Entities records can be read as:
{block(sources)}
</source_system>

<target_system name={json.dumps(target.name)} version={json.dumps(target.version)}>
{target.description}
Endpoints:
{_endpoint_lines(target)}

Entities records can be written as:
{block(targets)}
</target_system>

<transforms>
{describe_transforms()}
</transforms>

<condition_operators>
equals, not_equals, in, not_in (value is a list), contains, gt, gte, lt, lte, empty and not_empty (no value).
A condition is {{"field": "<source path>", "op": "<operator>", "value": <value>}}.
</condition_operators>
{extra}
Choose the source entity to read and the target entity to write (one of each, from the lists \
above) and the endpoints, then write every mapping line. The mapping JSON has this shape:
{json.dumps(example, indent=2)}"""


def propose_mapping(
    llm: LLMClient,
    source: SystemSpec,
    target: SystemSpec,
    source_entity: str | None = None,
    target_entity: str | None = None,
    instructions: str = "",
    low_confidence_threshold: float = 0.7,
) -> ProposeResult:
    sources = [source.entities[source_entity]] if source_entity else source_candidates(source)
    targets = [target.entities[target_entity]] if target_entity else target_candidates(target)
    if not sources or not targets:
        raise ProposeError(f"no entities to map ({source.name}: {len(sources)}, {target.name}: {len(targets)})")

    prompt = build_propose_prompt(source, target, sources, targets, instructions)
    allowed = ({e.name for e in sources}, {e.name for e in targets})
    tokens, feedback, problems = 0, "", ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = llm.generate_json(PROPOSE_SYSTEM, prompt + feedback, ANSWER_SCHEMA)  # LLMError propagates
        tokens += response.tokens
        try:
            answer = ProposeAnswer.model_validate_json(response.text)
            mapping = MappingSet.model_validate_json(answer.mapping_json)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())[:1500]
        else:
            if mapping.source_entity not in allowed[0] or mapping.target_entity not in allowed[1]:
                problems = (f"source_entity must be one of {sorted(allowed[0])} and "
                            f"target_entity one of {sorted(allowed[1])}")
            else:
                mapping = fill_endpoints(mapping, source, target)
                mapping = mapping.model_copy(update={"mappings": [
                    line.model_copy(update={"from_memory": False}) for line in mapping.mappings]})
                report = validate_mapping(mapping, source, target, low_confidence_threshold)
                if report.ok:
                    return ProposeResult(mapping=mapping, notes=answer.notes, tokens=tokens, attempts=attempt)
                problems = "; ".join(issue.message for issue in report.errors)
        feedback = (f"\n\nYour previous answer was rejected because: {problems}\n"
                    "Return a corrected answer that fixes exactly these problems.")
    raise ProposeError(f"the model's mapping was invalid twice: {problems}", tokens)
