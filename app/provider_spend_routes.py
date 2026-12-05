"""Founder-governed Claude provider spend policy and monthly summary APIs."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.audit import record_event
from app.auth import (
    Principal,
    get_principal,
    require_founder_authority,
    require_membership,
    require_workspace_access,
)
from app.db import get_db
from app.models import ProviderSpendAccount, ProviderSpendPolicy
from app.provider_spend import lock_provider_spend_policy_scope, _utc_month_bounds
from app.config import settings
from app.integrations.runtime_registry import runtime_readiness


router = APIRouter(tags=["founder-finance"])
_PROVIDER = "claude_managed_agents"


class ProviderSpendPolicyUpdate(BaseModel):
    """Full policy replacement guarded by the version the founder reviewed."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0, le=2_147_483_647, strict=True)
    enabled: bool = Field(strict=True)
    limit_minor: int | None = Field(
        default=None, gt=0, le=9_223_372_036_854_775_807, strict=True,
    )
    dispatch_enabled: bool = Field(strict=True)

    @model_validator(mode="after")
    def validate_cap(self):
        if self.enabled and self.limit_minor is None:
            raise ValueError("An enabled monthly cap requires a positive limit_minor")
        return self


def _authorize_workspace_read(
    org_id: str, workspace_id: str, principal: Principal, db: Session,
) -> None:
    """Authorize aggregate spend visibility for an active workspace member."""
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)


def _authorize_founder_write(
    org_id: str, workspace_id: str, principal: Principal, db: Session,
) -> None:
    """Require explicit founder authority for spend policy mutations."""
    _authorize_workspace_read(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)


def _default_policy() -> dict:
    return {
        "provider": _PROVIDER,
        "currency": "USD",
        "period_kind": "calendar_month",
        "enabled": False,
        "limit_minor": None,
        "dispatch_enabled": True,
        "version": 0,
    }


def _serialize_policy(row: ProviderSpendPolicy | None) -> dict:
    if row is None:
        return _default_policy()
    return {
        "provider": row.provider,
        "currency": row.currency,
        "period_kind": row.period_kind,
        "enabled": row.enabled,
        "limit_minor": row.limit_minor,
        "dispatch_enabled": row.dispatch_enabled,
        "version": row.version,
    }


def _get_policy(db: Session, org_id: str, workspace_id: str) -> ProviderSpendPolicy | None:
    return db.query(ProviderSpendPolicy).filter_by(
        org_id=org_id,
        workspace_id=workspace_id,
        provider=_PROVIDER,
        currency="USD",
        period_kind="calendar_month",
    ).one_or_none()



@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/claude-runtime/readiness")
def get_claude_runtime_readiness(
    org_id: str, workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_workspace_read(org_id, workspace_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    return runtime_readiness(settings)


@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/provider-spend/policy")
def get_provider_spend_policy(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_workspace_read(org_id, workspace_id, principal, db)
    return _serialize_policy(_get_policy(db, org_id, workspace_id))


@router.patch("/v1/orgs/{org_id}/workspaces/{workspace_id}/provider-spend/policy")
def update_provider_spend_policy(
    org_id: str,
    workspace_id: str,
    body: ProviderSpendPolicyUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_founder_write(org_id, workspace_id, principal, db)
    lock_provider_spend_policy_scope(
        db, org_id=org_id, workspace_id=workspace_id, provider=_PROVIDER,
    )
    row = (
        db.query(ProviderSpendPolicy)
        .filter_by(
            org_id=org_id, workspace_id=workspace_id, provider=_PROVIDER,
            currency="USD", period_kind="calendar_month",
        )
        .with_for_update()
        .one_or_none()
    )
    current_version = row.version if row is not None else 0
    if body.expected_version != current_version:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "VERSION_CONFLICT",
                "message": "Provider spend policy changed; reload before updating",
                "current_version": current_version,
            },
        )

    before = _serialize_policy(row)
    now = datetime.now(timezone.utc)
    if row is None:
        row = ProviderSpendPolicy(
            org_id=org_id,
            workspace_id=workspace_id,
            provider=_PROVIDER,
            currency="USD",
            period_kind="calendar_month",
            enabled=body.enabled,
            limit_minor=body.limit_minor,
            dispatch_enabled=body.dispatch_enabled,
            version=1,
            created_by=principal.user.id,
            updated_by=principal.user.id,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        row.enabled = body.enabled
        row.limit_minor = body.limit_minor
        row.dispatch_enabled = body.dispatch_enabled
        row.version = current_version + 1
        row.updated_by = principal.user.id
        row.updated_at = now

    db.flush()
    after = {
        "provider": _PROVIDER,
        "currency": "USD",
        "period_kind": "calendar_month",
        "enabled": body.enabled,
        "limit_minor": body.limit_minor,
        "dispatch_enabled": body.dispatch_enabled,
        "version": current_version + 1,
    }
    record_event(
        db,
        org_id,
        principal.user.id,
        "provider_spend.policy_updated",
        "provider_spend_policy",
        row.id if row.id else f"{org_id}:{workspace_id}:{_PROVIDER}",
        workspace_id,
        {"before": before, "after": after},
    )
    try:
        db.commit()
        db.refresh(row)
    except Exception:
        db.rollback()
        raise
    return _serialize_policy(row)


@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/provider-spend/summary")
def get_provider_spend_summary(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_workspace_read(org_id, workspace_id, principal, db)
    now = datetime.now(timezone.utc)
    period_start, period_end = _utc_month_bounds(now)
    policy = _get_policy(db, org_id, workspace_id)
    account = db.query(ProviderSpendAccount).filter_by(
        org_id=org_id,
        workspace_id=workspace_id,
        provider=_PROVIDER,
        currency="USD",
        period_start=period_start,
    ).one_or_none()
    reserved = account.reserved_minor if account is not None else 0
    settled = account.settled_minor if account is not None else 0
    unknown = account.unknown_minor if account is not None else 0
    committed = reserved + settled + unknown
    policy_view = _serialize_policy(policy)
    remaining = None
    if policy_view["enabled"] and policy_view["limit_minor"] is not None:
        remaining = max(policy_view["limit_minor"] - committed, 0)
    return {
        **policy_view,
        # Anthropic reports public list-cost exposure, not the customer's final
        # negotiated invoice amount. Keep that distinction explicit for callers.
        "cost_basis": "provider_reported_list_cost",
        "period_start": period_start,
        "period_end": period_end,
        "reserved_minor": reserved,
        "settled_minor": settled,
        "unknown_minor": unknown,
        "committed_minor": committed,
        "remaining_minor": remaining,
    }
