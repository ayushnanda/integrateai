"""The review loop: comment → refine (AI) or edit (UI) → approve lines → approve mapping
→ code is generated → comment/edit again (code follows) → final approve or reject."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from integrateai.api.routes import (
    get_db,
    get_integration_or_404,
    mapping_response,
    require_editable,
    require_mapping,
)
from integrateai.api.schemas import (
    CommentStatusUpdate,
    Decision,
    IntegrationDetail,
    MappingResponse,
    RefineRequest,
    RefineResponse,
    Rejection,
)
from integrateai.llm import LLMError, build_llm
from integrateai.review import (
    Comment,
    CommentCreate,
    MappingVersion,
    RefineError,
    ReviewStage,
    VersionSummary,
    refine_mapping,
)
from integrateai.review import service
from integrateai.review.models import Reply
from integrateai.store.models import Integration, IntegrationStatus, utcnow

router = APIRouter(prefix="/api/integrations/{integration_id}")


# -- comments ----------------------------------------------------------------------------


@router.get("/comments", response_model=list[Comment])
def list_comments(integration_id: int, status: str | None = None, db: Session = Depends(get_db)) -> list[Comment]:
    comments = service.load_comments(get_integration_or_404(integration_id, db))
    return [c for c in comments if status is None or c.status == status]


@router.post("/comments", response_model=Comment, status_code=201)
def add_comment(integration_id: int, payload: CommentCreate, db: Session = Depends(get_db)) -> Comment:
    """Comment on the whole mapping/code (no line_id) or on one line."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    if payload.line_id is not None:
        mapping = require_mapping(integration)
        if payload.line_id not in {line.id for line in mapping.mappings}:
            raise HTTPException(422, f"no mapping line {payload.line_id!r}")
    if payload.scope == "code" and not integration.generated_code:
        raise HTTPException(409, "there is no generated code to comment on yet")
    comment = Comment(**payload.model_dump(), created_at=utcnow())
    service.store_comments(integration, [*service.load_comments(integration), comment])
    db.commit()
    return comment


@router.patch("/comments/{comment_id}", response_model=Comment)
def update_comment(integration_id: int, comment_id: str, payload: CommentStatusUpdate,
                   db: Session = Depends(get_db)) -> Comment:
    integration = get_integration_or_404(integration_id, db)
    comments = service.load_comments(integration)
    comment = next((c for c in comments if c.id == comment_id), None)
    if comment is None:
        raise HTTPException(404, f"comment {comment_id} not found")
    comment.status = payload.status
    service.store_comments(integration, comments)
    db.commit()
    return comment


# -- line approval ---------------------------------------------------------------------------


def _set_line_approval(integration_id: int, line_id: str, approved: bool, request: Request, db: Session):
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    mapping = require_mapping(integration)
    if line_id not in {line.id for line in mapping.mappings}:
        raise HTTPException(404, f"no mapping line {line_id!r}")
    if approved:
        service.approve_lines(integration, mapping, [line_id])
    else:
        integration.line_approvals = {k: v for k, v in (integration.line_approvals or {}).items() if k != line_id}
    db.commit()
    return mapping_response(integration, request)


@router.post("/mapping/lines/{line_id}/approve", response_model=MappingResponse)
def approve_line(integration_id: int, line_id: str, request: Request, db: Session = Depends(get_db)):
    return _set_line_approval(integration_id, line_id, True, request, db)


@router.delete("/mapping/lines/{line_id}/approve", response_model=MappingResponse)
def unapprove_line(integration_id: int, line_id: str, request: Request, db: Session = Depends(get_db)):
    return _set_line_approval(integration_id, line_id, False, request, db)


# -- refine with AI -----------------------------------------------------------------------------


def _llm(request: Request):
    if request.app.state.llm is None:
        try:
            request.app.state.llm = build_llm(request.app.state.settings)
        except LLMError as exc:
            raise HTTPException(503, str(exc)) from exc
    return request.app.state.llm


