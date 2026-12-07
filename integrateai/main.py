"""Entry point: `uvicorn integrateai.main:app`."""

from integrateai.app import create_app

app = create_app()
