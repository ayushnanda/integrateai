"""Both provider adapters against fake SDK clients: request shape, response mapping, tool results, errors."""
from types import SimpleNamespace as NS

import anthropic
import httpx
import openai
import pytest

from incidentpilot.errors import LLMError
from incidentpilot.llm import StopReason, ToolResult, ToolSpec, create_llm
from incidentpilot.llm.anthropic_provider import FALLBACK_BETA, AnthropicClient
from incidentpilot.llm.openai_provider import OpenAIClient
from incidentpilot.settings import Settings

TOOLS = [ToolSpec("find_commits", "find", {"type": "object", "properties": {}})]
REQUEST = httpx.Request("POST", "https://example.invalid")


class Recorder:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def anthropic_response(*blocks, stop="tool_use"):
    return NS(content=list(blocks), stop_reason=stop,
              usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=90, cache_creation_input_tokens=0))


def test_anthropic_request_and_response():
    recorder = Recorder(anthropic_response(NS(type="text", text="Looking."),
                                           NS(type="tool_use", id="tu_1", name="find_commits", input={"files": ["A"]})))
    client = AnthropicClient("claude-opus-5-5", client=NS(beta=NS(messages=recorder)))
    session = client.start("system", "brief")
    turn = session.send(TOOLS)

    sent = recorder.calls[0]
    assert sent["model"] == "claude-opus-5-5" and sent["system"] == "system"
    assert sent["tools"][0]["input_schema"] == TOOLS[0].parameters
    assert sent["output_config"] == {"effort": "high"} and sent["betas"] == [FALLBACK_BETA]
    assert sent["cache_control"] == {"type": "ephemeral"}
    assert turn.text == "Looking." and turn.stop_reason is StopReason.TOOL_USE
    assert turn.tool_calls[0].arguments == {"files": ["A"]} and turn.input_tokens == 100

    session.add_tool_results([ToolResult("tu_1", "ok"), ToolResult("tu_2", "bad", is_error=True)])
    last = session.messages[-1]
    assert last["role"] == "user" and [b["tool_use_id"] for b in last["content"]] == ["tu_1", "tu_2"]
    assert "is_error" not in last["content"][0] and last["content"][1]["is_error"] is True


def test_anthropic_options_can_be_disabled_and_refusal_maps():
    recorder = Recorder(anthropic_response(stop="refusal"))
    client = AnthropicClient("m", effort=None, fallbacks=False, client=NS(beta=NS(messages=recorder)))
    turn = client.start("s", "u").send(TOOLS)
    assert "output_config" not in recorder.calls[0] and "betas" not in recorder.calls[0]
    assert turn.stop_reason is StopReason.REFUSAL


def test_anthropic_api_errors_become_llm_error():
    error = anthropic.APIConnectionError(request=REQUEST)
    client = AnthropicClient("m", client=NS(beta=NS(messages=Recorder(error=error))))
    with pytest.raises(LLMError, match="cannot reach"):
        client.start("s", "u").send(TOOLS)


def openai_response(content=None, tool_calls=None, finish="tool_calls", refusal=None):
    message = NS(content=content, tool_calls=tool_calls, refusal=refusal)
    return NS(choices=[NS(message=message, finish_reason=finish)], usage=NS(prompt_tokens=50, completion_tokens=7))


def openai_call(call_id, name, arguments):
    return NS(id=call_id, type="function", function=NS(name=name, arguments=arguments))


def test_openai_request_and_response():
    recorder = Recorder(openai_response(tool_calls=[openai_call("c1", "find_commits", '{"files": ["A"]}'),
                                                    openai_call("c2", "find_commits", "{not json")]))
    client = OpenAIClient("my-model", client=NS(chat=NS(completions=recorder)))
    session = client.start("system", "brief")
    turn = session.send(TOOLS)

    sent = recorder.calls[0]
    assert sent["model"] == "my-model" and sent["messages"][0] == {"role": "system", "content": "system"}
    assert sent["tools"][0] == {"type": "function", "function": {"name": "find_commits", "description": "find",
                                                                 "parameters": TOOLS[0].parameters}}
    assert turn.tool_calls[0].arguments == {"files": ["A"]} and turn.tool_calls[1].parse_error
    assert (turn.input_tokens, turn.output_tokens) == (50, 7)
    assert session.messages[-1]["tool_calls"][1]["function"]["arguments"] == "{not json"

    session.add_tool_results([ToolResult("c1", "ok"), ToolResult("c2", "bad", is_error=True)])
    assert session.messages[-2:] == [{"role": "tool", "tool_call_id": "c1", "content": "ok"},
                                     {"role": "tool", "tool_call_id": "c2", "content": "ERROR: bad"}]


@pytest.mark.parametrize(("response", "stop"), [
    (openai_response("done", finish="stop"), StopReason.END),
    (openai_response("cut", finish="length"), StopReason.MAX_TOKENS),
    (openai_response(None, finish="stop", refusal="no"), StopReason.REFUSAL),
])
def test_openai_stop_reasons(response, stop):
    client = OpenAIClient("m", client=NS(chat=NS(completions=Recorder(response))))
    assert client.start("s", "u").send(TOOLS).stop_reason is stop


def test_openai_api_errors_become_llm_error():
    error = openai.APIStatusError("rate limited", response=httpx.Response(429, request=REQUEST), body=None)
    client = OpenAIClient("m", client=NS(chat=NS(completions=Recorder(error=error))))
    with pytest.raises(LLMError, match="429"):
        client.start("s", "u").send(TOOLS)


def test_create_llm_picks_provider(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert create_llm(Settings.from_env({})).provider == "anthropic"
    llm = create_llm(Settings.from_env({"LLM_PROVIDER": "openai", "LLM_MODEL": "m"}))
    assert (llm.provider, llm.model) == ("openai", "m")
