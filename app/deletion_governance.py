"""Approved, idempotent deletion requests and workspace-scoped erasure worker."""
from __future__ import annotations
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth import Principal, get_principal, require_membership, require_role, require_workspace_access
from app.db import get_db
from app.models import Role
from app.security_models import AgentSession
from app.security_models import DataDeletionRequest, ToolInvocation
from app.action_policy import require_approved_action
from app.audit import record_event

router = APIRouter()


class DeletionBindingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_kind: str = Field(pattern="^(agent_session_metadata|tool_invocation_payload)$")
    target_id: str = Field(min_length=36, max_length=36)
    request_key: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=10, max_length=500)

    @field_validator("target_id")
    @classmethod
    def canonical_target_uuid(cls, value):
        if str(uuid.UUID(value)) != value:
            raise ValueError("target_id must be a canonical UUID")
        return value

    @field_validator("request_key", "reason")
    @classmethod
    def trim_text(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("value cannot be blank")
        return value


class DeletionRequestIn(DeletionBindingIn):
    approval_id: str = Field(min_length=36, max_length=36)


def deletion_binding(*, workspace_id: str, target_kind: str, target_id: str, request_key: str, reason: str):
    key_material = "\0".join((workspace_id, target_kind, target_id, request_key)).encode()
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "agency-os:deletion:v1:" + hashlib.sha256(key_material).hexdigest()))
    payload = {"target_kind": target_kind, "target_id": target_id, "request_key": request_key, "reason": reason, "policy_version": "deletion-v1"}
    return request_id, payload



@router.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/data-deletions/approval-binding")
def get_deletion_approval_binding(org_id: str, workspace_id: str, body: DeletionBindingIn,
                                  db: Session = Depends(get_db), principal: Principal = Depends(get_principal)):
    """Return the exact resource/payload pair to place in a founder approval."""
    require_role(require_membership(org_id, principal, db), {Role.owner, Role.admin, Role.operator})
    require_workspace_access(org_id, workspace_id, principal, db)
    model = AgentSession if body.target_kind == "agent_session_metadata" else ToolInvocation
    target = db.query(model.id).filter_by(id=body.target_id, org_id=org_id, workspace_id=workspace_id).one_or_none()
    if target is None:
        raise HTTPException(404, "Deletion target not found in this workspace")
    resource_id, payload = deletion_binding(
        workspace_id=workspace_id, target_kind=body.target_kind, target_id=body.target_id,
        request_key=body.request_key, reason=body.reason,
    )
    return {"action_type": "client_data.delete", "resource_id": resource_id, "request_payload": payload}


