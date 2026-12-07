"""The one thing the app needs from an LLM: JSON matching a schema, plus token counts.

Keeping the interface this small means providers are easy to add and tests can
use a scripted fake instead of a real model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class LLMError(RuntimeError):
    """The model could not produce an answer (credentials, network, refusal, truncation)."""


@dataclass(frozen=True)
class LLMResponse:
    text: str  # JSON text conforming to the requested schema
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMClient(Protocol):
    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> LLMResponse: ...
