"""OpenAI, or any OpenAI-compatible server (Azure OpenAI, Ollama, vLLM, Groq...), via Chat Completions.

Credentials and endpoint are read by the SDK: OPENAI_API_KEY and, for compatible servers, OPENAI_BASE_URL."""
from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import openai

from ..errors import LLMError
from .base import StopReason, ToolCall, ToolResult, ToolSpec, Turn

_STOP_REASONS = {"tool_calls": StopReason.TOOL_USE, "length": StopReason.MAX_TOKENS,
                 "content_filter": StopReason.REFUSAL}


class OpenAIClient:
    provider = "openai"

    def __init__(self, model: str, client: Any = None):
        self.model = model
        self._client = client if client is not None else openai.OpenAI()

    def start(self, system: str, user_message: str) -> OpenAISession:
        return OpenAISession(self, system, user_message)


class OpenAISession:
    def __init__(self, owner: OpenAIClient, system: str, user_message: str):
        self._owner = owner
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system},
                                               {"role": "user", "content": user_message}]

    def send(self, tools: Sequence[ToolSpec]) -> Turn:
        try:
            response = self._owner._client.chat.completions.create(
                model=self._owner.model,
                messages=self.messages,
                tools=[{"type": "function",
                        "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                       for t in tools],
                tool_choice="auto",
            )
        except openai.APIStatusError as exc:
            raise LLMError(f"OpenAI API error {exc.status_code}: {exc.message}") from exc
        except openai.APIConnectionError as exc:
            raise LLMError(f"cannot reach the OpenAI API: {exc}") from exc

        choice = response.choices[0]
        message = choice.message
        raw_calls = [c for c in (message.tool_calls or []) if getattr(c, "function", None) is not None]
        assistant: dict[str, Any] = {"role": "assistant", "content": message.content}
        if raw_calls:
            assistant["tool_calls"] = [{"id": c.id, "type": "function",
                                        "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                       for c in raw_calls]
        self.messages.append(assistant)

        usage = response.usage
        stop = StopReason.REFUSAL if getattr(message, "refusal", None) else _STOP_REASONS.get(choice.finish_reason,
                                                                                             StopReason.END)
        return Turn(text=message.content or "", tool_calls=[_tool_call(c) for c in raw_calls], stop_reason=stop,
                    input_tokens=usage.prompt_tokens if usage else 0,
                    output_tokens=usage.completion_tokens if usage else 0)

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        for r in results:
            self.messages.append({"role": "tool", "tool_call_id": r.call_id,
                                  "content": f"ERROR: {r.content}" if r.is_error else r.content})

    def add_user_message(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


def _tool_call(call: Any) -> ToolCall:
    try:
        arguments = json.loads(call.function.arguments or "{}")
    except json.JSONDecodeError as exc:
        return ToolCall(call.id, call.function.name, {}, parse_error=f"arguments are not valid JSON: {exc}")
    if not isinstance(arguments, dict):
        return ToolCall(call.id, call.function.name, {}, parse_error="arguments must be a JSON object")
    return ToolCall(call.id, call.function.name, arguments)
