"""Founder-only lifecycle controls for durable operational alerts.

Alert observations are reconciled from OS-owned health summaries. This API does
not send external notifications or expose raw outbox payloads/provider errors.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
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
from app.operations_models import OperationalAlert
from app.operational_alert_service import sync_outbox_alerts
from app.outbox_service import summarize_outbox


router = APIRouter(tags=["founder-operations"])


def _authorize(org_id: str, workspace_id: str, principal: Principal, db: Session) -> None:
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)


def _serialize(row: OperationalAlert) -> dict:
    return {
        "id": row.id,
        "source": row.source,
        "alert_key": row.alert_key,
        "severity": row.severity,
        "status": row.status,
        "facts": row.facts,
        "occurrence_count": row.occurrence_count,
        "first_observed_at": row.first_observed_at,
        "last_observed_at": row.last_observed_at,
        "acknowledged_by_user_id": row.acknowledged_by_user_id,
        "acknowledged_at": row.acknowledged_at,
        "resolved_at": row.resolved_at,
    }


@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts")
def list_operational_alerts(
    org_id: str,
    workspace_id: str,
    status: str | None = Query(default=None, pattern="^(active|acknowledged|resolved)$"),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, principal, db)
    query = db.query(OperationalAlert).filter(
        OperationalAlert.org_id == org_id,
        OperationalAlert.workspace_id == workspace_id,
    )
    if status:
        query = query.filter(OperationalAlert.status == status)
    rows = query.order_by(
        OperationalAlert.last_observed_at.desc(),
        OperationalAlert.id.desc(),
    ).limit(limit).all()
    return {"items": [_serialize(row) for row in rows], "limit": limit}


@router.get(
    "/v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts/{alert_id}"
)
def get_operational_alert(
    org_id: str,
    workspace_id: str,
    alert_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Return one alert only within the founder-authorized workspace."""
    _authorize(org_id, workspace_id, principal, db)
    row = (
        db.query(OperationalAlert)
        .filter(
            OperationalAlert.id == alert_id,
            OperationalAlert.org_id == org_id,
            OperationalAlert.workspace_id == workspace_id,
        )
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Operational alert not found")
    return _serialize(row)


@router.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts/reconcile")
def reconcile_operational_alerts(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Refresh durable alert state from the current scoped outbox summary."""
    _authorize(org_id, workspace_id, principal, db)
    summary = summarize_outbox(db, org_id=org_id, workspace_id=workspace_id)
    result = sync_outbox_alerts(
        db,
        org_id=org_id,
        workspace_id=workspace_id,
        summary=summary,
    )
    record_event(
        db,
        org_id,
        principal.user.id,
        "operational_alerts.reconciled",
        "workspace",
        workspace_id,
        workspace_id,
        result,
    )
    db.commit()
    return {"result": result}


@router.post(
    "/v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts/{alert_id}/acknowledge"
)
def acknowledge_operational_alert(
    org_id: str,
    workspace_id: str,
    alert_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Acknowledge one active alert; repeated acknowledgements are idempotent."""
    _authorize(org_id, workspace_id, principal, db)
    row = (
        db.query(OperationalAlert)
        .filter(
            OperationalAlert.id == alert_id,
            OperationalAlert.org_id == org_id,
            OperationalAlert.workspace_id == workspace_id,
        )
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Operational alert not found")
    if row.status == "resolved":
        raise HTTPException(status_code=409, detail="Resolved alerts cannot be acknowledged")
    if row.status == "active":
        now = datetime.now(timezone.utc)
        row.status = "acknowledged"
        row.acknowledged_by_user_id = principal.user.id
        row.acknowledged_at = now
        record_event(
            db,
            org_id,
            principal.user.id,
            "operational_alert.acknowledged",
            "operational_alert",
            row.id,
            workspace_id,
            {"alert_key": row.alert_key},
        )
        db.commit()
        db.refresh(row)
    return _serialize(row)
