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
            if current["org_id"] != org_id or current["workspace_id"] != workspace_id:
                raise RuntimeError("inventory cursor workspace capability mismatch")
            if actual != expected:
                raise RuntimeError("inventory cursor changed; page must be fetched again")
            if current["status"] == "complete":
                raise RuntimeError("inventory scan is already complete")
            if is_complete and following != {
                "key_marker": None, "version_marker": None, "offset": 0,
            }:
                raise ValueError("a completed inventory cursor must be empty")
            if not is_complete and following == expected:
                raise ValueError("an incomplete inventory cursor must advance")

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



def scan_red_team_evidence_inventory_in_scoped_workspace(
    *,
    scoped_session_factory: SessionFactory,
    storage,
    org_id: str,
    workspace_id: str,
    limit: int = 100,
) -> dict[str, int | bool]:
    """Fetch and atomically commit one provider inventory page for this workspace.

    Provider I/O happens outside database transactions. The worker capability is
    renewed before the external call; page persistence then reloads and compares
    the cursor so concurrent/replayed pages fail closed.
    """
    _validate_scope_id(org_id, "org_id")
    _validate_scope_id(workspace_id, "workspace_id")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    if storage is None or not callable(getattr(storage, "list_private_versions_page", None)):
        raise ValueError("a private version-inventory provider is required")

    with scoped_session_factory() as db:
        rows = db.execute(text("""
            SELECT * FROM agency_os_private.load_red_team_evidence_inventory_scan()
        """)).mappings().all()
        if len(rows) != 1:
            raise RuntimeError("workspace inventory scan state is unavailable")
        current = rows[0]
        if current["org_id"] != org_id or current["workspace_id"] != workspace_id:
            raise RuntimeError("inventory cursor workspace capability mismatch")
        cursor = {
            "key_marker": current["key_marker"],
            "version_marker": current["version_marker"],
            "offset": current["offset_value"],
        }
        if current["status"] == "complete":
            db.commit()
            return {"pages": 0, "observed": 0, "recorded": 0, "complete": True}
        db.commit()

    with scoped_session_factory() as db:
        renewed = db.execute(text(
            "SELECT agency_os_private.renew_worker_maintenance_scope(300)"
        )).scalar_one()
        db.commit()
        if renewed is not True:
            raise RuntimeError("inventory scan workspace capability expired")

    _renew_orphan_inventory_lease(scoped_session_factory)
    page = storage.list_private_versions_page(
        org_id=org_id,
        workspace_id=workspace_id,
        limit=limit,
        key_marker=cursor["key_marker"],
        version_marker=cursor["version_marker"],
        offset=cursor["offset"],
    )
    if not isinstance(getattr(page, "is_complete", None), bool):
        raise RuntimeError("provider inventory page has no completeness result")
    versions = getattr(page, "versions", None)
    if not isinstance(versions, (list, tuple)):
        raise RuntimeError("provider inventory page has invalid versions")
    if page.is_complete:
        following = {"key_marker": None, "version_marker": None, "offset": 0}
    else:
        next_offset = getattr(page, "next_offset", None)
        next_key = getattr(page, "next_key_marker", None)
        next_version = getattr(page, "next_version_marker", None)
        if next_offset is not None:
            following = {
                "key_marker": None, "version_marker": None, "offset": next_offset,
            }
        else:
            following = {
                "key_marker": next_key,
                "version_marker": next_version,
                "offset": 0,
            }

    result = record_orphan_inventory_page(
        scoped_session_factory=scoped_session_factory,
        org_id=org_id,
        workspace_id=workspace_id,
        versions=versions,
        expected_cursor=cursor,
        next_cursor=following,
        is_complete=page.is_complete,
    )
    return {
        "pages": 1,
        **result,
        "complete": page.is_complete,
    }



def load_orphan_inventory_cursor(
    *, scoped_session_factory: SessionFactory,
) -> dict:
    """Load or initialize the current workspace's durable inventory cursor."""
    with scoped_session_factory() as db:
        rows = db.execute(text(
            "SELECT * FROM agency_os_private.load_red_team_evidence_inventory_scan()"
        )).mappings().all()
        if len(rows) != 1:
            db.rollback()
            raise RuntimeError("workspace inventory scan state is unavailable")
        row = rows[0]
        result = {
            "org_id": row["org_id"],
            "workspace_id": row["workspace_id"],
            "key_marker": row["key_marker"],
            "version_marker": row["version_marker"],
            "offset": row["offset_value"],
            "status": row["status"],
            "page_count": row["page_count"],
            "version_count": row["version_count"],
            "completed_at": row["completed_at"],
        }
        db.commit()
        return result


def _renew_orphan_inventory_lease(
    scoped_session_factory: SessionFactory,
) -> None:
    """Renew the active workspace capability immediately before provider I/O."""
    with scoped_session_factory() as db:
        renewed = db.execute(text(
            "SELECT agency_os_private.renew_worker_maintenance_scope(300)"
        )).scalar_one()
        db.commit()
        if renewed is not True:
            raise RuntimeError("inventory scan workspace capability expired")


def reconcile_orphan_inventory_page(
    *,
    scoped_session_factory: SessionFactory,
    storage,
    org_id: str,
    workspace_id: str,
    limit: int = 100,
) -> dict[str, int | bool | str]:
    """Fetch one provider page and atomically persist candidates plus cursor."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    org_id = _validate_scope_id(org_id, "org_id")
    workspace_id = _validate_scope_id(workspace_id, "workspace_id")
    cursor = load_orphan_inventory_cursor(
        scoped_session_factory=scoped_session_factory,
    )
    if cursor.get("org_id") != org_id or cursor.get("workspace_id") != workspace_id:
        raise RuntimeError("inventory cursor workspace capability mismatch")
    if cursor["status"] == "complete":
        return {
            "observed": 0, "recorded": 0, "complete": True,
            "status": "complete",
        }
    expected = {
        "key_marker": cursor["key_marker"],
        "version_marker": cursor["version_marker"],
        "offset": cursor["offset"],
    }
    page = storage.list_private_versions_page(
        org_id=org_id,
        workspace_id=workspace_id,
        limit=limit,
        key_marker=expected["key_marker"],
        version_marker=expected["version_marker"],
        offset=expected["offset"],
    )
    if not isinstance(page.is_complete, bool):
        raise RuntimeError("provider inventory page has no completeness result")
    if not isinstance(page.versions, (list, tuple)) or len(page.versions) > _MAX_PAGE_SIZE:
        raise RuntimeError("provider inventory page exceeds its bounded contract")
    if page.is_complete:
        next_cursor = {"key_marker": None, "version_marker": None, "offset": 0}
    elif page.next_offset is not None:
        next_cursor = _validate_cursor({
            "key_marker": None, "version_marker": None, "offset": page.next_offset,
        }, name="next_cursor")
    else:
        next_cursor = _validate_cursor({
            "key_marker": page.next_key_marker,
            "version_marker": page.next_version_marker,
            "offset": 0,
        }, name="next_cursor")
    if not page.is_complete and next_cursor == expected:
        raise RuntimeError("provider inventory page did not advance its cursor")
    result = record_orphan_inventory_page(
        scoped_session_factory=scoped_session_factory,
        org_id=org_id,
        workspace_id=workspace_id,
        versions=page.versions,
        expected_cursor=expected,
        next_cursor=next_cursor,
        is_complete=page.is_complete,
    )
    return {**result, "complete": page.is_complete, "status": "complete" if page.is_complete else "scanning"}
