"""REST routes for integrations."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from integrateai.api.schemas import IntegrationCreate, IntegrationDetail, IntegrationSummary, Systems
from integrateai.specs import parse_openapi
from integrateai.store.models import Integration

router = APIRouter(prefix="/api")


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_integration_or_404(integration_id: int, db: Session) -> Integration:
    integration = db.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail=f"Integration {integration_id} not found")
    return integration


@router.post("/integrations", response_model=IntegrationDetail, status_code=201)
def create_integration(payload: IntegrationCreate, db: Session = Depends(get_db)) -> Integration:
    integration = Integration(
        name=payload.name,
        source_spec=payload.source_spec,
        target_spec=payload.target_spec,
    )
    db.add(integration)
    db.commit()
    return integration


@router.get("/integrations", response_model=list[IntegrationSummary])
def list_integrations(db: Session = Depends(get_db)) -> list[Integration]:
    stmt = select(Integration).order_by(Integration.created_at.desc(), Integration.id.desc())
    return list(db.scalars(stmt))


@router.get("/integrations/{integration_id}", response_model=IntegrationDetail)
def get_integration(integration_id: int, db: Session = Depends(get_db)) -> Integration:
    return get_integration_or_404(integration_id, db)


@router.get("/integrations/{integration_id}/systems", response_model=Systems)
def get_systems(integration_id: int, db: Session = Depends(get_db)) -> Systems:
    """Both specs, parsed: the field lists the mapping editor draws lines between."""
    integration = get_integration_or_404(integration_id, db)
    return Systems(
        source=parse_openapi(integration.source_spec),
        target=parse_openapi(integration.target_spec),
    )