@router.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/data-deletions/{request_id}")
def get_data_deletion_status(org_id: str, workspace_id: str, request_id: str,
                             db: Session = Depends(get_db), principal: Principal = Depends(get_principal)):
    require_membership(org_id, principal, db)
    require_workspace_access(org_id, workspace_id, principal, db)
    row = db.query(DataDeletionRequest).filter_by(
        id=request_id, org_id=org_id, workspace_id=workspace_id,
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Deletion request not found")
    return {
        "request_id": row.id, "target_kind": row.target_kind, "status": row.status,
        "attempts": row.attempts, "receipt_ref": row.receipt_ref,
        "receipt_sha256": row.receipt_sha256, "last_error_code": row.last_error_code,
        "next_attempt_at": row.next_attempt_at, "requested_at": row.requested_at,
        "completed_at": row.completed_at, "policy_version": row.policy_version,
        "completion_scope": "application_database_target_only",
        "external_stores_verified": False,
    }

@router.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/data-deletions", status_code=202)
def request_data_deletion(org_id: str, workspace_id: str, body: DeletionRequestIn,
                          db: Session = Depends(get_db), principal: Principal = Depends(get_principal)):
    require_membership(org_id, principal, db)
    require_role(require_membership(org_id, principal, db), {Role.owner, Role.admin, Role.operator})
    require_workspace_access(org_id, workspace_id, principal, db)
    request_id, approval_payload = deletion_binding(
        workspace_id=workspace_id, target_kind=body.target_kind, target_id=body.target_id,
        request_key=body.request_key, reason=body.reason,
    )
    existing = db.query(DataDeletionRequest).filter_by(
        org_id=org_id, workspace_id=workspace_id, id=request_id,
    ).one_or_none()
    if existing is not None:
        if existing.target_kind != body.target_kind or existing.target_id != body.target_id or existing.reason != body.reason:
            raise HTTPException(409, "Deletion idempotency key conflicts")
        return {"request_id": existing.id, "status": existing.status, "replayed": True}
    if body.target_kind == "agent_session_metadata":
        target = db.query(AgentSession).filter_by(id=body.target_id, org_id=org_id, workspace_id=workspace_id).with_for_update().one_or_none()
    else:
        target = db.query(ToolInvocation).filter_by(id=body.target_id, org_id=org_id, workspace_id=workspace_id).with_for_update().one_or_none()
    if target is None:
        raise HTTPException(404, "Deletion target not found in this workspace")
    if target.legal_hold:
        raise HTTPException(409, "Legal hold prevents deletion")

    # Re-check after locking the target row. This serializes concurrent requests
    # for the same target and prevents consuming two approvals for one erasure.
    existing = db.query(DataDeletionRequest).filter_by(
        org_id=org_id, workspace_id=workspace_id, id=request_id,
    ).one_or_none()
    if existing is not None:
        if existing.target_kind != body.target_kind or existing.target_id != body.target_id or existing.reason != body.reason:
            raise HTTPException(409, "Deletion idempotency key conflicts")
        return {"request_id": existing.id, "status": existing.status, "replayed": True}
    active_target_request = db.query(DataDeletionRequest).filter_by(
        org_id=org_id, workspace_id=workspace_id,
        target_kind=body.target_kind, target_id=body.target_id,
    ).filter(DataDeletionRequest.status.in_(("queued", "running", "completed", "manual_review"))).first()
    if active_target_request is not None:
        raise HTTPException(409, "A deletion request already exists for this target")
    if body.target_kind == "agent_session_metadata" and target.metadata_purged_at is not None:
        raise HTTPException(409, "Target metadata has already been erased")
    if body.target_kind == "tool_invocation_payload" and target.payload_purged_at is not None:
        raise HTTPException(409, "Target payload has already been erased")
    try:
        require_approved_action(
            db, approval_id=body.approval_id, org_id=org_id, workspace_id=workspace_id,
            action_type="client_data.delete", resource_id=request_id,
            actor_user_id=principal.user.id, expected_request_payload=approval_payload,
        )
        row = DataDeletionRequest(
            id=request_id, org_id=org_id, workspace_id=workspace_id,
            target_kind=body.target_kind, target_id=body.target_id,
            idempotency_key=request_id, reason=body.reason,
            policy_version="deletion-v1", approval_id=body.approval_id,
            requested_by=principal.user.id, status="queued",
        )
        db.add(row)
        record_event(db, org_id, principal.user.id, "data.deletion.requested", "data_deletion_request",
                     request_id, workspace_id, {"target_kind": body.target_kind, "approval_id": body.approval_id, "policy_version": "deletion-v1"})
        db.commit()
        return {"request_id": request_id, "status": "queued", "replayed": False}
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(503, "Deletion request could not be safely persisted") from None


MAX_DELETION_ATTEMPTS = 5
DELETION_RETRY_BASE_SECONDS = 30
DELETION_RETRY_MAX_SECONDS = 3600


def _erase_session_metadata(db, row, now):
    target = db.query(AgentSession).filter_by(
        id=row.target_id, org_id=row.org_id, workspace_id=row.workspace_id,
    ).with_for_update().one_or_none()
    if target is None:
        raise LookupError("TARGET_NOT_FOUND")
    if target.legal_hold:
        raise PermissionError("LEGAL_HOLD_ACTIVE")
    target.purpose = "[erased]"
    target.metadata_purged_at = target.metadata_purged_at or now
    return {
        "target_kind": row.target_kind, "target_id": row.target_id,
        "effect": "session_purpose_erased", "erased_at": target.metadata_purged_at.isoformat(),
    }


def _erase_tool_payload(db, row, now):
    target = db.query(ToolInvocation).filter_by(
        id=row.target_id, org_id=row.org_id, workspace_id=row.workspace_id,
    ).with_for_update().one_or_none()
    if target is None:
        raise LookupError("TARGET_NOT_FOUND")
    if target.legal_hold:
        raise PermissionError("LEGAL_HOLD_ACTIVE")
    target.request_payload = {}
    target.result = None
    target.payload_purged_at = target.payload_purged_at or now
    return {
        "target_kind": row.target_kind, "target_id": row.target_id,
        "effect": "tool_request_and_result_erased", "erased_at": target.payload_purged_at.isoformat(),
    }


# Adding a target requires a reviewed adapter; arbitrary table/column deletion
# is intentionally impossible.
DELETION_ADAPTERS = {
    "agent_session_metadata": _erase_session_metadata,
    "tool_invocation_payload": _erase_tool_payload,
}


def _write_deletion_receipt(row, evidence, now):
    receipt = {
        "request_id": row.id, "org_id": row.org_id, "workspace_id": row.workspace_id,
        "approval_id": row.approval_id, "requested_by": row.requested_by,
        "reason_sha256": hashlib.sha256(row.reason.encode("utf-8")).hexdigest(),
        "policy_version": row.policy_version, **evidence,
    }
    canonical = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    row.receipt_ref = f"db:{row.target_kind}:{row.target_id}"
    row.receipt_sha256 = hashlib.sha256(canonical).hexdigest()
    row.status = "completed"
    row.completed_at = now
    row.next_attempt_at = None
    row.last_error_code = None


def process_deletion_requests(session_factory, *, limit: int = 20) -> int:
    """Process registered adapters under the active workspace lease.

    Target mutation, receipt digest and audit event commit atomically. Transient
    failures use bounded exponential backoff and enter manual review after five
    attempts. External stores are not implied by this local receipt.
    """
    processed = 0
    for _ in range(min(max(limit, 1), 100)):
        request_id = None
        try:
            with session_factory() as db:
                now = datetime.now(timezone.utc)
                row = (
                    db.query(DataDeletionRequest)
                    .filter(
                        DataDeletionRequest.status == "queued",
                        or_(
                            DataDeletionRequest.next_attempt_at.is_(None),
                            DataDeletionRequest.next_attempt_at <= now,
                        ),
                    )
                    .order_by(DataDeletionRequest.created_at, DataDeletionRequest.id)
                    .with_for_update(skip_locked=True).first()
                )
                if row is None:
                    break
                request_id = row.id
                row.status = "running"
                row.attempts += 1
                row.last_attempt_at = now
                adapter = DELETION_ADAPTERS.get(row.target_kind)
                if adapter is None:
                    row.status = "manual_review"
                    row.last_error_code = "DELETION_ADAPTER_NOT_REGISTERED"
                else:
                    try:
                        evidence = adapter(db, row, now)
                    except PermissionError as exc:
                        row.status = "manual_review"
                        row.last_error_code = "LEGAL_HOLD_ACTIVE" if str(exc) == "LEGAL_HOLD_ACTIVE" else "DELETION_POLICY_BLOCKED"
                    except LookupError:
                        row.status = "manual_review"
                        row.last_error_code = "TARGET_NOT_FOUND"
                    else:
                        _write_deletion_receipt(row, evidence, now)
                record_event(
                    db, row.org_id, None,
                    "data.deletion.completed" if row.status == "completed" else "data.deletion.manual_review",
                    "data_deletion_request", row.id, row.workspace_id,
                    {
                        "target_kind": row.target_kind, "receipt_ref": row.receipt_ref,
                        "receipt_sha256": row.receipt_sha256, "status": row.status,
                        "attempt": row.attempts, "reason_code": row.last_error_code,
                    },
                )
                db.commit()
                processed += 1
        except Exception:
            if request_id is None:
                raise
            # The target transaction rolled back. Record one failed attempt in
            # a fresh workspace-scoped transaction without persisting exception text.
            with session_factory() as recovery_db:
                row = recovery_db.query(DataDeletionRequest).filter_by(
                    id=request_id,
                ).with_for_update().one_or_none()
                if row is None:
                    raise
                # A commit may have succeeded even if the client lost its
                # acknowledgement. Never turn a committed receipt back into
                # a retry/manual-review state.
                if row.status != "queued":
                    recovery_db.rollback()
                    processed += 1
                    continue
                row.attempts += 1
                row.last_attempt_at = datetime.now(timezone.utc)
                row.last_error_code = "DELETION_STEP_FAILED"
                if row.attempts >= MAX_DELETION_ATTEMPTS:
                    row.status = "manual_review"
                    row.next_attempt_at = None
                    record_event(
                        recovery_db, row.org_id, None, "data.deletion.manual_review",
                        "data_deletion_request", row.id, row.workspace_id,
                        {"target_kind": row.target_kind, "status": row.status,
                         "attempt": row.attempts, "reason_code": row.last_error_code},
                    )
                else:
                    delay = min(
                        DELETION_RETRY_BASE_SECONDS * (2 ** (row.attempts - 1)),
                        DELETION_RETRY_MAX_SECONDS,
                    )
                    row.status = "queued"
                    row.next_attempt_at = row.last_attempt_at + timedelta(seconds=delay)
                    record_event(
                        recovery_db, row.org_id, None, "data.deletion.retry_scheduled",
                        "data_deletion_request", row.id, row.workspace_id,
                        {"target_kind": row.target_kind, "attempt": row.attempts,
                         "retry_delay_seconds": delay, "reason_code": row.last_error_code},
                    )
                recovery_db.commit()
                processed += 1
    return processed
