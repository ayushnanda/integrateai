from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from integrateai.app import create_app
from integrateai.config import Settings


def minimal_spec(title: str = "Sample") -> dict:
    return {
        "openapi": "3.1.0",
        "info": {"title": title, "version": "1.0.0"},
        "paths": {},
    }


@pytest.fixture(scope="session")
def crm_spec() -> dict:
    from demo.minicrm import app

    return app.openapi()


@pytest.fixture(scope="session")
def billing_spec() -> dict:
    from demo.minibilling import app

    return app.openapi()


@pytest.fixture
def settings(tmp_path) -> Settings:
    # auto_propose off: tests that want the agent turn it on with a fake LLM.
    return Settings(database_url=f"sqlite:///{tmp_path / 'test.db'}", auto_propose=False)


@pytest.fixture
def llm():
    """No LLM by default; test modules that need one override this fixture."""
    return None


@pytest.fixture
def client(settings, llm) -> TestClient:
    with TestClient(create_app(settings, llm=llm)) as test_client:
        yield test_client
        test_client.app.state.engine.dispose()  # release the SQLite file on Windows
