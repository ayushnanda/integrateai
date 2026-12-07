"""Claude via the official Anthropic SDK (Messages API)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anthropic

from ..errors import LLMError
from .base import StopReason, ToolCall, ToolResult, ToolSpec, Turn

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_STOP_REASONS = {"tool_use": StopReason.TOOL_USE, "max_tokens": StopReason.MAX_TOKENS, "refusal": StopReason.REFUSAL}


class AnthropicClient:
    provider = "anthropic"

    def __init__(self, model: str, max_tokens: int = 16000, effort: str | None = "high", fallbacks: bool = True,
                 client: Any = None):
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.fallbacks = fallbacks
        # Credentials: ANTHROPIC_API_KEY, or a profile from `ant auth login`.
        self._client = client if client is not None else anthropic.Anthropic()

    def start(self, system: str, user_message: str) -> AnthropicSession:
        return AnthropicSession(self, system, user_message)


class AnthropicSession:
    def __init__(self, owner: AnthropicClient, system: str, user_message: str):
        self._owner = owner
        self._system = system
        self.messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]

    def send(self, tools: Sequence[ToolSpec]) -> Turn:
        o = self._owner
        params: dict[str, Any] = {
            "model": o.model,
            "max_tokens": o.max_tokens,
            "system": self._system,
            "messages": self.messages,
            "tools": [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools],
            "cache_control": {"type": "ephemeral"},  # caches the growing conversation across agent turns
        }
        if o.effort:
            params["output_config"] = {"effort": o.effort}
        if o.fallbacks:
            params |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        try:
            response = o._client.beta.messages.create(**params)
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"cannot reach the Anthropic API: {exc}") from exc

        # Append the full content (thinking, tool_use, fallback blocks...) unchanged, as the API requires.
        self.messages.append({"role": "assistant", "content": response.content})
        usage = response.usage
        return Turn(
            text="".join(b.text for b in response.content if b.type == "text"),
            tool_calls=[ToolCall(b.id, b.name, b.input if isinstance(b.input, dict) else {})
                        for b in response.content if b.type == "tool_use"],
            stop_reason=_STOP_REASONS.get(response.stop_reason, StopReason.END),
            input_tokens=usage.input_tokens + (getattr(usage, "cache_read_input_tokens", 0) or 0)
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0),
            output_tokens=usage.output_tokens,
        )

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content} | ({"is_error": True} if r.is_error else {})
            for r in results]})

    def add_user_message(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})
