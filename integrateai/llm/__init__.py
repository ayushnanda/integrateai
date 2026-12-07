from integrateai.config import Settings
from integrateai.llm.base import LLMClient, LLMError, LLMResponse


def build_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "anthropic":
        from integrateai.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(model=settings.llm_model)
    # OpenAI is listed as optional in the spec and not implemented yet; fail clearly.
    raise LLMError(f"LLM provider {settings.llm_provider!r} is not implemented yet; use LLM_PROVIDER=anthropic")


__all__ = ["LLMClient", "LLMError", "LLMResponse", "build_llm"]
