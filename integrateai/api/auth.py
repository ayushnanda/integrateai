"""Optional API key: set INTEGRATEAI_API_KEY and every /api call must send X-API-Key."""

from __future__ import annotations

import hmac

from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(request: Request, key: str | None = Security(api_key_header)) -> None:
    expected = request.app.state.settings.app_api_key
    if expected is None:
        return  # no key configured: open, for local use
    # compare_digest: constant-time, so the key can't be guessed from response timing
    if not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, "missing or wrong X-API-Key")
