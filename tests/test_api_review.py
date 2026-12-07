"""The full review loop over HTTP, with a scripted fake LLM."""

from __future__ import annotations

import pytest

from integrateai.llm import LLMError
from integrateai.mapping import MappingSet
from tests.fixtures import FakeLLM, crm_to_billing_mapping, refine_answer
from tests.test_refine import revised_mapping


@pytest.fixture
def llm():
    return FakeLLM()  # each test queues the answers it needs


@pytest.fixture
def iid(client, crm_spec, billing_spec):
    created = client.post("/api/integrations", json={
        "name": "CRM → Billing", "source_spec": crm_spec, "target_spec": billing_spec,
    }).json()
    client.put(f"/api/integrations/{created['id']}/mapping", json=crm_to_billing_mapping().model_dump(mode="json"))
    return created["id"]


def url(iid, path=""):
    return f"/api/integrations/{iid}{path}"


def add_comment(client, iid, text, line_id=None, scope="mapping"):
    response = client.post(url(iid, "/comments"), json={"text": text, "line_id": line_id, "scope": scope})
    assert response.status_code == 201, response.text
    return response.json()


# -- comments ------------------------------------------------------------------------------------


def test_overall_and_line_comments(client, iid):
    overall = add_comment(client, iid, "Looks mostly right")
    line = add_comment(client, iid, "US customers should get pro", line_id="plan")

    listed = client.get(url(iid, "/comments")).json()
    assert [c["id"] for c in listed] == [overall["id"], line["id"]]
    assert line["line_id"] == "plan" and overall["line_id"] is None
    assert all(c["status"] == "open" for c in listed)


def test_comment_validation(client, iid):
    assert client.post(url(iid, "/comments"), json={"text": "x", "line_id": "nope"}).status_code == 422
    assert client.post(url(iid, "/comments"), json={"text": "   "}).status_code == 422
    # no code yet → cannot comment on code
    assert client.post(url(iid, "/comments"), json={"text": "x", "scope": "code"}).status_code == 409


def test_resolve_comment_by_hand(client, iid):
    cid = add_comment(client, iid, "fine")["id"]
    assert client.patch(url(iid, f"/comments/{cid}"), json={"status": "resolved"}).json()["status"] == "resolved"
    assert client.get(url(iid, "/comments?status=open")).json() == []


# -- refine --------------------------------------------------------------------------------------


def test_refine_applies_changes_and_replies(client, iid, llm):
    cid = add_comment(client, iid, "US customers should get pro", line_id="plan")["id"]
    other = add_comment(client, iid, "Also translate statuses to Klingon")["id"]
    llm.answers.append(refine_answer(
        revised_mapping(), changes=[("plan", "plan is pro for US, basic otherwise")],
        replies=[(cid, True, "Plan is now a rule: US → pro, else basic."),
                 (other, False, "No transform can do that; left unchanged.")],
    ))

    body = client.post(url(iid, "/refine"), json={}).json()

    assert body["version"] == 2
    assert body["diff"]["changed"] == ["plan"]
    assert body["tokens"] == 200
    assert body["line_approved"]["plan"] is False
    comments = {c["id"]: c for c in client.get(url(iid, "/comments")).json()}
    assert comments[cid]["status"] == "resolved" and comments[cid]["resolved_in_version"] == 2
    assert comments[cid]["replies"][0]["author"] == "agent"
    assert comments[other]["status"] == "open"  # the agent said it could not do it
    assert comments[other]["replies"][0]["text"] == "No transform can do that; left unchanged."
    versions = client.get(url(iid, "/versions")).json()
    assert [(v["version"], v["author"]) for v in versions] == [(1, "human"), (2, "agent")]
    audit = client.get(url(iid)).json()["audit_trail"]
    assert audit[-1]["node"] == "refine_mapping" and audit[-1]["tokens"] == 200


def test_refine_selected_comments_only(client, iid, llm):
    first = add_comment(client, iid, "one")["id"]
    add_comment(client, iid, "two")
    llm.answers.append(refine_answer(crm_to_billing_mapping(), replies=[(first, True, "ok")]))

    client.post(url(iid, "/refine"), json={"comment_ids": [first]})

    assert "one" in llm.prompts[0] and '"two"' not in llm.prompts[0]


def test_refine_without_open_comments_is_409(client, iid):
    assert client.post(url(iid, "/refine"), json={}).status_code == 409


def test_refine_failure_is_502_and_audited(client, iid, llm):
    add_comment(client, iid, "x")
    llm.answers.append(LLMError("Anthropic API error 529: overloaded"))

    response = client.post(url(iid, "/refine"), json={})

    assert response.status_code == 502
    assert "overloaded" in response.json()["detail"]
    detail = client.get(url(iid)).json()
    assert detail["audit_trail"][-1]["output_summary"].startswith("failed")
    assert len(client.get(url(iid, "/versions")).json()) == 1  # nothing saved


def test_refine_without_llm_configured_is_503(settings, crm_spec, billing_spec):
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from integrateai.app import create_app

    app = create_app(replace(settings, llm_provider="openai"))
    with TestClient(app) as client:
        iid = client.post("/api/integrations", json={
            "name": "x", "source_spec": crm_spec, "target_spec": billing_spec}).json()["id"]
        client.put(url(iid, "/mapping"), json=crm_to_billing_mapping().model_dump(mode="json"))
        add_comment(client, iid, "x")
        response = client.post(url(iid, "/refine"), json={})
    app.state.engine.dispose()
    assert response.status_code == 503
    assert "not implemented" in response.json()["detail"]


