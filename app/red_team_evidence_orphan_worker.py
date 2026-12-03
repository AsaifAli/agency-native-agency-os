"""Workspace-capability-scoped ingestion of private object inventory pages."""
from __future__ import annotations

import uuid
from typing import Callable, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session


SessionFactory = Callable[[], Session]
_MAX_PAGE_SIZE = 1000


def _validate_cursor(cursor: object, *, name: str) -> dict:
    if not isinstance(cursor, dict) or set(cursor) != {"key_marker", "version_marker", "offset"}:
        raise ValueError(f"{name} must contain key_marker, version_marker, and offset")
    key_marker = cursor["key_marker"]
    version_marker = cursor["version_marker"]
    offset = cursor["offset"]
    for value in (key_marker, version_marker):
        if value is not None and (
            not isinstance(value, str) or not value or len(value) > 1024
            or any(ord(char) < 33 or ord(char) > 126 for char in value)
        ):
            raise ValueError(f"{name} contains an invalid provider marker")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"{name} contains an invalid offset")
    if key_marker is not None and offset != 0:
        raise ValueError(f"{name} cannot mix S3 markers with offset pagination")
    if version_marker is not None and key_marker is None:
        raise ValueError(f"{name} version marker requires a key marker")
    return {"key_marker": key_marker, "version_marker": version_marker, "offset": offset}


def _validate_scope_id(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a canonical UUID")
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a canonical UUID") from None
    return value


def _validate_version(version: object) -> dict:
    artifact_id = getattr(version, "artifact_id", None)
    object_version = getattr(version, "object_version", None)
    is_delete_marker = getattr(version, "is_delete_marker", None)
    try:
        artifact_id = _validate_scope_id(artifact_id, "artifact_id")
    except ValueError:
        raise ValueError("invalid provider inventory version") from None
    if (
        not isinstance(object_version, str)
        or not 1 <= len(object_version) <= 256
        or object_version == "null"
        or any(ord(char) < 33 or ord(char) > 126 for char in object_version)
        or not isinstance(is_delete_marker, bool)
    ):
        raise ValueError("invalid provider inventory version")
    return {
        "artifact_id": artifact_id,
        "object_version_token": object_version,
        "is_delete_marker": is_delete_marker,
    }


def record_orphan_inventory_page(
    *,
    scoped_session_factory: SessionFactory,
    org_id: str,
    workspace_id: str,
    versions: Sequence[object],
    expected_cursor: dict | None = None,
    next_cursor: dict | None = None,
    is_complete: bool = False,
) -> dict[str, int]:
    """Atomically record one bounded page and advance its workspace cursor.

    The transaction locks the current scan state, rejects stale cursors, records
    exact provider versions through a SECURITY DEFINER RPC, and advances the
    cursor before one commit. A retry after a crash therefore cannot double-count
    a page whose cursor was already advanced.
    """
    _validate_scope_id(org_id, "org_id")
    _validate_scope_id(workspace_id, "workspace_id")
    if not isinstance(versions, (list, tuple)) or len(versions) > _MAX_PAGE_SIZE:
        raise ValueError("provider inventory page must contain at most 1000 versions")
    validated = [_validate_version(version) for version in versions]
    if expected_cursor is None or next_cursor is None:
        raise ValueError("expected_cursor and next_cursor are required")
    expected = _validate_cursor(expected_cursor, name="expected_cursor")
    following = _validate_cursor(next_cursor, name="next_cursor")
    if not isinstance(is_complete, bool):
        raise ValueError("is_complete must be a boolean")

    with scoped_session_factory() as db:
        try:
            rows = db.execute(text("""
                SELECT * FROM agency_os_private.load_red_team_evidence_inventory_scan()
            """)).mappings().all()
            if len(rows) != 1:
                raise RuntimeError("workspace inventory scan state is unavailable")
            current = rows[0]
            actual = {
                "key_marker": current["key_marker"],
                "version_marker": current["version_marker"],
                "offset": current["offset_value"],
            }
            if actual != expected:
                raise RuntimeError("inventory cursor changed; page must be fetched again")

            recorded = 0
            for item in validated:
                accepted = db.execute(text("""
                    SELECT agency_os_private.record_red_team_evidence_orphan_candidate(
                        :artifact_id, :object_version_token, :is_delete_marker
                    )
                """), item).scalar_one()
                if accepted is not True:
                    raise RuntimeError(
                        "orphan candidate was not accepted by the workspace capability"
                    )
                recorded += 1

            advanced = db.execute(text("""
                SELECT agency_os_private.advance_red_team_evidence_inventory_scan(
                    :expected_key_marker, :expected_version_marker, :expected_offset,
                    :next_key_marker, :next_version_marker, :next_offset,
                    :version_count, :is_complete
                )
            """), {
                "expected_key_marker": expected["key_marker"],
                "expected_version_marker": expected["version_marker"],
                "expected_offset": expected["offset"],
                "next_key_marker": following["key_marker"],
                "next_version_marker": following["version_marker"],
                "next_offset": following["offset"],
                "version_count": len(validated),
                "is_complete": is_complete,
            }).scalar_one()
            if advanced is not True:
                raise RuntimeError("inventory cursor changed while recording provider page")
            db.commit()
        except Exception:
            db.rollback()
            raise

    return {"observed": len(validated), "recorded": recorded}