@router.post("/refine", response_model=RefineResponse)
def refine(integration_id: int, payload: RefineRequest, request: Request, db: Session = Depends(get_db)):
    """The agent revises the mapping from open comments, replies to each, and saves a new version."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    mapping = require_mapping(integration)

    comments = service.load_comments(integration)
    open_comments = [c for c in comments if c.status == "open"]
    if payload.comment_ids is not None:
        unknown = set(payload.comment_ids) - {c.id for c in open_comments}
        if unknown:
            raise HTTPException(422, f"not open comments: {sorted(unknown)}")
        open_comments = [c for c in open_comments if c.id in payload.comment_ids]
    if not open_comments:
        raise HTTPException(409, "there are no open comments to address")

    settings = request.app.state.settings
    started = time.perf_counter()
    try:
        result = refine_mapping(
            _llm(request), mapping, *service.parse_systems(integration), open_comments,
            settings.low_confidence_threshold,
        )
    except (LLMError, RefineError) as exc:
        service.add_audit(integration, "refine_mapping", f"{len(open_comments)} comment(s)", f"failed: {exc}",
                          (time.perf_counter() - started) * 1000, getattr(exc, "tokens", 0))
        db.commit()
        raise HTTPException(502, f"refinement failed: {exc}") from exc

    summary = "; ".join(change.summary for change in result.changes) or f"addressed {len(open_comments)} comment(s)"
    outcome = service.save_mapping(integration, result.mapping, author="agent", summary=summary,
                                   template_dir=settings.template_dir)

    replies = {r.comment_id: r for r in result.replies}
    for comment in comments:
        reply = replies.get(comment.id)
        if reply is None:
            continue
        comment.replies = [*comment.replies, Reply(author="agent", text=reply.reply, at=utcnow())]
        if reply.resolved:
            comment.status = "resolved"
            comment.resolved_in_version = outcome.version
    service.store_comments(integration, comments)
    resolved = sum(1 for r in result.replies if r.resolved)
    service.add_audit(
        integration, "refine_mapping", f"{len(open_comments)} comment(s)",
        f"version {outcome.version}: {resolved} resolved; attempts {result.attempts}",
        (time.perf_counter() - started) * 1000, result.tokens,
    )
    db.commit()
    base = mapping_response(integration, request, outcome.codegen_error)
    return RefineResponse(**base.model_dump(), diff=outcome.diff, changes=result.changes,
                          replies=result.replies, tokens=result.tokens)


# -- versions ------------------------------------------------------------------------------------


@router.get("/versions", response_model=list[VersionSummary])
def list_versions(integration_id: int, db: Session = Depends(get_db)) -> list[VersionSummary]:
    versions = service.load_versions(get_integration_or_404(integration_id, db))
    return [VersionSummary(**v.model_dump(exclude={"mapping"})) for v in versions]


def _version_or_404(integration: Integration, number: int) -> MappingVersion:
    versions = service.load_versions(integration)
    if not 1 <= number <= len(versions):
        raise HTTPException(404, f"version {number} not found")
    return versions[number - 1]


@router.get("/versions/{number}", response_model=MappingVersion)
def get_version(integration_id: int, number: int, db: Session = Depends(get_db)) -> MappingVersion:
    return _version_or_404(get_integration_or_404(integration_id, db), number)


@router.post("/versions/{number}/restore", response_model=MappingResponse)
def restore_version(integration_id: int, number: int, request: Request, db: Session = Depends(get_db)):
    """Undo: the old version becomes a new version (history is never rewritten)."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    old = _version_or_404(integration, number)
    outcome = service.save_mapping(integration, old.mapping, author="human", summary=f"restored version {number}",
                                   template_dir=request.app.state.settings.template_dir)
    service.add_audit(integration, "restore_version", f"version {number}", f"saved as version {outcome.version}")
    db.commit()
    return mapping_response(integration, request, outcome.codegen_error)


# -- decisions ----------------------------------------------------------------------------------


def _open_comments(integration: Integration, scope: str | None = None) -> list[Comment]:
    return [c for c in service.load_comments(integration)
            if c.status == "open" and (scope is None or c.scope == scope)]


@router.post("/mapping/approve", response_model=MappingResponse)
def approve_mapping(integration_id: int, request: Request, db: Session = Depends(get_db)):
    """Approve every line and generate the code: moves the review to the CODE stage."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    mapping = require_mapping(integration)
    pending = _open_comments(integration, "mapping")
    if pending:
        raise HTTPException(409, f"{len(pending)} open mapping comment(s): refine or resolve them first")

    error = service.regenerate(integration, request.app.state.settings.template_dir)
    if error:
        db.commit()  # keep the audit entry of the failed attempt
        raise HTTPException(422, error)
    service.approve_lines(integration, mapping, [line.id for line in mapping.mappings])
    integration.review_stage = ReviewStage.CODE.value
    service.add_audit(integration, "approve_mapping", f"version {len(integration.mapping_versions)}",
                      f"{len(mapping.mappings)} lines approved; code generated")
    db.commit()
    return mapping_response(integration, request)


@router.post("/approve", response_model=IntegrationDetail)
def approve(integration_id: int, payload: Decision, db: Session = Depends(get_db)) -> Integration:
    """Final sign-off on mapping + code."""
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    if integration.review_stage != ReviewStage.CODE.value or not integration.generated_code:
        raise HTTPException(409, "approve the mapping first (code must be generated)")
    pending = _open_comments(integration)
    if pending:
        raise HTTPException(409, f"{len(pending)} open comment(s): refine or resolve them first")
    integration.status = IntegrationStatus.APPROVED
    integration.review = {"reviewer": payload.reviewer, "notes": payload.notes, "decided_at": utcnow().isoformat()}
    service.add_audit(integration, "human_review", f"reviewer {payload.reviewer}", "APPROVED")
    db.commit()
    return integration


@router.post("/reject", response_model=IntegrationDetail)
def reject(integration_id: int, payload: Rejection, db: Session = Depends(get_db)) -> Integration:
    integration = get_integration_or_404(integration_id, db)
    require_editable(integration)
    integration.status = IntegrationStatus.REJECTED
    integration.review = {"reviewer": payload.reviewer, "notes": payload.reason, "decided_at": utcnow().isoformat()}
    service.add_audit(integration, "human_review", f"reviewer {payload.reviewer}", f"REJECTED: {payload.reason[:200]}")
    db.commit()
    return integration