# -- line approval -----------------------------------------------------------------------------


def test_line_approval_resets_when_line_changes(client, iid):
    client.post(url(iid, "/mapping/lines/email/approve"))
    client.post(url(iid, "/mapping/lines/phone/approve"))

    edited = crm_to_billing_mapping().model_dump(mode="json")
    edited["mappings"][2]["transform"] = "strip"  # phone line changed
    body = client.put(url(iid, "/mapping"), json=edited).json()

    assert body["line_approved"]["email"] is True
    assert body["line_approved"]["phone"] is False
    assert body["version"] == 2

    assert client.delete(url(iid, "/mapping/lines/email/approve")).json()["line_approved"]["email"] is False
    assert client.post(url(iid, "/mapping/lines/nope/approve")).status_code == 404


# -- versions ------------------------------------------------------------------------------------


def test_restore_version_is_a_new_version(client, iid):
    edited = crm_to_billing_mapping().model_dump(mode="json")
    edited["mappings"] = edited["mappings"][:2]
    client.put(url(iid, "/mapping"), json=edited, params={"summary": "removed lines"})

    assert len(client.get(url(iid, "/versions/2")).json()["mapping"]["mappings"]) == 2
    body = client.post(url(iid, "/versions/1/restore")).json()

    assert body["version"] == 3
    assert len(body["mapping"]["mappings"]) == 6
    summaries = [v["summary"] for v in client.get(url(iid, "/versions")).json()]
    assert summaries == ["edited by reviewer", "removed lines", "restored version 1"]
    assert client.get(url(iid, "/versions/9")).status_code == 404


# -- the whole loop -------------------------------------------------------------------------------


def test_full_review_loop(client, iid, llm):
    # 1. mapping review: an open comment blocks approval
    cid = add_comment(client, iid, "US customers should get pro", line_id="plan")["id"]
    assert client.post(url(iid, "/mapping/approve")).status_code == 409

    # 2. the agent refines from the comment
    llm.answers.append(refine_answer(revised_mapping(), changes=[("plan", "rule")], replies=[(cid, True, "done")]))
    assert client.post(url(iid, "/refine"), json={}).status_code == 200

    # 3. approve the mapping → every line approved, code generated, stage CODE
    body = client.post(url(iid, "/mapping/approve")).json()
    assert body["stage"] == "CODE"
    assert all(body["line_approved"].values())
    code_v1 = client.get(url(iid)).json()["generated_code"]
    assert "elif" not in code_v1 and "if check(record, 'address.country', 'equals', 'US'):" in code_v1

    # 4. code review: a UI edit regenerates the code immediately
    edited = revised_mapping().model_dump(mode="json")
    edited["mappings"][1]["transform"] = "copy"  # email no longer lower-cased
    client.put(url(iid, "/mapping"), json=edited)
    code_v2 = client.get(url(iid)).json()["generated_code"]
    assert "put(out, 'email', get_path(record, 'email_address'))" in code_v2

    # 5. a code comment → agent refines → code regenerated again
    code_comment = add_comment(client, iid, "skip customers without a phone", scope="code")["id"]
    base = revised_mapping().model_dump(mode="json")
    with_filter = MappingSet.model_validate({**base, "filters": [*base["filters"], {"field": "phone", "op": "not_empty"}]})
    llm.answers.append(refine_answer(with_filter, replies=[(code_comment, True, "Added a filter.")]))
    refined = client.post(url(iid, "/refine"), json={}).json()
    assert refined["diff"]["filters_changed"] is True
    assert "if not check(record, 'phone', 'not_empty', None):" in client.get(url(iid)).json()["generated_code"]

    # 6. final approval locks it
    final = client.post(url(iid, "/approve"), json={"reviewer": "ayush", "notes": "ship it"}).json()
    assert final["status"] == "APPROVED"
    assert final["review"]["reviewer"] == "ayush"
    assert client.put(url(iid, "/mapping"), json=edited).status_code == 409
    assert client.post(url(iid, "/comments"), json={"text": "late"}).status_code == 409
    nodes = [entry["node"] for entry in final["audit_trail"]]
    assert nodes.count("refine_mapping") == 2 and "approve_mapping" in nodes and nodes[-1] == "human_review"


def test_final_approve_requires_code_stage(client, iid):
    assert client.post(url(iid, "/approve"), json={}).status_code == 409


def test_final_approve_blocked_by_open_code_comment(client, iid):
    client.post(url(iid, "/mapping/approve"))
    add_comment(client, iid, "rename the function", scope="code")
    assert client.post(url(iid, "/approve"), json={}).status_code == 409


def test_reject_with_reason_then_edit_again(client, iid):
    rejected = client.post(url(iid, "/reject"), json={"reason": "wrong target entity"}).json()
    assert rejected["status"] == "REJECTED"
    assert rejected["review"]["notes"] == "wrong target entity"
    assert client.post(url(iid, "/reject"), json={}).status_code == 422  # reason required

    # a rejected integration can be reworked
    body = client.put(url(iid, "/mapping"), json=crm_to_billing_mapping().model_dump(mode="json"))
    assert body.status_code == 200
    assert client.get(url(iid)).json()["status"] == "DRAFT"
