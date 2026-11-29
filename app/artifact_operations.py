"""Durable artifact lifecycle requests recorded through the canonical outbox.

Callers own the surrounding SQLAlchemy transaction. Update artifact metadata and
enqueue its operation in the same transaction, then commit once. Handlers run
outside that transaction and must be idempotent because outbox delivery is
at-least-once.
"""
from __future__ import annotations

import hashlib

from sqlalchemy.orm import Session

from app.auth import Principal, require_membership, require_role, require_workspace_access
from app.models import Artifact, Role, User
from app.action_policy import require_approved_action
from app.audit import record_event
from app.artifact_gateway import build_object_key
from app.telephony.models import OutboxEvent


class ArtifactOperationError(ValueError):
    """The requested artifact operation violates lifecycle or tenant policy."""


_ALLOWED_OPERATIONS = {"store", "scan", "delete"}
_DELETEABLE_STATES = {
    "initiated", "quarantined", "scanning", "available", "rejected", "failed",
}


def _idempotency_key(
    *, org_id: str, workspace_id: str, artifact_id: str,
    operation: str, request_key: str,
) -> str:
    material = "\0".join(
        (org_id, workspace_id, artifact_id, operation, request_key)
    ).encode("utf-8")
    return "artifact-op:" + hashlib.sha256(material).hexdigest()


def enqueue_artifact_operation(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    artifact_id: str,
    operation: str,
    request_key: str,
    approval_id: str | None = None,
    actor_user_id: str | None = None,
) -> OutboxEvent:
    """Persist one versioned, tenant-scoped artifact operation in the caller's transaction.

    Only workspace-scoped artifacts are accepted until canonical thread
    ownership is implemented. The event payload contains identifiers and
    metadata version only—never file bytes, credentials, or user-supplied data.
    """
    if operation not in _ALLOWED_OPERATIONS:
        raise ArtifactOperationError("unsupported artifact operation")
    if (
        not isinstance(request_key, str)
        or not request_key.strip()
        or len(request_key) > 120
    ):
        raise ArtifactOperationError("request_key must contain 1-120 characters")

    key = _idempotency_key(
        org_id=org_id,
        workspace_id=workspace_id,
        artifact_id=artifact_id,
        operation=operation,
        request_key=request_key,
    )
    if operation == "delete":
        # Authorize even idempotent replays before returning an existing event.
        # A previously accepted request must not become a workspace oracle.
        if not actor_user_id:
            raise ArtifactOperationError(
                "founder approval and authenticated actor are required for artifact deletion"
            )
        actor = db.query(User).filter_by(id=actor_user_id, active=True).one_or_none()
        if actor is None:
            raise ArtifactOperationError("active authenticated actor is required for artifact deletion")
        principal = Principal(actor)
        role = require_membership(org_id, principal, db)
        require_role(role, {Role.owner, Role.admin, Role.operator})
        require_workspace_access(org_id, workspace_id, principal, db)

    event_type = f"artifact.{operation}.requested"
    payload = {
        "artifact_id": artifact_id,
        "artifact_version": None,
        "operation": operation,
    }

    # Resolve an earlier accepted request before checking mutable artifact state.
    # A retry after the artifact transitions must return the original event.
    def existing_request() -> OutboxEvent | None:
        existing = db.query(OutboxEvent).filter_by(idempotency_key=key).one_or_none()
        if existing is not None and (
            existing.org_id != org_id
            or existing.workspace_id != workspace_id
            or existing.event_type != event_type
            or existing.aggregate_type != "artifact"
            or existing.aggregate_id != artifact_id
        ):
            raise ArtifactOperationError("idempotency key conflicts with another operation")
        return existing

    existing = existing_request()
    if existing is not None:
        return existing

    # Serialize lifecycle changes in PostgreSQL. A second caller for the same
    # artifact waits, then sees the first caller's committed state. Re-check
    # idempotency after the lock so a same-key retry returns the first event,
    # while a different-key duplicate delete/scan cannot enqueue parallel work.
    artifact = (
        db.query(Artifact)
        .filter_by(id=artifact_id, org_id=org_id, workspace_id=workspace_id)
        .with_for_update()
        .one_or_none()
    )
    if artifact is None:
        raise ArtifactOperationError("artifact does not exist in the requested workspace")
    existing = existing_request()
    if existing is not None:
        return existing
    if artifact.scope_type != "workspace" or artifact.scope_id != workspace_id:
        raise ArtifactOperationError("thread-scoped artifacts are not enabled")
    expected_object_key = build_object_key(
        org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
    )
    if operation in {"scan", "delete"} and artifact.object_key != expected_object_key:
        raise ArtifactOperationError("operation requires the canonical tenant-scoped object key")
    if operation == "store":
        if artifact.status != "initiated":
            raise ArtifactOperationError("store requires an initiated artifact")
        prior_store = (
            db.query(OutboxEvent)
            .filter_by(
                org_id=org_id,
                workspace_id=workspace_id,
                aggregate_type="artifact",
                aggregate_id=artifact_id,
                event_type="artifact.store.requested",
            )
            .first()
        )
        if prior_store is not None:
            raise ArtifactOperationError(
                "artifact already has a store operation; retry with its original request key"
            )
    if operation == "scan":
        if artifact.status != "quarantined":
            raise ArtifactOperationError("scan requires a quarantined artifact")
        if (
            not artifact.object_key
            or not artifact.object_version
            or not artifact.sha256
            or artifact.byte_size <= 0
        ):
            raise ArtifactOperationError("scan requires a versioned stored object with a digest and positive size")
    if operation == "delete":
        if artifact.legal_hold:
            raise ArtifactOperationError("artifact is protected by legal hold")
        if artifact.status not in _DELETEABLE_STATES:
            raise ArtifactOperationError("artifact is not eligible for deletion")
        if not artifact.object_key or not artifact.object_version:
            raise ArtifactOperationError("delete requires an exact stored object version")
        if not approval_id:
            raise ArtifactOperationError("founder approval is required for artifact deletion")

        # Approval consumption, artifact unavailability, audit and outbox
        # persistence all remain in the caller's single transaction.
        require_approved_action(
            db,
            approval_id=approval_id,
            org_id=org_id,
            workspace_id=workspace_id,
            action_type="resource.delete",
            resource_id=artifact_id,
            actor_user_id=actor_user_id,
            expected_request_payload={
                "artifact_id": artifact_id,
                "artifact_version": artifact.version,
                "object_version": artifact.object_version,
                "sha256": artifact.sha256,
                "operation": "delete",
            },
        )

    # State transition and outbox insert share the caller's transaction. A
    # worker can therefore never observe a committed request without the
    # corresponding lifecycle fence, and a rollback restores both records.
    if operation == "scan":
        artifact.status = "scanning"
        artifact.version += 1
    elif operation == "delete":
        artifact.status = "deleting"
        artifact.version += 1
        record_event(
            db,
            org_id,
            actor_user_id,
            "artifact.deletion_requested",
            "artifact",
            artifact_id,
            workspace_id,
            {
                "approval_id": approval_id,
                "artifact_version": artifact.version,
                "object_version": artifact.object_version,
                "sha256": artifact.sha256,
            },
        )

    payload["artifact_version"] = artifact.version
    event = OutboxEvent(
        org_id=org_id,
        workspace_id=workspace_id,
        event_type=event_type,
        schema_version=1,
        aggregate_type="artifact",
        aggregate_id=artifact_id,
        idempotency_key=key,
        payload=payload,
    )
    db.add(event)
    # Make repeated calls in the same transaction observe the same unique key.
    # The caller still controls commit/rollback.
    db.flush()
    return event
