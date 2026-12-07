"""Download an OpenAPI spec from the URL a user gives: the spec itself or its Swagger page.

Users usually paste what they see in the browser, e.g. http://host:8001/docs (Swagger UI)
rather than the JSON behind it. If the URL does not return a spec, we try the paths
frameworks commonly serve it from, first under the page's own prefix, then at the root.

The app fetches whatever URL it is given, so: http(s) only, a timeout, and a size cap.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit, urlunsplit

import httpx

TIMEOUT_SECONDS = 15
MAX_BYTES = 5 * 1024 * 1024
# Where common frameworks serve the spec: FastAPI, Swashbuckle (.NET), springdoc (Java), others.
COMMON_SPEC_PATHS = ("/openapi.json", "/swagger.json", "/v3/api-docs", "/swagger/v1/swagger.json", "/api-docs")
# Path endings of documentation pages; the spec usually lives next to them.
DOC_PAGE_SUFFIXES = ("/docs", "/redoc", "/swagger-ui.html", "/swagger-ui", "/swagger", "/api-docs")


class SpecFetchError(ValueError):
    """No OpenAPI document could be downloaded from the URL."""


def fetch_spec(url: str, client: httpx.Client | None = None) -> dict:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SpecFetchError(f"URL must start with http:// or https://, got {url!r}")

    own_client = client is None
    client = client or httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    tried: list[str] = []
    try:
        for candidate in _candidates(url):
            tried.append(candidate)
            try:
                doc = _try(client, candidate)
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                # The host itself is unreachable: other paths on it will fail the same way.
                raise SpecFetchError(
                    f"cannot reach {parts.netloc} ({type(exc).__name__}). Check the URL, that the "
                    "service is running, and that this machine is on the right network/VPN."
                ) from exc
            if doc is not None:
                return doc
    finally:
        if own_client:
            client.close()
    raise SpecFetchError(f"no OpenAPI JSON found at {url} (tried: {', '.join(tried)})")


def _candidates(url: str) -> list[str]:
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    prefix = path
    for suffix in DOC_PAGE_SUFFIXES:
        if path.endswith(suffix):
            prefix = path[: -len(suffix)]
            break
    origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    found = [url]
    for base in (origin + prefix, origin):
        found += [base + p for p in COMMON_SPEC_PATHS]
    return list(dict.fromkeys(found))  # de-duplicate, keep order


def _try(client: httpx.Client, url: str) -> dict | None:
    try:
        with client.stream("GET", url, headers={"Accept": "application/json"}) as response:
            if response.status_code != 200:
                return None
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise SpecFetchError(f"{url} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    except (httpx.ConnectError, httpx.TimeoutException):
        raise
    except httpx.HTTPError:
        return None  # e.g. a broken response on this one path: try the next
    try:
        doc = json.loads(body)
    except ValueError:
        return None  # HTML (a Swagger page) or YAML: keep looking
    if isinstance(doc, dict) and ("openapi" in doc or "swagger" in doc):
        return doc
    return None
