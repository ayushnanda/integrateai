"""Creating an integration from two URLs (Swagger page or spec URL)."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import respx

from integrateai.specs.fetch import SpecFetchError, fetch_spec
from tests.conftest import minimal_spec

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SWAGGER_PAGE = "<!DOCTYPE html><html><body><div id='swagger-ui'></div></body></html>"


def mock_client(routes: dict[str, object]) -> httpx.Client:
    """httpx client whose responses come from `routes` (url → JSON body, str body, or status)."""
    def handler(request: httpx.Request) -> httpx.Response:
        body = routes.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        if isinstance(body, int):
            return httpx.Response(body)
        if isinstance(body, str):
            return httpx.Response(200, text=body, headers={"content-type": "text/html"})
        return httpx.Response(200, json=body)
    return httpx.Client(transport=httpx.MockTransport(handler))


# -- fetch_spec -------------------------------------------------------------------------------


def test_direct_spec_url(crm_spec):
    client = mock_client({"http://crm.test/openapi.json": crm_spec})
    assert fetch_spec("http://crm.test/openapi.json", client)["info"]["title"] == "MiniCRM"


def test_swagger_page_url_finds_spec_next_to_it(crm_spec):
    client = mock_client({"http://crm.test/docs": SWAGGER_PAGE, "http://crm.test/openapi.json": crm_spec})
    assert fetch_spec("http://crm.test/docs", client)["info"]["title"] == "MiniCRM"


def test_prefixed_swagger_page(crm_spec):
    client = mock_client({"http://x.test/api/v2/docs": SWAGGER_PAGE, "http://x.test/api/v2/openapi.json": crm_spec})
    assert fetch_spec("http://x.test/api/v2/docs/", client)["info"]["title"] == "MiniCRM"


@pytest.mark.parametrize("path", ["/v3/api-docs", "/swagger/v1/swagger.json"])
def test_other_framework_paths(crm_spec, path):
    client = mock_client({f"http://x.test{path}": crm_spec})
    assert fetch_spec("http://x.test/swagger-ui.html", client)["openapi"].startswith("3.")


def test_nothing_found_lists_what_was_tried():
    with pytest.raises(SpecFetchError, match=r"no OpenAPI JSON found .*tried: http://x.test/docs, http://x.test/openapi.json"):
        fetch_spec("http://x.test/docs", mock_client({"http://x.test/docs": SWAGGER_PAGE}))


@pytest.mark.parametrize("url", ["ftp://x/spec.json", "file:///etc/passwd", "not a url", "http://"])
def test_only_http_urls(url):
    with pytest.raises(SpecFetchError, match="http"):
        fetch_spec(url, mock_client({}))


def test_oversized_response_rejected(monkeypatch):
    monkeypatch.setattr("integrateai.specs.fetch.MAX_BYTES", 100)
    client = mock_client({"http://x.test/openapi.json": {"openapi": "3.1.0", "padding": "x" * 500}})
    with pytest.raises(SpecFetchError, match="larger than"):
        fetch_spec("http://x.test/openapi.json", client)


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ConnectTimeout("timed out")])
def test_unreachable_host_mentions_network_and_vpn(error):
    calls = []

    def fail(request):
        calls.append(request.url)
        raise error
    client = httpx.Client(transport=httpx.MockTransport(fail))
    with pytest.raises(SpecFetchError, match=r"cannot reach internal\.corp:8443 .*VPN"):
        fetch_spec("https://internal.corp:8443/docs", client)
    assert len(calls) == 1  # gives up on the host at once instead of trying every path


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as router:
        yield router


# -- API --------------------------------------------------------------------------------------


def test_create_from_urls(client, crm_spec, billing_spec, mock):
    mock.get("http://crm.test/docs").respond(200, text=SWAGGER_PAGE)
    mock.get("http://crm.test/openapi.json").respond(200, json=crm_spec)
    mock.get("http://billing.test/openapi.json").respond(200, json=billing_spec)

    response = client.post("/api/integrations", json={
        "source_url": "http://crm.test/docs", "target_url": "http://billing.test/openapi.json",
    })

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "MiniCRM → MiniBilling"  # defaulted from the specs
    assert body["source_url"] == "http://crm.test/docs"
    assert body["source_spec"]["info"]["title"] == "MiniCRM"
    assert client.get(f"/api/integrations/{body['id']}/systems").json()["target"]["name"] == "MiniBilling"


def test_create_from_bad_url_is_422(client, billing_spec, mock):
    mock.get("http://billing.test/openapi.json").respond(200, json=billing_spec)
    mock.route(host="nothing.test").respond(404)
    response = client.post("/api/integrations", json={
        "source_url": "http://nothing.test/docs", "target_url": "http://billing.test/openapi.json",
    })
    assert response.status_code == 422
    assert response.json()["detail"].startswith("source: no OpenAPI JSON found")


def test_swagger_2_url_is_422_with_reason(client, billing_spec, mock):
    mock.get("http://old.test/swagger.json").respond(200, json={"swagger": "2.0", "info": {"title": "Old"}, "paths": {}})
    mock.get("http://billing.test/openapi.json").respond(200, json=billing_spec)
    response = client.post("/api/integrations", json={
        "source_url": "http://old.test/swagger.json", "target_url": "http://billing.test/openapi.json",
    })
    assert response.status_code == 422
    assert "OpenAPI 3" in response.json()["detail"]


@pytest.mark.parametrize("payload", [
    {"target_url": "http://b.test/openapi.json"},                                   # no source at all
    {"source_url": "http://a.test/docs", "source_spec": minimal_spec(),             # both for source
     "target_url": "http://b.test/openapi.json"},
])
def test_exactly_one_input_per_side(client, payload):
    response = client.post("/api/integrations", json=payload)
    assert response.status_code == 422
    assert "exactly one" in response.text


# -- the real thing: two running servers, created from their /docs URLs --------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def demo_servers():
    servers, urls = [], []
    try:
        for app in ("demo.minicrm:app", "demo.minibilling:app"):
            port = free_port()
            servers.append(subprocess.Popen(
                [sys.executable, "-m", "uvicorn", app, "--port", str(port), "--log-level", "warning"],
                cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ))
            urls.append(f"http://127.0.0.1:{port}")
        deadline = time.time() + 20
        for url in urls:
            while True:
                try:
                    if httpx.get(url + "/openapi.json", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() > deadline:
                    pytest.fail(f"demo server at {url} did not start")
                time.sleep(0.2)
        yield urls
    finally:
        for server in servers:
            server.terminate()
            server.wait(timeout=10)


def test_create_from_live_swagger_pages(client, demo_servers):
    crm, billing = demo_servers
    response = client.post("/api/integrations", json={"source_url": f"{crm}/docs", "target_url": f"{billing}/docs"})

    assert response.status_code == 201, response.text
    systems = client.get(f"/api/integrations/{response.json()['id']}/systems").json()
    assert "full_name" in [f["path"] for f in systems["source"]["entities"]["Customer"]["fields"]]
    assert "signup_date" in [f["path"] for f in systems["target"]["entities"]["AccountCreate"]["fields"]]
