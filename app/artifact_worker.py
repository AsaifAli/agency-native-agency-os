"""Narrow worker adapter for lease-bound artifact metadata access.

This module does not implement storage, scanning, or deletion. It deliberately
accepts an already-scoped database session so callers cannot bypass the
workspace capability established by scoped_worker_workspace_session_factory.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.outbox_service import OutboxMessage


class ArtifactWorkerCapabilityError(RuntimeError):
    """An artifact event or its database-authorized operation context is invalid."""


@dataclass(frozen=True)
class ArtifactOperationContext:
    org_id: str
    workspace_id: str
    artifact_id: str
    operation: str
    artifact_version: int
    storage_provider: str
    object_key: str
    object_version: str | None
    sha256: str | None
    byte_size: int
    media_type: str
    classification: str
    legal_hold: bool
    artifact_status: str


_EVENT_OPERATIONS = {
    "artifact.store.requested": "store",
    "artifact.scan.requested": "scan",
    "artifact.delete.requested": "delete",
}
_EXPECTED_STATES = {
    "store": "initiated",
    "scan": "scanning",
    "delete": "deleting",
}


def load_artifact_operation_context(
    db: Session,
    message: OutboxMessage,
) -> ArtifactOperationContext:
    """Load minimal artifact metadata through the active worker lease RPC.

    The caller must pass a session created by the current workspace-scoped
    worker session factory. The database independently verifies that this
    transaction owns the matching workspace capability and exact outbox lease.
    No direct Artifact ORM access is performed here.
    """
    if db.get_bind().dialect.name != "postgresql":
        raise RuntimeError("Artifact worker capability requires PostgreSQL")

    operation = _EVENT_OPERATIONS.get(getattr(message, "event_type", None))
    payload = getattr(message, "payload", None)
    if (
        operation is None
        or getattr(message, "schema_version", None) != 1
        or getattr(message, "aggregate_type", None) != "artifact"
        or not isinstance(getattr(message, "id", None), str)
        or not message.id
        or not isinstance(getattr(message, "org_id", None), str)
        or not message.org_id
        or not isinstance(getattr(message, "workspace_id", None), str)
        or not message.workspace_id
        or getattr(message, "aggregate_id", None) is None
        or not isinstance(payload, dict)
        or set(payload) != {"artifact_id", "artifact_version", "operation"}
        or payload.get("operation") != operation
        or payload.get("artifact_id") != message.aggregate_id
        or isinstance(payload.get("artifact_version"), bool)
        or not isinstance(payload.get("artifact_version"), int)
        or payload["artifact_version"] < 1
        or isinstance(getattr(message, "attempts", None), bool)
        or not isinstance(getattr(message, "attempts", None), int)
        or message.attempts < 1
    ):
        raise ArtifactWorkerCapabilityError("Invalid artifact outbox message")

    row = db.execute(
        text("""
            SELECT *
            FROM agency_os_private.read_artifact_operation_context(
                :event_id, :attempt
            )
        """),
        {"event_id": message.id, "attempt": message.attempts},
    ).mappings().one_or_none()

    if row is None:
        raise ArtifactWorkerCapabilityError(
            "Artifact worker capability did not return an operation context"
        )

    if (
        row["org_id"] != message.org_id
        or row["workspace_id"] != message.workspace_id
        or row["artifact_id"] != message.aggregate_id
        or row["operation"] != operation
        or row["artifact_version"] != payload["artifact_version"]
        or row["artifact_status"] != _EXPECTED_STATES[operation]
    ):
        raise ArtifactWorkerCapabilityError(
            "Artifact worker capability returned a mismatched scope or lifecycle version"
        )

    expected_object_key = (
        f"{message.org_id}/{message.workspace_id}/{message.aggregate_id}"
    )
    if row["object_key"] != expected_object_key:
        raise ArtifactWorkerCapabilityError(
            "Artifact worker capability returned a non-canonical tenant object key"
        )

    if (
        not isinstance(row["org_id"], str)
        or not isinstance(row["workspace_id"], str)
        or not isinstance(row["artifact_id"], str)
        or isinstance(row["artifact_version"], bool)
        or not isinstance(row["artifact_version"], int)
        or row["artifact_version"] < 1
        or not isinstance(row["storage_provider"], str)
        or not row["storage_provider"]
        or not isinstance(row["object_key"], str)
        or not row["object_key"]
        or not isinstance(row["media_type"], str)
        or not isinstance(row["classification"], str)
        or not isinstance(row["legal_hold"], bool)
        or isinstance(row["byte_size"], bool)
        or not isinstance(row["byte_size"], int)
        or row["byte_size"] < 0
    ):
        raise ArtifactWorkerCapabilityError("Artifact worker capability returned invalid metadata")

    if operation in {"scan", "delete"} and (
        not isinstance(row["object_version"], str)
        or not row["object_version"]
    ):
        raise ArtifactWorkerCapabilityError("Artifact operation lacks an exact object version")

    if operation == "scan" and (
        not isinstance(row["sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", row["sha256"]) is None
        or row["byte_size"] <= 0
    ):
        raise ArtifactWorkerCapabilityError("Artifact scan context lacks exact content evidence")

    if operation == "delete" and row["legal_hold"] is True:
        raise ArtifactWorkerCapabilityError("Artifact is protected by legal hold")

    return ArtifactOperationContext(
        org_id=row["org_id"],
        workspace_id=row["workspace_id"],
        artifact_id=row["artifact_id"],
        operation=row["operation"],
        artifact_version=row["artifact_version"],
        storage_provider=row["storage_provider"],
        object_key=row["object_key"],
        object_version=row["object_version"],
        sha256=row["sha256"],
        byte_size=row["byte_size"],
        media_type=row["media_type"],
        classification=row["classification"],
        legal_hold=row["legal_hold"],
        artifact_status=row["artifact_status"],
    )
