"""Bounded, idempotent private artifact upload persistence."""
from __future__ import annotations

import logging
import re
import uuid

from sqlalchemy.orm import Session

from app.artifact_gateway import build_object_key
from app.artifact_storage import PrivateObjectStorage, validate_private_object_receipt
from app.artifact_operations import enqueue_artifact_operation
from app.audit import record_event
from app.models import Artifact

logger = logging.getLogger(__name__)
_REQUEST_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,120}$")
_UPLOAD_CLASSIFICATION = "synthetic"


class ArtifactUploadConflict(ValueError):
    """An idempotency key was reused for different upload content or metadata."""


def resolve_artifact_upload_classification(*, app_env: str) -> str:
    """Assign synthetic classification only in isolated development/test environments.

    Staging and production remain fail-closed until a trusted workspace/client
    classification policy is implemented. The browser never selects this value.
    """
    if not isinstance(app_env, str) or app_env.strip().lower() not in {"development", "test"}:
        raise ArtifactUploadConflict("artifact upload requires a trusted classification policy")
    return _UPLOAD_CLASSIFICATION


def _same_upload(artifact, *, upload, actor_user_id: str, classification: str) -> bool:
    return (
        artifact.created_by_principal == actor_user_id
        and artifact.original_filename == upload.filename
        and artifact.media_type == upload.media_type
        and artifact.byte_size == upload.byte_size
        and artifact.sha256 == upload.sha256
        and artifact.classification == classification
    )


def persist_uploaded_artifact(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    actor_user_id: str,
    classification: str,
    request_key: str,
    upload,
    storage: PrivateObjectStorage,
):
    """Store exact bytes, persist quarantine metadata, and enqueue scan atomically.

    Object storage is written before the SQL transaction. On a definite DB
    failure its exact version is removed; on an ambiguous commit the durable
    row is checked before cleanup. Failed cleanup is left to orphan reconciliation.
    """
    if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
        raise ArtifactUploadConflict("Idempotency-Key must contain 8-120 safe characters")
    if classification != _UPLOAD_CLASSIFICATION:
        raise ArtifactUploadConflict("artifact upload requires a server-assigned synthetic classification")
    if not isinstance(actor_user_id, str) or not actor_user_id:
        raise ArtifactUploadConflict("authenticated actor is required")
    if (
        not isinstance(upload.filename, str)
        or not isinstance(upload.media_type, str)
        or not isinstance(upload.content, bytes)
        or not upload.content
        or isinstance(upload.byte_size, bool)
        or not isinstance(upload.byte_size, int)
        or upload.byte_size != len(upload.content)
        or not isinstance(upload.sha256, str)
        or re.fullmatch(r"[a-f0-9]{64}", upload.sha256) is None
    ):
        raise ArtifactUploadConflict("inspected upload is invalid")

    artifact_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os-artifact:{org_id}:{workspace_id}:{actor_user_id}:{request_key}",
    ))
    existing = db.query(Artifact).filter_by(
        id=artifact_id, org_id=org_id, workspace_id=workspace_id,
    ).one_or_none()
    if existing is not None:
        if not _same_upload(
            existing, upload=upload, actor_user_id=actor_user_id,
            classification=classification,
        ):
            raise ArtifactUploadConflict("Idempotency-Key was reused for a different upload")
        return existing

    object_key = build_object_key(
        org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
    )
    receipt = storage.put_private(
        org_id=org_id,
        workspace_id=workspace_id,
        artifact_id=artifact_id,
        content=upload.content,
        sha256=upload.sha256,
        byte_size=upload.byte_size,
    )
    validate_private_object_receipt(
        receipt,
        expected_object_key=object_key,
        expected_sha256=upload.sha256,
        expected_byte_size=upload.byte_size,
    )

    try:
        artifact = Artifact(
            id=artifact_id,
            org_id=org_id,
            workspace_id=workspace_id,
            scope_type="workspace",
            scope_id=workspace_id,
            status="quarantined",
            classification=classification,
            storage_provider="s3",
            object_key=object_key,
            original_filename=upload.filename,
            media_type=upload.media_type,
            byte_size=upload.byte_size,
            sha256=upload.sha256,
            object_version=receipt.object_version,
            version=1,
            created_by_principal=actor_user_id,
        )
        db.add(artifact)
        db.flush()
        record_event(
            db, org_id, actor_user_id, "artifact.uploaded",
            "artifact", artifact_id, workspace_id,
            {
                "storage_provider": "s3",
                "media_type": upload.media_type,
                "byte_size": upload.byte_size,
                "sha256": upload.sha256,
                "classification": classification,
                "artifact_version": artifact.version,
            },
        )
        enqueue_artifact_operation(
            db,
            org_id=org_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            operation="scan",
            request_key="initial-upload-scan",
        )
        db.commit()
        db.refresh(artifact)
        return artifact
    except Exception:
        db.rollback()
        # A network/driver failure during COMMIT can be ambiguous. Never delete
        # an object if the matching durable row actually committed.
        persisted = None
        lookup_succeeded = False
        try:
            persisted = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one_or_none()
            lookup_succeeded = True
        except Exception:
            logger.exception("Could not reconcile artifact upload after database failure")
        if persisted is not None and _same_upload(
            persisted, upload=upload, actor_user_id=actor_user_id,
            classification=classification,
        ):
            if persisted.object_version != receipt.object_version:
                try:
                    storage.delete_private(
                        org_id=org_id, workspace_id=workspace_id,
                        artifact_id=artifact_id, object_version=receipt.object_version,
                    )
                except Exception:
                    logger.exception("Could not remove duplicate artifact object version")
            return persisted
        if lookup_succeeded:
            try:
                storage.delete_private(
                    org_id=org_id, workspace_id=workspace_id,
                    artifact_id=artifact_id, object_version=receipt.object_version,
                )
            except Exception:
                logger.exception("Artifact upload object requires orphan reconciliation")
        raise
