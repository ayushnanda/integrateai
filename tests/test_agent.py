import pytest

from incidentpilot.agent import SUBMIT_RCA, IncidentAgent, IncidentContext
from incidentpilot.errors import InvestigationError
from incidentpilot.llm import StopReason, ToolCall
from incidentpilot.services import DatabaseConfig
from tests.conftest import ScriptedLLM, call, rca_args, text_turn, tool_turn


@pytest.fixture
def context(demo_repo, demo, demo_log):
    return IncidentContext(title="Checkout failing", service="demo-orders-service", log_file=demo_log, repo=demo_repo,
                           window_start=demo.window_from, window_end=demo.window_to)


def investigate(skills, context, script, max_tool_calls=10):
    llm = ScriptedLLM(script)
    return llm, IncidentAgent(llm, skills, max_tool_calls=max_tool_calls).investigate(context)


def test_full_investigation_with_real_skills_and_git(skills, context, demo):
    started = (demo.window_from.replace(minute=59)).isoformat()
    llm, result = investigate(skills, context, [
        tool_turn(call("load_skill", name="log-analyzer")),
        tool_turn(call("run_skill_script", skill="log-analyzer", script="analyze_logs.py", args=["analyze", "--top", "1"])),
        tool_turn(call("find_commits", files=["DiscountService.java"], before=started)),
        tool_turn(call("get_commit_diff", commit_id=demo.bug_commit, file="DiscountService.java")),
        tool_turn(call(SUBMIT_RCA, **rca_args(demo.bug_commit[:12]))),
    ])
    assert result.suspects[0].id == demo.bug_commit and result.suspects[0].score == 0.9
    assert [a.tool for a in result.audit_trail] == ["load_skill", "run_skill_script", "find_commits",
                                                    "get_commit_diff", SUBMIT_RCA]
    assert not any(a.is_error for a in result.audit_trail)
    outputs = [r[0].content for r in llm.results]
    assert "log-analyzer" in llm.system and "db-query" in llm.system
    assert "NullPointerException" in outputs[1] and demo.bug_commit in outputs[2] and "diff --git" in outputs[3]
    assert (result.usage.llm_calls, result.usage.tool_calls, result.usage.input_tokens) == (5, 4, 500)
    assert (result.provider, result.model) == ("fake", "scripted")


def test_budget_limits_tools_then_offers_only_submit(skills, context):
    llm, result = investigate(skills, context, [
        tool_turn(call("load_skill", "a", name="log-analyzer"), call("load_skill", "b", name="db-query")),
        tool_turn(call(SUBMIT_RCA, **rca_args())),
    ], max_tool_calls=1)
    assert llm.results[0][1].is_error and "budget" in llm.results[0][1].content
    assert llm.offered[1] == [SUBMIT_RCA]
    assert result.usage.tool_calls == 1


def test_nudges_once_then_fails(skills, context):
    llm, result = investigate(skills, context, [text_turn(), tool_turn(call(SUBMIT_RCA, **rca_args()))])
    assert len(llm.user_messages) == 1 and result.rca.confidence == 0.8
    with pytest.raises(InvestigationError, match="without submitting"):
        investigate(skills, context, [text_turn(), text_turn()])


def test_invalid_rca_gets_one_retry(skills, context):
    llm, result = investigate(skills, context, [
        tool_turn(call(SUBMIT_RCA, **rca_args("deadbeef12"))),  # blames a commit that does not exist
        tool_turn(call(SUBMIT_RCA, **rca_args())),
    ])
    assert llm.results[0][0].is_error and "deadbeef12" in llm.results[0][0].content
    assert result.suspects == []
    with pytest.raises(InvestigationError, match="invalid twice") as info:
        investigate(skills, context, [tool_turn(call(SUBMIT_RCA, **rca_args(confidence=2))),
                                      tool_turn(call(SUBMIT_RCA, summary=""))])
    assert [a.is_error for a in info.value.audit_trail] == [True, True]


@pytest.mark.parametrize(("turn", "message"), [
    (text_turn("", StopReason.REFUSAL), "declined"), (text_turn("", StopReason.MAX_TOKENS), "LLM_MAX_TOKENS"),
])
def test_refusal_and_truncation(skills, context, turn, message):
    with pytest.raises(InvestigationError, match=message):
        investigate(skills, context, [turn])


def test_tool_errors_are_returned_to_the_model(skills, context):
    llm, _ = investigate(skills, context, [
        tool_turn(call("run_skill_script", "1", skill="log-analyzer", script="rm.py", args=[]),
                  call("find_commits", "2", files=[], before="2026-11-03"),
                  call("get_commit_diff", "3", commit_id="--all"),
                  call("delete_branch", "4"),
                  ToolCall("5", "load_skill", {}, parse_error="arguments are not valid JSON")),
        tool_turn(call(SUBMIT_RCA, **rca_args())),
    ])
    assert all(r.is_error for r in llm.results[0])
    assert "unknown tool" in llm.results[0][3].content


def test_database_context_reaches_skills_only_when_configured(context):
    assert "INCIDENTPILOT_MONGO_URI" not in context.skill_env()
    db = DatabaseConfig(uri_env="X", name="orders", allowed_collections=("orders",))
    env = IncidentContext(**{**context.__dict__, "database": db, "database_uri": "mongodb://h"}).skill_env()
    assert env["INCIDENTPILOT_MONGO_URI"] == "mongodb://h" and env["INCIDENTPILOT_ALLOWED_COLLECTIONS"] == "orders"
    assert "mongodb://h" not in repr(IncidentContext(**{**context.__dict__, "database_uri": "mongodb://h"}))
