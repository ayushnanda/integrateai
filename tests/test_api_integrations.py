from __future__ import annotations

from tests.conftest import minimal_spec


def create(client, name="CRM to Billing", source=None, target=None):
    return client.post(
        "/api/integrations",
        json={
            "name": name,
            "source_spec": source or minimal_spec("MiniCRM"),
            "target_spec": target or minimal_spec("MiniBilling"),
        },
    )


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_returns_new_integration_with_empty_results(client):
    response = create(client)

    assert response.status_code == 201
    body = response.json()
    assert body["id"] > 0
    assert body["name"] == "CRM to Billing"
    assert body["status"] == "NEW"
    assert body["source_spec"]["info"]["title"] == "MiniCRM"
    assert body["target_spec"]["info"]["title"] == "MiniBilling"
    assert body["mappings"] == []
    assert body["audit_trail"] == []
    assert body["generated_code"] is None
    assert body["test_results"] is None
    assert body["review"] is None


def test_create_strips_name(client):
    assert create(client, name="  Padded  ").json()["name"] == "Padded"


def test_create_rejects_blank_name(client):
    assert create(client, name="   ").status_code == 422


def test_create_rejects_non_openapi_spec(client):
    response = create(client, source={"swagger": "2.0", "paths": {}})
    assert response.status_code == 422
    assert "openapi" in response.text


def test_create_rejects_spec_without_paths(client):
    response = create(client, target={"openapi": "3.1.0", "info": {}})
    assert response.status_code == 422
    assert "paths" in response.text


def test_list_is_newest_first_and_summary_only(client):
    first = create(client, name="first").json()
    second = create(client, name="second").json()

    listed = client.get("/api/integrations").json()

    assert [item["id"] for item in listed] == [second["id"], first["id"]]
    assert set(listed[0]) == {"id", "name", "status", "created_at"}


def test_list_empty(client):
    assert client.get("/api/integrations").json() == []


def test_get_returns_full_details(client):
    created = create(client).json()

    fetched = client.get(f"/api/integrations/{created['id']}")

    assert fetched.status_code == 200
    assert fetched.json() == created


def test_get_unknown_id_is_404(client):
    response = client.get("/api/integrations/999")
    assert response.status_code == 404
    assert "999" in response.json()["detail"]


def test_data_persists_across_app_restarts(settings):
    from fastapi.testclient import TestClient

    from integrateai.app import create_app

    app = create_app(settings)
    with TestClient(app) as first_client:
        created = create(first_client).json()
    app.state.engine.dispose()

    restarted = create_app(settings)
    with TestClient(restarted) as second_client:
        assert second_client.get(f"/api/integrations/{created['id']}").json() == created
    restarted.state.engine.dispose()
