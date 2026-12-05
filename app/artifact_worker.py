"""Workspace-scoped artifact worker adapter and completion repository.

The module loads minimal artifact metadata through PostgreSQL capabilities,
executes operations only through explicitly injected provider adapters, and
commits terminal effects through exact outbox-attempt RPCs. It deliberately
accepts an already-scoped session factory so callers cannot bypass the
workspace capability established by scoped_worker_workspace_session_factory.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.outbox_service import OutboxMessage
from app.artifact_processing import process_artifact_operation
from app.data_protection import DataProtectionBlocked, sanitize_text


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
    outbox_event_id: str
    attempts: int




def _contains_unsanitized_text(value: str) -> bool:
    try:
        sanitized, _counts = sanitize_text(value)
    except DataProtectionBlocked:
        return True
    return sanitized != value

class PostgresArtifactLifecycleRepository:
    """Commit external artifact effects through exact-lease PostgreSQL RPCs."""

    def __init__(self, session_factory) -> None:
        if not callable(session_factory):
            raise ValueError("a scoped artifact worker session factory is required")
        self._session_factory = session_factory

    @staticmethod
    def _lease_identity(context) -> tuple[str, int]:
        event_id = getattr(context, "outbox_event_id", None)
        attempts = getattr(context, "attempts", None)
        if (
            not isinstance(event_id, str) or not event_id
            or len(event_id) > 36
            or isinstance(attempts, bool) or not isinstance(attempts, int)
            or attempts < 1
        ):
            raise ArtifactWorkerCapabilityError(
                "Artifact completion requires its exact outbox lease identity"
            )
        return event_id, attempts

    def mark_scan_result(self, context, evidence) -> None:
        required = {
            "status", "scanner", "version", "object_version", "sha256", "byte_size",
            "content_inspection_status", "extracted_text", "extracted_text_sha256",
            "redaction_counts", "content_parser", "content_parser_version",
        }
        if not isinstance(evidence, dict) or set(evidence) != required:
            raise ArtifactWorkerCapabilityError("Invalid artifact scan completion evidence")
        event_id, attempts = self._lease_identity(context)
        if (
            evidence["status"] not in {"clean", "infected"}
            or not isinstance(evidence["scanner"], str)
            or not evidence["scanner"].strip()
            or not isinstance(evidence["version"], str)
            or not evidence["version"].strip()
            or evidence["object_version"] != context.object_version
            or evidence["sha256"] != context.sha256
            or isinstance(evidence["byte_size"], bool)
            or not isinstance(evidence["byte_size"], int)
            or evidence["byte_size"] != context.byte_size
            or evidence["content_inspection_status"] not in {"inspected", "unsupported", "blocked", "failed"}
            or (
                evidence["content_inspection_status"] == "inspected"
                and (
                    not isinstance(evidence["extracted_text"], str)
                    or not evidence["extracted_text"]
                    or len(evidence["extracted_text"]) > 200000
                    or not isinstance(evidence["extracted_text_sha256"], str)
                    or re.fullmatch(r"[a-f0-9]{64}", evidence["extracted_text_sha256"]) is None
                    or hashlib.sha256(evidence["extracted_text"].encode("utf-8")).hexdigest() != evidence["extracted_text_sha256"]
                    or _contains_unsanitized_text(evidence["extracted_text"])
                )
            )
            or (
                evidence["content_inspection_status"] != "inspected"
                and (evidence["extracted_text"] is not None or evidence["extracted_text_sha256"] is not None)
            )
            or not isinstance(evidence["redaction_counts"], dict)
            or len(evidence["redaction_counts"]) > 16
            or any(
                key not in {"EMAIL", "PHONE", "GOVERNMENT_ID", "PAYMENT_CARD", "IBAN"}
                or not isinstance(value, int) or isinstance(value, bool)
                or value < 0 or value > 1000000
                for key, value in evidence["redaction_counts"].items()
            )
            or not isinstance(evidence["content_parser"], str)
            or not evidence["content_parser"] or len(evidence["content_parser"]) > 100
            or not isinstance(evidence["content_parser_version"], str)
            or not evidence["content_parser_version"] or len(evidence["content_parser_version"]) > 100
        ):
            raise ArtifactWorkerCapabilityError(
                "Artifact scan completion evidence does not match its leased context"
            )
        with self._session_factory() as db:
            completed = db.execute(
                text("""
                    SELECT agency_os_private.complete_artifact_scan_with_inspection(
                        :event_id, :attempt, :scan_status, :scanner_name,
                        :scanner_version, :object_version, :sha256, :byte_size,
                        :content_status, :extracted_text, :extracted_sha256,
                        CAST(:redaction_counts AS jsonb), :parser_name, :parser_version,
                        :org_id, :workspace_id, :artifact_id
                    )
                """),
                {
                    "event_id": event_id,
                    "attempt": attempts,
                    "scan_status": evidence["status"],
                    "scanner_name": evidence["scanner"],
                    "scanner_version": evidence["version"],
                    "object_version": evidence["object_version"],
                    "sha256": evidence["sha256"],
                    "byte_size": evidence["byte_size"],
                    "content_status": evidence["content_inspection_status"],
                    "extracted_text": evidence["extracted_text"],
                    "extracted_sha256": evidence["extracted_text_sha256"],
                    "redaction_counts": json.dumps(evidence["redaction_counts"], separators=(",", ":")),
                    "parser_name": evidence["content_parser"],
                    "parser_version": evidence["content_parser_version"],
                    "org_id": context.org_id,
                    "workspace_id": context.workspace_id,
                    "artifact_id": context.artifact_id,
                },
            ).scalar_one()
            if completed is not True:
                raise ArtifactWorkerCapabilityError(
                    "Artifact scan completion lost its outbox lease or version fence"
                )
            db.commit()

    def mark_deleted(self, context, object_version: str) -> None:
        event_id, attempts = self._lease_identity(context)
        if (
            object_version != getattr(context, "object_version", None)
            or not isinstance(getattr(context, "sha256", None), str)
            or isinstance(getattr(context, "byte_size", None), bool)
            or not isinstance(getattr(context, "byte_size", None), int)
            or context.byte_size <= 0
        ):
            raise ArtifactWorkerCapabilityError(
                "Artifact deletion receipt does not match its leased context"
            )
        with self._session_factory() as db:
            completed = db.execute(
                text("""
                    SELECT agency_os_private.complete_artifact_delete_with_content_cleanup(
                        :event_id, :attempt, :object_version, :sha256, :byte_size,
                        :org_id, :workspace_id, :artifact_id
                    )
                """),
                {
                    "event_id": event_id,
                    "attempt": attempts,
                    "object_version": object_version,
                    "sha256": context.sha256,
                    "byte_size": context.byte_size,
                    "org_id": context.org_id,
                    "workspace_id": context.workspace_id,
                    "artifact_id": context.artifact_id,
                },
            ).scalar_one()
            if completed is not True:
                raise ArtifactWorkerCapabilityError(
                    "Artifact deletion completion lost its outbox lease or version fence"
                )
            db.commit()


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
        outbox_event_id=message.id,
        attempts=message.attempts,
    )


def create_artifact_operation_handler(*, session_factory, storage, scanner=None):
    """Build an outbox handler bound to one workspace-scoped session factory.

    The caller must provide the current workspace capability session factory.
    This factory is intentionally not registered globally until production
    storage and scanner adapters have passed their provider-specific review.
    """
    if not callable(session_factory):
        raise ValueError("a workspace-scoped artifact session factory is required")
    if storage is None:
        raise ValueError("private artifact storage must be configured before handler creation")

    def handle(message: OutboxMessage) -> None:
        with session_factory() as db:
            context = load_artifact_operation_context(db, message)
            db.commit()

        repository = PostgresArtifactLifecycleRepository(session_factory)
        process_artifact_operation(
            context,
            storage=storage,
            scanner=scanner,
            repository=repository,
        )

    return handle
