import json

import pytest
from conftest import FakeClaude, final, rca, tools

from incidentpilot.agent import IncidentAgent, InvestigationFailed
from incidentpilot.db_query import DbQuery
from incidentpilot.git_tools import GitTools


def make_agent(client, config, orders_db):
    return IncidentAgent(client, config, DbQuery(orders_db, config), GitTools(config))


def test_agent_uses_skills_then_returns_validated_rca(config, orders_db, incident, demo):
    bug = demo.built[0].bug_commit
    client = FakeClaude(
        tools(("analyze_logs", {})),
        tools(("find_commits", {"files": ["DiscountService.java"], "before": "2026-11-03T16:00:00Z"}),
              ("query_database", {"collection": "orders", "filter": {"discountCode": None, "status": "FAILED"}})),
        tools(("get_commit_diff", {"commit_id": bug[:10], "file": "DiscountService.java"})),
        final(rca(bug[:10])),
    )
    inv = make_agent(client, config, orders_db).investigate(incident)

    assert inv.rca.root_cause_file.endswith("DiscountService.java")
    assert inv.suspects[0].id == bug and inv.suspects[0].score == 0.95  # short id resolved via git
    assert [a["tool"] for a in inv.audit] == ["analyze_logs", "find_commits", "query_database", "get_commit_diff"]
    assert not any(a["error"] for a in inv.audit)
    assert inv.db_findings[0]["total_matches"] > 0
    assert inv.usage["llm_calls"] == 4 and inv.usage["input_tokens"] == 4000

    # What the model saw: real skill output, and both parallel results in one message.
    groups = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])
    assert groups[0]["exception_type"] == "java.lang.NullPointerException"
    assert len(client.requests[2]["messages"][-1]["content"]) == 2
    first = client.requests[0]
    assert first["output_config"]["format"]["type"] == "json_schema"
    assert first["tool_choice"] == {"type": "auto"}
    assert "fallbacks" not in first  # disabled in the test config


def test_tool_budget_is_enforced_in_code(config, orders_db, incident, demo):
    config.max_tool_calls = 3
    client = FakeClaude(tools(("analyze_logs", {}), ("search_logs", {"query": "NullPointer"})),
                        tools(("analyze_logs", {}), ("search_logs", {"query": "trim"})),  # 2nd call is over budget
                        final(rca(demo.built[0].bug_commit)))
    make_agent(client, config, orders_db).investigate(incident)

    over_budget = client.requests[2]["messages"][-1]["content"][1]
    assert over_budget["is_error"] and "budget" in over_budget["content"]
    assert client.requests[2]["tool_choice"] == {"type": "none"}


def test_tool_errors_are_reported_to_the_model_and_audited(config, orders_db, incident, demo):
    client = FakeClaude(tools(("query_database", {"collection": "orders", "filter": {"$where": "1"}}),
                              ("get_commit_diff", {"commit_id": "--help"}), ("rm_rf", {})),
                        final(rca(demo.built[0].bug_commit)))
    inv = make_agent(client, config, orders_db).investigate(incident)
    results = client.requests[1]["messages"][-1]["content"]
    assert all(r["is_error"] for r in results)
    assert "$where is not allowed" in results[0]["content"]
    assert [a["error"] for a in inv.audit] == [True, True, True]


def test_invalid_rca_is_retried_once(config, orders_db, incident, demo):
    client = FakeClaude(final("not json"), final(rca(demo.built[0].bug_commit)))
    inv = make_agent(client, config, orders_db).investigate(incident)
    assert inv.rca.confidence == 0.9
    assert "invalid" in client.requests[1]["messages"][-1]["content"]


@pytest.mark.parametrize("bad", [
    rca("deadbeefdeadbeef"),               # blames a commit that does not exist
    rca("abc", confidence=1.7),            # confidence out of range
    {"summary": "missing fields"},
])
def test_still_invalid_after_retry_fails_with_audit(config, orders_db, incident, bad):
    client = FakeClaude(tools(("analyze_logs", {})), final(bad))
    with pytest.raises(InvestigationFailed) as err:
        make_agent(client, config, orders_db).investigate(incident)
    assert len(client.requests) == 3  # tool turn, answer, one retry
    assert [a["tool"] for a in err.value.audit] == ["analyze_logs"]


def test_refusal_fails_cleanly(config, orders_db, incident):
    with pytest.raises(InvestigationFailed, match="declined"):
        make_agent(FakeClaude(final("", stop_reason="refusal")), config, orders_db).investigate(incident)


def test_fallbacks_enabled_by_default(config, orders_db, incident, demo):
    config.fallbacks = True
    client = FakeClaude(final(rca(demo.built[0].bug_commit)))
    make_agent(client, config, orders_db).investigate(incident)
    assert client.requests[0]["fallbacks"] == "default"
    assert client.requests[0]["betas"] == ["server-side-fallback-2026-07-01"]
