from __future__ import annotations

import dataclasses

from fastapi.testclient import TestClient

from integrateai.app import create_app


def test_no_key_configured_means_open(client):
    assert client.get("/api/integrations").status_code == 200


def test_key_required_when_configured(settings):
    app = create_app(dataclasses.replace(settings, app_api_key="s3cret-key"))
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200  # health stays open
        assert c.get("/api/integrations").status_code == 401
        assert c.get("/api/integrations", headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get("/api/integrations", headers={"X-API-Key": "s3cret-key"}).status_code == 200


def test_unexpected_error_returns_safe_500(settings):
    app = create_app(settings)

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internals")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/boom")
    assert r.status_code == 500
    assert r.json() == {"detail": "internal server error"}
