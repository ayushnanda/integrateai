"""Anthropic LLM provider via the official SDK, with structured (JSON-schema) output."""

from __future__ import annotations

from typing import Any

import anthropic

from integrateai.llm.base import LLMError, LLMResponse

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    def __init__(self, model: str, effort: str = "high", client: anthropic.Anthropic | None = None):
        self.model = model
        self.effort = effort
        self._client = client

    def _get_client(self) -> anthropic.Anthropic:
        # Built lazily: credentials come from ANTHROPIC_API_KEY or an `ant auth login`
        # profile, and are only needed once someone actually asks for a refinement.
        if self._client is None:
            try:
                self._client = anthropic.Anthropic()
            except anthropic.AnthropicError as exc:
                raise LLMError(f"cannot create Anthropic client: {exc}") from exc
        return self._client

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> LLMResponse:
        client = self._get_client()
        try:
            response = client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": schema},
                },
                # If the model declines, the API retries on a suitable fallback model.
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as exc:
            raise LLMError("Anthropic credentials missing or invalid: set ANTHROPIC_API_KEY or run `ant auth login`") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic rate limit reached; try again shortly") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("cannot reach the Anthropic API (network error)") from exc

        if response.stop_reason == "refusal":
            raise LLMError("the model declined this request")
        if response.stop_reason == "max_tokens":
            raise LLMError("the model's answer was cut off (too long)")
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise LLMError("the model returned no text")
        return LLMResponse(
            text=text,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
