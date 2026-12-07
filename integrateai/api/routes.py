"""REST routes for integrations: create/list/get, specs, mapping, preview, code."""

from __future__ import annotations

import io
import json
import time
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
    ProposeRequest,
    ProposeResponse,
    Systems,
)
from integrateai.mapping import MappingError, MappingSet, sample_record, transform_record, validate_mapping
from integrateai.llm import LLMError, build_llm
from integrateai.mapping.propose import ProposeError, ProposeResult, propose_mapping
from integrateai.review import ReviewStage, service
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


def get_llm(request: Request):
    """The app's LLM client, built from settings on first use. Raises LLMError if impossible."""
    if request.app.state.llm is None:
        request.app.state.llm = build_llm(request.app.state.settings)
    return request.app.state.llm


def run_proposal(integration: Integration, request: Request, source_entity: str | None = None,
                 target_entity: str | None = None, instructions: str = "") -> ProposeResult:
    """The agent writes the mapping and it is saved as a new version.

    On failure the integration is marked FAILED (with the reason in the audit trail)
    and the error is re-raised; POST /propose can be retried.
    """
    settings = request.app.state.settings
    started = time.perf_counter()
    try:
        result = propose_mapping(
            get_llm(request), *service.parse_systems(integration), source_entity, target_entity,
            instructions, settings.low_confidence_threshold,
        )
    except (LLMError, ProposeError) as exc:
        integration.status = IntegrationStatus.FAILED
        service.add_audit(integration, "propose_mapping", "both specs", f"failed: {exc}",
                          (time.perf_counter() - started) * 1000, getattr(exc, "tokens", 0))
        raise
    # A fresh proposal restarts the review: back to the mapping stage, nothing approved.
    integration.review_stage = ReviewStage.MAPPING.value
    integration.line_approvals = {}
    outcome = service.save_mapping(integration, result.mapping, author="agent",
                                   summary=f"proposed by agent. {result.notes}")
    low = sum(line.confidence < settings.low_confidence_threshold for line in result.mapping.mappings)
    service.add_audit(
        integration, "propose_mapping",
        f"{result.mapping.source_entity} → {result.mapping.target_entity}",
        f"version {outcome.version}: {len(result.mapping.mappings)} lines, {low} low confidence; "
        f"attempts {result.attempts}",
        (time.perf_counter() - started) * 1000, result.tokens,
    )
    return result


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
def create_integration(payload: IntegrationCreate, request: Request, db: Session = Depends(get_db)) -> Integration:
    """Create from two URLs (Swagger page or spec URL) or two specs, and let the agent
    write the first mapping. If the agent fails, the integration is still created
    (status FAILED, reason in the audit trail) and POST /propose can retry."""
    source_spec = _load_spec(payload.source_url, payload.source_spec, "source")
    target_spec = _load_spec(payload.target_url, payload.target_spec, "target")
    name = payload.name or f"{source_spec['info']['title']} → {target_spec['info']['title']}"
    integration = Integration(
        name=name[:200],
        source_url=payload.source_url,
        target_url=payload.target_url,
        source_spec=source_spec,
        target_spec=target_spec,
        audit_trail=[],
        mapping_versions=[],
        comments=[],
        line_approvals={},
        review_stage=ReviewStage.MAPPING.value,
    )
    db.add(integration)
    db.commit()

    propose = payload.propose if payload.propose is not None else request.app.state.settings.auto_propose
    if propose:
        try:
            run_proposal(integration, request)
        except (LLMError, ProposeError):
            pass  # recorded on the integration (FAILED + audit); creation itself succeeded
        db.commit()
    return integration


@router.post("/integrations/{integration_id}/propose", response_model=ProposeResponse)
def propose(integration_id: int, payload: ProposeRequest, request: Request, db: Session = Depends(get_db)):
    """The agent reads both specs and writes the mapping (with confidence + reason per line)."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    if integration.mapping is not None and not payload.replace:
        raise HTTPException(409, "integration already has a mapping; send replace=true to overwrite it")
    source, target = service.parse_systems(integration)
    for name, system in ((payload.source_entity, source), (payload.target_entity, target)):
        if name is not None and system.entity(name) is None:
            raise HTTPException(422, f"{system.name} has no entity {name!r}")
    try:
        result = run_proposal(integration, request, payload.source_entity, payload.target_entity, payload.instructions)
    except (LLMError, ProposeError) as exc:
        db.commit()  # keep FAILED + audit entry
        raise HTTPException(502, f"proposal failed: {exc}") from exc
    db.commit()
    base = mapping_response(integration, request)
    return ProposeResponse(**base.model_dump(), notes=result.notes, tokens=result.tokens)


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
