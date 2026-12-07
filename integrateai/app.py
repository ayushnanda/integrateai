"""App factory.

Kept separate from `main.py` so tests can build an app against a temporary
database without importing the module-level `app` (which would create the
default ./integrateai.db as a side effect).
"""

from __future__ import annotations

from fastapi import Depends, FastAPI

from integrateai.api.auth import require_api_key
from integrateai.api.review_routes import router as review_router
from integrateai.api.routes import router
from integrateai.config import Settings
from integrateai.llm import LLMClient
from integrateai.observability import configure_logging, unhandled_error
from integrateai.store import init_db, make_engine, make_session_factory


def create_app(settings: Settings | None = None, llm: LLMClient | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)
    init_db(engine)

    app = FastAPI(title="IntegrateAI", version="0.1.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.llm = llm  # None → built from settings on first use (tests inject a fake)
    configure_logging()
    app.add_exception_handler(Exception, unhandled_error)
    # All /api routes need the API key when INTEGRATEAI_API_KEY is set; /health stays open.
    app.include_router(router, dependencies=[Depends(require_api_key)])
    app.include_router(review_router, dependencies=[Depends(require_api_key)])

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
