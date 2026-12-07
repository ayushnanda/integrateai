"""Provider-neutral types for a tool-calling chat. Each provider adapter keeps its own native message history."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema of the arguments


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    parse_error: str | None = None  # set when the provider returned arguments that are not valid JSON


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


class StopReason(StrEnum):
    TOOL_USE = "tool_use"
    END = "end"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"


@dataclass(frozen=True)
class Turn:
    """One model response."""
    text: str
    tool_calls: list[ToolCall]
    stop_reason: StopReason
    input_tokens: int = 0
    output_tokens: int = 0


class ChatSession(Protocol):
    def send(self, tools: Sequence[ToolSpec]) -> Turn:
        """Send the conversation so far, offering `tools`; record and return the model's turn."""

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        """Answer every tool call of the last turn (in one message, so parallel calls stay parallel)."""

    def add_user_message(self, text: str) -> None: ...


class LLMClient(Protocol):
    provider: str
    model: str

    def start(self, system: str, user_message: str) -> ChatSession: ...
