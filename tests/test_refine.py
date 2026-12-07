"""Refining a mapping from comments (LLM mocked) and the Anthropic provider wiring."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from integrateai.llm import LLMError
from integrateai.llm.anthropic_provider import AnthropicProvider
from integrateai.review import Comment, RefineError, refine_mapping
from integrateai.review.prompts import ANSWER_SCHEMA
from integrateai.specs import parse_openapi
from integrateai.store.models import utcnow
from tests.fixtures import FakeLLM, crm_to_billing_mapping, refine_answer


@pytest.fixture(scope="module")
def systems(crm_spec, billing_spec):
    return parse_openapi(crm_spec), parse_openapi(billing_spec)


def comment(text, line_id=None, cid="c1"):
    return Comment(id=cid, text=text, line_id=line_id, created_at=utcnow())


def revised_mapping():
    """What a model would return for 'make plan pro for US customers'."""
    mapping = crm_to_billing_mapping()
    mapping.mappings[4] = mapping.mappings[4].model_validate({
        "id": "plan", "targets": ["plan"], "transform": "case", "default": "basic", "confidence": 0.9,
        "params": {"rules": [{"when": {"field": "address.country", "op": "equals", "value": "US"},
                              "then": {"value": "pro"}}]},
    })
    return mapping


def test_refine_success(systems):
    llm = FakeLLM(refine_answer(revised_mapping(), changes=[("plan", "pro for US")],
                                replies=[("c1", True, "Done."), ("ghost", True, "ignored")]))

    result = refine_mapping(llm, crm_to_billing_mapping(), *systems, [comment("US customers get pro", "plan")])

    assert result.mapping.mappings[4].transform == "case"
    assert result.attempts == 1
    assert result.tokens == 200
    assert [r.comment_id for r in result.replies] == ["c1"]  # unknown comment ids dropped


def test_prompt_contains_fields_mapping_and_comments(systems):
    llm = FakeLLM(refine_answer(crm_to_billing_mapping()))
    refine_mapping(llm, crm_to_billing_mapping(), *systems, [comment("split names on comma", "name")])
    prompt = llm.prompts[0]
    assert "- full_name: string (required" in prompt
    assert "- signup_date: string/date (required)" in prompt
    assert '"comment_id": "c1"' in prompt and "split names on comma" in prompt
    assert '"on": "line name"' in prompt
    assert "- case [fields read by rules -> 1 target]" in prompt


def test_invalid_answer_is_retried_with_the_errors(systems):
    bad = crm_to_billing_mapping()
    bad_json = json.loads(bad.model_dump_json())
    bad_json["mappings"][0]["sources"] = ["fullname"]  # unknown field
    llm = FakeLLM(
        {"mapping_json": json.dumps(bad_json), "changes": [], "replies": []},
        refine_answer(crm_to_billing_mapping()),
    )

    result = refine_mapping(llm, crm_to_billing_mapping(), *systems, [comment("x")])

    assert result.attempts == 2
    assert "unknown source field 'fullname'" in llm.prompts[1]
    assert result.tokens == 400


def test_invalid_twice_raises_with_tokens(systems):
    llm = FakeLLM("not json", {"mapping_json": "{}", "changes": [], "replies": []})
    with pytest.raises(RefineError, match="invalid twice") as info:
        refine_mapping(llm, crm_to_billing_mapping(), *systems, [comment("x")])
    assert info.value.tokens == 400


def test_llm_errors_propagate(systems):
    with pytest.raises(LLMError):
        refine_mapping(FakeLLM(LLMError("down")), crm_to_billing_mapping(), *systems, [comment("x")])


# -- Anthropic provider (SDK client stubbed: no network) ----------------------------------------


class StubMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def stub_client(stop_reason="end_turn", text='{"ok": true}'):
    content = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)]
    response = SimpleNamespace(stop_reason=stop_reason, content=content,
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))
    messages = StubMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def test_provider_sends_schema_effort_and_fallbacks():
    client, messages = stub_client()
    provider = AnthropicProvider(model="claude-opus-5-5", client=client)

    result = provider.generate_json("sys", "prompt", ANSWER_SCHEMA)

    assert result.text == '{"ok": true}' and result.tokens == 15
    sent = messages.kwargs
    assert sent["model"] == "claude-opus-5-5"
    assert sent["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}}
    assert sent["fallbacks"] == "default"
    assert sent["messages"] == [{"role": "user", "content": "prompt"}]


@pytest.mark.parametrize("stop_reason, message", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_provider_stop_reasons(stop_reason, message):
    client, _ = stub_client(stop_reason=stop_reason)
    with pytest.raises(LLMError, match=message):
        AnthropicProvider(model="m", client=client).generate_json("s", "p", {})
