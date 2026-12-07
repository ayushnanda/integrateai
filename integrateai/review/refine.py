"""Ask the LLM to revise a mapping from reviewer comments; validate; retry once."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from integrateai.llm import LLMClient
from integrateai.mapping import MappingSet, validate_mapping
from integrateai.review.models import Comment
from integrateai.review.prompts import ANSWER_SCHEMA, REFINE_SYSTEM, build_refine_prompt
from integrateai.specs import SystemSpec

MAX_ATTEMPTS = 2  # first try + one retry with the validation errors (spec: "retry once")


class LineChange(BaseModel):
    line_id: str
    summary: str


class CommentReply(BaseModel):
    comment_id: str
    resolved: bool
    reply: str


class RefineAnswer(BaseModel):
    mapping_json: str
    changes: list[LineChange]
    replies: list[CommentReply]


class RefineError(ValueError):
    def __init__(self, message: str, tokens: int):
        super().__init__(message)
        self.tokens = tokens


@dataclass(frozen=True)
class RefineResult:
    mapping: MappingSet
    changes: list[LineChange]
    replies: list[CommentReply]
    tokens: int
    attempts: int


def refine_mapping(
    llm: LLMClient,
    mapping: MappingSet,
    source: SystemSpec,
    target: SystemSpec,
    comments: list[Comment],
    low_confidence_threshold: float = 0.7,
) -> RefineResult:
    prompt = build_refine_prompt(
        mapping,
        source.name, source.entity(mapping.source_entity),
        target.name, target.entity(mapping.target_entity),
        comments,
    )
    tokens = 0
    feedback = ""
    problems = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = llm.generate_json(REFINE_SYSTEM, prompt + feedback, ANSWER_SCHEMA)  # LLMError propagates
        tokens += response.tokens
        try:
            answer = RefineAnswer.model_validate_json(response.text)
            revised = MappingSet.model_validate_json(answer.mapping_json)
        except ValidationError as exc:
            problems = _short(exc)
        else:
            report = validate_mapping(revised, source, target, low_confidence_threshold)
            if report.ok:
                known = {c.id for c in comments}
                return RefineResult(
                    mapping=revised,
                    changes=answer.changes,
                    replies=[r for r in answer.replies if r.comment_id in known],
                    tokens=tokens,
                    attempts=attempt,
                )
            problems = "; ".join(issue.message for issue in report.errors)
        feedback = (
            f"\n\nYour previous answer was rejected because: {problems}\n"
            "Return a corrected answer that fixes exactly these problems."
        )
    raise RefineError(f"the model's revision was invalid twice: {problems}", tokens)


def _short(exc: ValidationError, limit: int = 1500) -> str:
    text = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
    return text[:limit]
