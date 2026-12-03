"""Founder-only operational visibility for the transactional outbox.

This surface intentionally returns aggregate counts and timestamps only. Event
payloads, idempotency keys, provider errors and workspace identifiers are not
exposed in the response.
"""
from datetime import timedelta, timezone

from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.auth import (
    Principal,
    get_principal,
    require_founder_authority,
    require_membership,
    require_workspace_access,
)
from app.db import get_db
from app.audit import record_event
from app.machine_identity import MachinePrincipal, get_machine_principal
from app.outbox_service import format_outbox_metrics, list_dead_letter_events, summarize_outbox

router = APIRouter(tags=["founder-operations"])


@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/summary")
def get_outbox_summary(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    return summarize_outbox(db, org_id=org_id, workspace_id=workspace_id)

@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/dead-letters")
def get_outbox_dead_letters(
    org_id: str,
    workspace_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Inspect bounded, payload-free dead-letter metadata as the founder."""
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    return list_dead_letter_events(
        db, org_id=org_id, workspace_id=workspace_id, limit=limit,
    )


@router.get(
    "/v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics",
    response_class=PlainTextResponse,
)
def get_outbox_metrics(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Export a founder-authorized, exact-workspace Prometheus snapshot."""
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    summary = summarize_outbox(db, org_id=org_id, workspace_id=workspace_id)
    return PlainTextResponse(
        format_outbox_metrics(summary),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )



@router.get(
    "/v1/monitoring/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics",
    response_class=PlainTextResponse,
)
def get_machine_outbox_metrics(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: MachinePrincipal = Depends(get_machine_principal),
):
    """Export aggregate metrics using a short-lived, workspace-bound service identity."""
    identity = principal.identity
    created_at = identity.created_at
    expires_at = identity.expires_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if (
        identity.subject_type != "service"
        or identity.org_id != org_id
        or identity.workspace_id != workspace_id
        or set(identity.scopes or []) != {"outbox:metrics:read"}
        or identity.allowed_data_classes != ["synthetic"]
        or expires_at > created_at + timedelta(days=7)
    ):
        raise HTTPException(403, "Monitoring credential is not authorized for this workspace")

    summary = summarize_outbox(db, org_id=org_id, workspace_id=workspace_id)
    record_event(
        db,
        org_id,
        None,
        "machine_identity.metrics_scraped",
        "machine_identity",
        identity.id,
        workspace_id,
        {"operation": "outbox_metrics.read"},
    )
    db.commit()
    return PlainTextResponse(
        format_outbox_metrics(summary),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
