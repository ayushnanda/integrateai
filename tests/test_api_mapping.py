from __future__ import annotations

import pytest

from integrateai.store.models import Integration, IntegrationStatus
from tests.fixtures import ada_record, crm_to_billing_mapping


@pytest.fixture
def integration_id(client, crm_spec, billing_spec):
    response = client.post("/api/integrations", json={
        "name": "CRM → Billing", "source_spec": crm_spec, "target_spec": billing_spec,
    })
    return response.json()["id"]


def mapping_json(**overrides):
    return crm_to_billing_mapping(**overrides).model_dump(mode="json")


def set_status(client, integration_id, status):
    with client.app.state.session_factory() as db:
        db.get(Integration, integration_id).status = status
        db.commit()


def test_new_integration_has_no_mapping(client, integration_id):
    body = client.get(f"/api/integrations/{integration_id}/mapping").json()
    assert body["mapping"] is None and body["validation"] is None
    assert body["version"] == 0 and body["stage"] == "MAPPING"


def test_put_mapping_saves_and_validates(client, integration_id):
    response = client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())

    assert response.status_code == 200
    body = response.json()
    assert body["validation"]["low_confidence_lines"] == [3]
    assert body["mapping"]["mappings"][0]["targets"] == ["first_name", "last_name"]

    detail = client.get(f"/api/integrations/{integration_id}").json()
    assert detail["status"] == "DRAFT"
    assert detail["mapping"] == body["mapping"]
    assert detail["audit_trail"][-1]["node"] == "human_edit_mapping"

    # GET returns the same thing
    assert client.get(f"/api/integrations/{integration_id}/mapping").json() == body


def test_put_mapping_with_errors_is_422_and_not_saved(client, integration_id):
    bad = mapping_json(mappings=[{"sources": ["nope"], "targets": ["email"]}])

    response = client.put(f"/api/integrations/{integration_id}/mapping", json=bad)

    assert response.status_code == 422
    issues = response.json()["detail"]["validation"]["issues"]
    assert any("unknown source field 'nope'" in i["message"] for i in issues)
    assert client.get(f"/api/integrations/{integration_id}").json()["mapping"] is None


def test_put_malformed_line_is_422(client, integration_id):
    bad = mapping_json()
    bad["mappings"][0]["transform"] = "concat"  # 1 source cannot concat
    assert client.put(f"/api/integrations/{integration_id}/mapping", json=bad).status_code == 422


def test_editing_mapping_clears_generated_code(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())
    with client.app.state.session_factory() as db:
        row = db.get(Integration, integration_id)
        row.generated_code, row.generated_tests = "old code", "old tests"
        row.test_results = {"passed": 3, "failed": 0, "attempts": 1}
        db.commit()

    edited = mapping_json()
    edited["mappings"] = edited["mappings"][:2]  # reviewer removed some lines
    client.put(f"/api/integrations/{integration_id}/mapping", json=edited)

    detail = client.get(f"/api/integrations/{integration_id}").json()
    assert detail["generated_code"] is None
    assert detail["generated_tests"] is None
    assert detail["test_results"] is None
    assert len(detail["mapping"]["mappings"]) == 2


@pytest.mark.parametrize("status", [IntegrationStatus.RUNNING, IntegrationStatus.APPROVED])
def test_mapping_locked_while_running_or_approved(client, integration_id, status):
    set_status(client, integration_id, status)
    response = client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())
    assert response.status_code == 409


def test_preview_with_given_record(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())

    body = client.post(f"/api/integrations/{integration_id}/preview", json={"record": ada_record()}).json()

    assert body["skipped"] is False
    assert body["output"]["first_name"] == "Ada"
    assert body["output"]["signup_date"] == "2024-01-15"


def test_preview_with_sample_record(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())

    body = client.post(f"/api/integrations/{integration_id}/preview", json={}).json()

    assert body["input"]["full_name"] == "Ada Lovelace"
    assert body["output"]["last_name"] == "Lovelace"


def test_preview_filtered_record(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())
    record = ada_record() | {"status": "churned"}

    body = client.post(f"/api/integrations/{integration_id}/preview", json={"record": record}).json()

    assert body == {"input": record, "output": None, "skipped": True}


def test_preview_transform_failure_is_422(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())
    record = ada_record() | {"created": "not a date"}

    response = client.post(f"/api/integrations/{integration_id}/preview", json={"record": record})

    assert response.status_code == 422
    assert "signup_date" in response.json()["detail"]


def test_generate_stores_code_and_audit(client, integration_id):
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())

    response = client.post(f"/api/integrations/{integration_id}/generate")

    assert response.status_code == 200
    body = response.json()
    assert "def transform(record):" in body["generated_code"]
    assert "def test_transform_sample_record" in body["generated_tests"]
    assert body["test_results"] is None
    assert body["audit_trail"][-1]["node"] == "generate_code"


def test_generate_without_mapping_is_409(client, integration_id):
    assert client.post(f"/api/integrations/{integration_id}/generate").status_code == 409


def test_generate_refusal_is_422(client, integration_id):
    # Valid against the specs, but cannot handle the sample's ISO date.
    mapping = mapping_json(mappings=[{
        "sources": ["created"], "targets": ["signup_date"], "transform": "date_format",
        "params": {"from_format": "%d/%m/%Y", "to_format": "date"},
    }])
    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping)

    response = client.post(f"/api/integrations/{integration_id}/generate")

    assert response.status_code == 422
    assert "sample record" in response.json()["detail"]


def test_download_zip(client, integration_id):
    import io
    import json
    import zipfile

    client.put(f"/api/integrations/{integration_id}/mapping", json=mapping_json())
    client.post(f"/api/integrations/{integration_id}/generate")

    response = client.get(f"/api/integrations/{integration_id}/download")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert set(archive.namelist()) == {"connector.py", "test_connector.py", "mapping.json", "REVIEW.md"}
    assert archive.read("REVIEW.md").decode("utf-8").startswith("# Review:")
    assert json.loads(archive.read("mapping.json"))["source_entity"] == "Customer"


def test_download_without_code_is_409(client, integration_id):
    assert client.get(f"/api/integrations/{integration_id}/download").status_code == 409


def test_preview_without_mapping_is_409(client, integration_id):
    assert client.post(f"/api/integrations/{integration_id}/preview", json={}).status_code == 409
