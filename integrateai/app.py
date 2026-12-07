"""App factory.

Kept separate from `main.py` so tests can build an app against a temporary
database without importing the module-level `app` (which would create the
default ./integrateai.db as a side effect).
"""

from __future__ import annotations

from fastapi import FastAPI

from integrateai.api.routes import router
from integrateai.config import Settings
from integrateai.store import init_db, make_engine, make_session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)
    init_db(engine)

    app = FastAPI(title="IntegrateAI", version="0.1.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.include_router(router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
