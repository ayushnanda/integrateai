"""LLM providers behind one interface. Pick one with LLM_PROVIDER."""
from __future__ import annotations

from ..settings import Settings
from .base import ChatSession, LLMClient, StopReason, ToolCall, ToolResult, ToolSpec, Turn

__all__ = ["ChatSession", "LLMClient", "StopReason", "ToolCall", "ToolResult", "ToolSpec", "Turn", "create_llm"]


def create_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "anthropic":
        from .anthropic_provider import AnthropicClient
        return AnthropicClient(settings.llm_model, settings.llm_max_tokens, settings.llm_effort,
                               settings.anthropic_fallbacks)
    from .openai_provider import OpenAIClient
    return OpenAIClient(settings.llm_model)
