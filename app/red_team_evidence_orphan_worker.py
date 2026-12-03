"""Workspace-capability-scoped, page-atomic private object inventory ingestion."""
from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Callable, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session


def _validated_cursor(value: Mapping[str, object], *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a cursor mapping")
    key_marker = value.get("key_marker")
    version_marker = value.get("version_marker")
    offset = value.get("offset")
    for marker, marker_label in (
        (key_marker, "key_marker"),
        (version_marker, "version_marker"),
    ):
        if marker is not None and (
            not isinstance(marker, str)
            or len(marker) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in marker)
        ):
            raise ValueError(f"{label}.{marker_label} is invalid")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"{label}.offset must be a non-negative integer")
    return {
        "key_marker": key_marker,
        "version_marker": version_marker,
        "offset": offset,
    }


def _validated_inventory_versions(versions: Sequence[object]) -> list[dict[str, object]]:
    if not isinstance(versions, (list, tuple)) or len(versions) > 1000:
        raise ValueError("provider inventory page must contain at most 1000 versions")

    validated: list[dict[str, object]] = []
    for version in versions:
        artifact_id = getattr(version, "artifact_id", None)
        object_version = getattr(version, "object_version", None)
        is_delete_marker = getattr(version, "is_delete_marker", None)
        try:
            canonical_artifact_id = str(uuid.UUID(artifact_id))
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
            "artifact_id": canonical_artifact_id,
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
    expected_cursor: Mapping[str, object],
    next_cursor: Mapping[str, object],
    is_complete: bool = False,
) -> dict[str, int]:
    """Atomically persist a page's candidates and advance its durable cursor.

    The cursor read locks the active worker capability row for the duration of
    this transaction. Candidate observations and cursor advancement therefore
    commit together. A stale/replayed page is rejected before candidate writes.
    """
    for value, label in ((org_id, "org_id"), (workspace_id, "workspace_id")):
        try:
            canonical = str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{label} must be a UUID") from exc
        if canonical != value.lower():
            raise ValueError(f"{label} must use canonical UUID formatting")

    expected = _validated_cursor(expected_cursor, label="expected_cursor")
    following = _validated_cursor(next_cursor, label="next_cursor")
    if not isinstance(is_complete, bool):
        raise ValueError("is_complete must be a boolean")
    if is_complete and (
        following["key_marker"] is not None
        or following["version_marker"] is not None
        or following["offset"] != 0
    ):
        raise ValueError("a completed inventory cursor must be empty")
    if not is_complete and (
        following["key_marker"] is None
        and following["version_marker"] is None
        and following["offset"] == 0
    ):
        raise ValueError("an incomplete inventory cursor must advance")
    validated_versions = _validated_inventory_versions(versions)

    with scoped_session_factory() as db:
        try:
            cursor_rows = db.execute(text("""
                SELECT *
                FROM agency_os_private.load_red_team_evidence_inventory_scan()
            """)).mappings().all()
            if len(cursor_rows) != 1:
                raise RuntimeError("workspace inventory cursor could not be loaded")
            current = dict(cursor_rows[0])
            if (
                current.get("org_id") != org_id
                or current.get("workspace_id") != workspace_id
            ):
                raise RuntimeError("inventory cursor workspace capability mismatch")
            actual = {
                "key_marker": current.get("key_marker"),
                "version_marker": current.get("version_marker"),
                "offset": current.get("offset_value"),
            }
            if actual != expected:
                raise RuntimeError("inventory cursor changed; stale page rejected")
            if current.get("status") == "complete":
                raise RuntimeError("inventory scan is already complete")

            for version in validated_versions:
                recorded = db.execute(
                    text("""
                        SELECT agency_os_private.record_red_team_evidence_orphan_candidate(
                            :artifact_id, :object_version_token, :is_delete_marker
                        )
                    """),
                    version,
                ).scalar_one()
                if recorded is not True:
                    raise RuntimeError(
                        "orphan candidate was not recorded; workspace capability or index check failed"
                    )

            advanced = db.execute(
                text("""
                    SELECT agency_os_private.advance_red_team_evidence_inventory_scan(
                        :expected_key_marker, :expected_version_marker, :expected_offset,
                        :next_key_marker, :next_version_marker, :next_offset,
                        :version_count, :is_complete
                    )
                """),
                {
                    "expected_key_marker": expected["key_marker"],
                    "expected_version_marker": expected["version_marker"],
                    "expected_offset": expected["offset"],
                    "next_key_marker": following["key_marker"],
                    "next_version_marker": following["version_marker"],
                    "next_offset": following["offset"],
                    "version_count": len(validated_versions),
                    "is_complete": is_complete,
                },
            ).scalar_one()
            if advanced is not True:
                raise RuntimeError("inventory cursor changed; page transaction rejected")
            db.commit()
        except Exception:
            db.rollback()
            raise

    return {"observed": len(validated_versions), "recorded": len(validated_versions)}
