"""Workspace-capability-scoped ingestion of private object inventory pages."""

from __future__ import annotations

import uuid
from typing import Callable, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.artifact_storage import PrivateObjectStorage


def _validated_inventory_versions(versions: Sequence[object]) -> list[dict[str, object]]:
    if not isinstance(versions, (list, tuple)) or len(versions) > 1000:
        raise ValueError("provider inventory page must contain at most 1000 versions")

    validated: list[dict[str, object]] = []
    for version in versions:
        artifact_id = getattr(version, "artifact_id", None)
        object_version = getattr(version, "object_version", None)
        is_delete_marker = getattr(version, "is_delete_marker", None)
        try:
            normalized_artifact_id = str(uuid.UUID(artifact_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("invalid provider inventory version") from exc
        if (
            not isinstance(object_version, str)
            or not 1 <= len(object_version) <= 256
            or any(ord(char) < 33 or ord(char) > 126 for char in object_version)
            or not isinstance(is_delete_marker, bool)
        ):
            raise ValueError("invalid provider inventory version")
        validated.append({
            "artifact_id": normalized_artifact_id,
            "object_version_token": object_version,
            "is_delete_marker": is_delete_marker,
        })
    return validated


def record_orphan_inventory_page(
    *,
    scoped_session_factory: Callable[[], Session],
    org_id: str,
    workspace_id: str,
    versions: Sequence[object],
    expected_key_marker: str | None = None,
    expected_version_marker: str | None = None,
    expected_offset: int = 0,
    next_key_marker: str | None = None,
    next_version_marker: str | None = None,
    next_offset: int = 0,
    is_complete: bool | None = None,
) -> dict[str, int]:
    """Record one page and its cursor in one transaction under the active workspace capability."""
    for value, label in ((org_id, "org_id"), (workspace_id, "workspace_id")):
        try:
            uuid.UUID(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{label} must be a UUID") from exc

    validated = _validated_inventory_versions(versions)
    if isinstance(expected_offset, bool) or not isinstance(expected_offset, int) or expected_offset < 0:
        raise ValueError("expected_offset must be a non-negative integer")
    if is_complete is not None and not isinstance(is_complete, bool):
        raise ValueError("is_complete must be a boolean")
    if isinstance(next_offset, bool) or not isinstance(next_offset, int) or next_offset < 0:
        raise ValueError("next_offset must be a non-negative integer")
    if is_complete is True and (
        next_key_marker is not None or next_version_marker is not None or next_offset != 0
    ):
        raise ValueError("complete inventory page must clear all continuation markers")
    if is_complete is False and (
        next_key_marker is None and next_version_marker is None and next_offset <= expected_offset
    ):
        raise ValueError("incomplete inventory page must advance its continuation cursor")

    with scoped_session_factory() as db:
        for item in validated:
            result = db.execute(
                text("""
                    SELECT agency_os_private.record_red_team_evidence_orphan_candidate(
                        :artifact_id, :object_version_token, :is_delete_marker
                    )
                """),
                item,
            ).scalar_one()
            if result is not True:
                raise RuntimeError(
                    "orphan candidate was not recorded; workspace capability or index check failed"
                )

        if is_complete is not None:
            advanced = db.execute(
                text("""
                    SELECT agency_os_private.advance_red_team_evidence_inventory_scan(
                        :expected_key_marker, :expected_version_marker, :expected_offset,
                        :next_key_marker, :next_version_marker, :next_offset,
                        :version_count, :is_complete
                    )
                """),
                {
                    "expected_key_marker": expected_key_marker,
                    "expected_version_marker": expected_version_marker,
                    "expected_offset": expected_offset,
                    "next_key_marker": next_key_marker,
                    "next_version_marker": next_version_marker,
                    "next_offset": next_offset,
                    "version_count": len(validated),
                    "is_complete": is_complete,
                },
            ).scalar_one()
            if advanced is not True:
                raise RuntimeError("inventory cursor changed; page was not committed")

        db.commit()

    return {"observed": len(validated), "recorded": len(validated)}


def scan_red_team_evidence_inventory_in_scoped_workspace(
    *,
    scoped_session_factory: Callable[[], Session],
    storage: PrivateObjectStorage,
    org_id: str,
    workspace_id: str,
    limit: int = 1000,
) -> dict[str, int | bool]:
    """Fetch and atomically commit one bounded provider inventory page."""
    for value, label in ((org_id, "org_id"), (workspace_id, "workspace_id")):
        try:
            uuid.UUID(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{label} must be a UUID") from exc
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    if storage is None:
        raise ValueError("a private evidence storage provider is required")

    with scoped_session_factory() as db:
        rows = db.execute(
            text("SELECT * FROM agency_os_private.load_red_team_evidence_inventory_scan()")
        ).mappings().all()
        if len(rows) > 1:
            raise RuntimeError("workspace inventory scan state is not unique")
        cursor = dict(rows[0]) if rows else {
            "key_marker": None,
            "version_marker": None,
            "offset_value": 0,
            "status": "ready",
        }
        db.commit()

    if cursor["status"] == "complete":
        return {"pages": 0, "observed": 0, "recorded": 0, "complete": True}

    with scoped_session_factory() as db:
        renewed = db.execute(
            text("SELECT agency_os_private.renew_worker_maintenance_scope(300)")
        ).scalar_one()
        db.commit()
        if renewed is not True:
            raise RuntimeError("inventory scan workspace lease expired")

    expected_key = cursor["key_marker"]
    expected_version = cursor["version_marker"]
    expected_offset = cursor["offset_value"]
    page = storage.list_private_versions_page(
        org_id=org_id,
        workspace_id=workspace_id,
        limit=limit,
        key_marker=expected_key,
        version_marker=expected_version,
        offset=expected_offset,
    )
    versions = getattr(page, "versions", None)
    complete = getattr(page, "is_complete", None)
    if not isinstance(complete, bool):
        raise RuntimeError("provider returned an invalid inventory page")
    next_key = getattr(page, "next_key_marker", None)
    next_version = getattr(page, "next_version_marker", None)
    next_offset = getattr(page, "next_offset", None)
    if complete:
        next_key, next_version, next_offset = None, None, 0
    elif next_offset is None:
        next_offset = expected_offset

    result = record_orphan_inventory_page(
        scoped_session_factory=scoped_session_factory,
        org_id=org_id,
        workspace_id=workspace_id,
        versions=versions,
        expected_key_marker=expected_key,
        expected_version_marker=expected_version,
        expected_offset=expected_offset,
        next_key_marker=next_key,
        next_version_marker=next_version,
        next_offset=next_offset,
        is_complete=complete,
    )
    return {
        "pages": 1,
        "observed": result["observed"],
        "recorded": result["recorded"],
        "complete": complete,
    }
