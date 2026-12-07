"""Test helpers: import a skill script as a module, and a scripted LLM that needs no network."""
from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Sequence
from types import ModuleType

from incidentpilot.llm import StopReason, ToolCall, ToolResult, ToolSpec, Turn
from incidentpilot.settings import DEFAULT_SKILLS_DIR


def load_script(skill: str, script: str) -> ModuleType:
    path = DEFAULT_SKILLS_DIR / skill / "scripts" / script
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module



def call(tool: str, call_id: str | None = None, /, **arguments) -> ToolCall:
    return ToolCall(call_id or f"call_{tool}", tool, arguments)


def tool_turn(*calls: ToolCall) -> Turn:
    return Turn("", list(calls), StopReason.TOOL_USE, input_tokens=100, output_tokens=20)


def text_turn(text: str = "done", stop: StopReason = StopReason.END) -> Turn:
    return Turn(text, [], stop, input_tokens=100, output_tokens=20)


def rca_args(commit_id: str | None = None, **overrides) -> dict:
    args = {"summary": "Checkout fails for orders without a discount code.",
            "root_cause": "applyDiscount dereferences a null discount code.",
            "root_cause_file": "src/main/java/com/demo/orders/DiscountService.java",
            "evidence": ["NullPointerException in DiscountService.applyDiscount"], "confidence": 0.8,
            "suggested_fix": "Return the total unchanged when the code is null.", "suggested_patch": "",
            "tests_to_add": ["order without discount code"],
            "suspect_commits": [{"commit_id": commit_id, "reason": "removed the null check", "score": 0.9}]
            if commit_id else []}
    return args | overrides


class ScriptedSession:
    def __init__(self, llm: ScriptedLLM):
        self.llm = llm

    def send(self, tools: Sequence[ToolSpec]) -> Turn:
        self.llm.offered.append([t.name for t in tools])
        step = self.llm.script.pop(0)
        return step(self.llm) if callable(step) else step

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        self.llm.results.append(list(results))

    def add_user_message(self, text: str) -> None:
        self.llm.user_messages.append(text)


class ScriptedLLM:
    """Replays a fixed list of turns (or callables producing turns) and records what the agent sent back."""
    provider = "fake"
    model = "scripted"

    def __init__(self, script: list[Turn | Callable[[ScriptedLLM], Turn]]):
        self.script = list(script)
        self.offered: list[list[str]] = []
        self.results: list[list[ToolResult]] = []
        self.user_messages: list[str] = []
        self.system = ""
        self.brief = ""

    def start(self, system: str, user_message: str) -> ScriptedSession:
        self.system, self.brief = system, user_message
        return ScriptedSession(self)
