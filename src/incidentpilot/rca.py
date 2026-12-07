"""The root cause analysis the agent must submit, as a validated model and as the tool's JSON Schema."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SuspectCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commit_id: str = Field(pattern=r"^[0-9a-fA-F]{7,40}$")
    reason: str = Field(min_length=1)
    score: float = Field(ge=0, le=1)


class Rca(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    root_cause: str = Field(min_length=1)
    root_cause_file: str = ""
    evidence: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    suggested_fix: str = Field(min_length=1)
    suggested_patch: str = ""
    tests_to_add: list[str] = []
    suspect_commits: list[SuspectCommit] = Field(default_factory=list, max_length=5)


def _strings(description: str) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description}


# Hand-written (rather than generated) so that it stays portable across providers' tool-schema dialects.
RCA_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "Two or three sentences: what broke, for whom, since when."},
        "root_cause": {"type": "string", "description": "The defect and why it causes the error."},
        "root_cause_file": {"type": "string", "description": "Repository path of the file containing the defect."},
        "evidence": _strings("Concrete observations: log lines, diff hunks, query results with numbers."),
        "confidence": {"type": "number", "description": "0-1. Lower it if you never saw the diff that "
                                                         "introduced the defect."},
        "suggested_fix": {"type": "string", "description": "What to change, in words."},
        "suggested_patch": {"type": "string", "description": "Unified diff of the fix, or an empty string."},
        "tests_to_add": _strings("Tests that would have caught this."),
        "suspect_commits": {
            "type": "array", "description": "Up to 5 commits, most likely culprit first, ids as the tools returned them.",
            "items": {"type": "object", "properties": {
                "commit_id": {"type": "string"},
                "reason": {"type": "string", "description": "One sentence: why this commit."},
                "score": {"type": "number", "description": "0-1 likelihood."}},
                "required": ["commit_id", "reason", "score"], "additionalProperties": False}},
    },
    "required": ["summary", "root_cause", "root_cause_file", "evidence", "confidence", "suggested_fix",
                 "suggested_patch", "tests_to_add", "suspect_commits"],
    "additionalProperties": False,
}
