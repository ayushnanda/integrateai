"""REST routes for integrations."""

from __future__ import annotations

import io
import json
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from integrateai.api.schemas import (
    AuditEntry,
    IntegrationCreate,
    IntegrationDetail,
    IntegrationSummary,
    MappingResponse,
    PreviewRequest,
    PreviewResponse,
    Systems,
)
from integrateai.codegen import CodegenError, generate
from integrateai.mapping import MappingError, MappingSet, sample_record, transform_record, validate_mapping
from integrateai.specs import SystemSpec, parse_openapi
from integrateai.store.models import Integration, IntegrationStatus, utcnow

router = APIRouter(prefix="/api")

# While the agent is running, or once approved, the mapping is locked.
MAPPING_LOCKED = {IntegrationStatus.RUNNING, IntegrationStatus.APPROVED}


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_integration_or_404(integration_id: int, db: Session) -> Integration:
    integration = db.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail=f"Integration {integration_id} not found")
    return integration


def parse_systems(integration: Integration) -> tuple[SystemSpec, SystemSpec]:
    return parse_openapi(integration.source_spec), parse_openapi(integration.target_spec)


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
    source, target = parse_systems(get_integration_or_404(integration_id, db))
    return Systems(source=source, target=target)


@router.get("/integrations/{integration_id}/mapping", response_model=MappingResponse)
def get_mapping(integration_id: int, request: Request, db: Session = Depends(get_db)) -> MappingResponse:
    integration = get_integration_or_404(integration_id, db)
    if integration.mapping is None:
        return MappingResponse()
    mapping = MappingSet.model_validate(integration.mapping)
    threshold = request.app.state.settings.low_confidence_threshold
    return MappingResponse(mapping=mapping, validation=validate_mapping(mapping, *parse_systems(integration), threshold))


@router.put("/integrations/{integration_id}/mapping", response_model=MappingResponse)
def put_mapping(
    integration_id: int, payload: MappingSet, request: Request, db: Session = Depends(get_db)
) -> MappingResponse:
    """Replace the whole mapping (the editor always saves its full state).

    Any generated code was built from the old mapping, so it is cleared: it will
    be regenerated and retested from the new one.
    """
    integration = get_integration_or_404(integration_id, db)
    if integration.status in MAPPING_LOCKED:
        raise HTTPException(409, f"mapping cannot be edited while status is {integration.status.value}")

    threshold = request.app.state.settings.low_confidence_threshold
    report = validate_mapping(payload, *parse_systems(integration), threshold)
    if not report.ok:
        raise HTTPException(422, {"message": "mapping has errors", "validation": report.model_dump()})

    warnings = len(report.issues)
    entry = AuditEntry(
        node="human_edit_mapping",
        input_summary=f"{len(payload.mappings)} lines, {len(payload.filters)} filters",
        output_summary=f"saved with {warnings} warning(s); generated code cleared",
        at=utcnow(),
    )
    integration.mapping = payload.model_dump(mode="json")
    integration.status = IntegrationStatus.DRAFT
    integration.generated_code = None
    integration.generated_tests = None
    integration.test_results = None
    integration.audit_trail = [*integration.audit_trail, entry.model_dump(mode="json")]
    db.commit()
    return MappingResponse(mapping=payload, validation=report)


@router.post("/integrations/{integration_id}/generate", response_model=IntegrationDetail)
def generate_code(integration_id: int, request: Request, db: Session = Depends(get_db)) -> Integration:
    """Render connector + tests from the saved mapping with the Jinja2 templates."""
    integration = get_integration_or_404(integration_id, db)
    if integration.mapping is None:
        raise HTTPException(409, "integration has no mapping yet")
    if integration.status == IntegrationStatus.RUNNING:
        raise HTTPException(409, "integration is running")

    settings = request.app.state.settings
    mapping = MappingSet.model_validate(integration.mapping)
    started = time.perf_counter()
    try:
        code = generate(
            mapping,
            *parse_systems(integration),
            name=integration.name,
            template_dir=Path(settings.template_dir) if settings.template_dir else None,
        )
    except CodegenError as exc:
        raise HTTPException(422, str(exc)) from exc

    entry = AuditEntry(
        node="generate_code",
        input_summary=f"{len(mapping.mappings)} mapping lines",
        output_summary=f"connector {len(code.connector.splitlines())} lines, "
                       f"tests {len(code.tests.splitlines())} lines",
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
        at=utcnow(),
    )
    integration.generated_code = code.connector
    integration.generated_tests = code.tests
    integration.test_results = None  # new code, not yet tested
    integration.audit_trail = [*integration.audit_trail, entry.model_dump(mode="json")]
    db.commit()
    return integration


@router.get("/integrations/{integration_id}/download")
def download(integration_id: int, db: Session = Depends(get_db)) -> Response:
    """Connector, tests and the mapping they came from, as a zip."""
    integration = get_integration_or_404(integration_id, db)
    if not integration.generated_code:
        raise HTTPException(409, "no generated code yet")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("connector.py", integration.generated_code)
        archive.writestr("test_connector.py", integration.generated_tests or "")
        archive.writestr("mapping.json", json.dumps(integration.mapping, indent=2))
    filename = f"integration-{integration.id}.zip"
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/integrations/{integration_id}/preview", response_model=PreviewResponse)
def preview_mapping(
    integration_id: int, payload: PreviewRequest, db: Session = Depends(get_db)
) -> PreviewResponse:
    """Run the saved mapping on one record, so the reviewer sees real output."""
    integration = get_integration_or_404(integration_id, db)
    if integration.mapping is None:
        raise HTTPException(409, "integration has no mapping yet")
    mapping = MappingSet.model_validate(integration.mapping)
    record = payload.record
    if record is None:
        source, _ = parse_systems(integration)
        record = sample_record(source.entity(mapping.source_entity))
    try:
        output = transform_record(mapping, record)
    except MappingError as exc:
        raise HTTPException(422, str(exc)) from exc
    return PreviewResponse(input=record, output=output, skipped=output is None)
