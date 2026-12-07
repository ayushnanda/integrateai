"""REST routes for integrations: create/list/get, specs, mapping, preview, code."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from integrateai.api.schemas import (
    IntegrationCreate,
    IntegrationDetail,
    IntegrationSummary,
    MappingResponse,
    PreviewRequest,
    PreviewResponse,
    Systems,
)
from integrateai.mapping import MappingError, MappingSet, sample_record, transform_record, validate_mapping
from integrateai.review import service
from integrateai.review.report import ReviewReport, build_report, render_markdown
from integrateai.specs import SpecError, parse_openapi
from integrateai.specs.fetch import SpecFetchError, fetch_spec
from integrateai.store.models import Integration, IntegrationStatus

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


def require_editable(integration: Integration) -> None:
    if integration.status in MAPPING_LOCKED:
        raise HTTPException(409, f"integration cannot be changed while status is {integration.status.value}")


def require_mapping(integration: Integration) -> MappingSet:
    mapping = service.load_mapping(integration)
    if mapping is None:
        raise HTTPException(409, "integration has no mapping yet")
    return mapping


def mapping_response(integration: Integration, request: Request, codegen_error: str | None = None) -> MappingResponse:
    mapping = service.load_mapping(integration)
    if mapping is None:
        return MappingResponse(stage=integration.review_stage)
    threshold = request.app.state.settings.low_confidence_threshold
    return MappingResponse(
        mapping=mapping,
        validation=validate_mapping(mapping, *service.parse_systems(integration), threshold),
        version=len(integration.mapping_versions),
        stage=integration.review_stage,
        line_approved=service.line_status(integration, mapping),
        codegen_error=codegen_error,
    )


def _load_spec(url: str | None, spec: dict | None, side: str) -> dict:
    if spec is not None:
        return spec
    try:
        doc = fetch_spec(url)
        parse_openapi(doc)
    except (SpecFetchError, SpecError) as exc:
        raise HTTPException(422, f"{side}: {exc}") from exc
    return doc


@router.post("/integrations", response_model=IntegrationDetail, status_code=201)
def create_integration(payload: IntegrationCreate, db: Session = Depends(get_db)) -> Integration:
    """Create from two URLs (Swagger page or spec URL) or two specs. Specs are fetched now."""
    source_spec = _load_spec(payload.source_url, payload.source_spec, "source")
    target_spec = _load_spec(payload.target_url, payload.target_spec, "target")
    name = payload.name or f"{source_spec['info']['title']} → {target_spec['info']['title']}"
    integration = Integration(
        name=name[:200],
        source_url=payload.source_url,
        target_url=payload.target_url,
        source_spec=source_spec,
        target_spec=target_spec,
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
    source, target = service.parse_systems(get_integration_or_404(integration_id, db))
    return Systems(source=source, target=target)


@router.get("/integrations/{integration_id}/mapping", response_model=MappingResponse)
def get_mapping(integration_id: int, request: Request, db: Session = Depends(get_db)) -> MappingResponse:
    return mapping_response(get_integration_or_404(integration_id, db), request)


@router.put("/integrations/{integration_id}/mapping", response_model=MappingResponse)
def put_mapping(
    integration_id: int, payload: MappingSet, request: Request,
    summary: str = "edited by reviewer", db: Session = Depends(get_db),
) -> MappingResponse:
    """Replace the whole mapping (the editor always saves its full state).

    Saved as a new version. Before the mapping is approved, any code is cleared;
    after, the code is regenerated so it always matches the mapping.
    """
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)

    settings = request.app.state.settings
    report = validate_mapping(payload, *service.parse_systems(integration), settings.low_confidence_threshold)
    if not report.ok:
        raise HTTPException(422, {"message": "mapping has errors", "validation": report.model_dump()})

    outcome = service.save_mapping(integration, payload, author="human", summary=summary,
                                   template_dir=settings.template_dir)
    service.add_audit(
        integration, "human_edit_mapping",
        f"{len(payload.mappings)} lines, {len(payload.filters)} filters",
        f"version {outcome.version}: +{len(outcome.diff.added)} -{len(outcome.diff.removed)} "
        f"~{len(outcome.diff.changed)}; {len(report.issues)} warning(s)",
    )
    db.commit()
    return mapping_response(integration, request, outcome.codegen_error)


@router.post("/integrations/{integration_id}/generate", response_model=IntegrationDetail)
def generate_code(integration_id: int, request: Request, db: Session = Depends(get_db)) -> Integration:
    """Render connector + tests from the saved mapping (also happens on mapping approval)."""
    integration = get_integration_or_404(integration_id, db)
    require_mapping(integration)
    if integration.status == IntegrationStatus.RUNNING:
        raise HTTPException(409, "integration is running")
    error = service.regenerate(integration, request.app.state.settings.template_dir)
    db.commit()
    if error:
        raise HTTPException(422, error)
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
        archive.writestr("REVIEW.md", render_markdown(build_report(integration)))
    filename = f"integration-{integration.id}.zip"
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/integrations/{integration_id}/report", response_model=ReviewReport)
def report(integration_id: int, request: Request, format: str = "json", db: Session = Depends(get_db)):
    """Everything a reviewer needs in one place. `?format=markdown` for a readable document."""
    integration = get_integration_or_404(integration_id, db)
    result = build_report(integration, request.app.state.settings.low_confidence_threshold)
    if format == "markdown":
        return PlainTextResponse(render_markdown(result), media_type="text/markdown; charset=utf-8")
    if format != "json":
        raise HTTPException(422, "format must be json or markdown")
    return result


@router.post("/integrations/{integration_id}/preview", response_model=PreviewResponse)
def preview_mapping(
    integration_id: int, payload: PreviewRequest, db: Session = Depends(get_db)
) -> PreviewResponse:
    """Run the saved mapping on one record, so the reviewer sees real output."""
    integration = get_integration_or_404(integration_id, db)
    mapping = require_mapping(integration)
    record = payload.record
    if record is None:
        source, _ = service.parse_systems(integration)
        record = sample_record(source.entity(mapping.source_entity))
    try:
        output = transform_record(mapping, record)
    except MappingError as exc:
        raise HTTPException(422, str(exc)) from exc
    return PreviewResponse(input=record, output=output, skipped=output is None)
