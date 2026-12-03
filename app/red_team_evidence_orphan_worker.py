"""Workspace-capability-scoped ingestion of private object inventory pages."""
from __future__ import annotations

import uuid
from typing import Callable, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session


def record_orphan_inventory_page(
    *,
    scoped_session_factory: Callable[[], Session],
    org_id: str,
    workspace_id: str,
    versions: Sequence[object],
) -> dict[str, int]:
    """Persist non-indexed exact provider versions via a capability-checked RPC."""
    for value, label in ((org_id, "org_id"), (workspace_id, "workspace_id")):
        try:
            uuid.UUID(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{label} must be a UUID") from exc
    if not isinstance(versions, (list, tuple)) or len(versions) > 1000:
        raise ValueError("provider inventory page must contain at most 1000 versions")

    observed = 0
    recorded = 0
    for version in versions:
        artifact_id = getattr(version, "artifact_id", None)
        object_version = getattr(version, "object_version", None)
        is_delete_marker = getattr(version, "is_delete_marker", None)
        try:
            uuid.UUID(artifact_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("invalid provider inventory version") from exc
        if (
            not isinstance(object_version, str)
            or not 1 <= len(object_version) <= 256
            or any(ord(char) < 33 or ord(char) > 126 for char in object_version)
            or not isinstance(is_delete_marker, bool)
        ):
            raise ValueError("invalid provider inventory version")

        with scoped_session_factory() as db:
            result = db.execute(
                text("""
                    SELECT agency_os_private.record_red_team_evidence_orphan_candidate(
                        :artifact_id, :object_version_token, :is_delete_marker
                    )
                """),
                {
                    "artifact_id": str(uuid.UUID(artifact_id)),
                    "object_version_token": object_version,
                    "is_delete_marker": is_delete_marker,
                },
            ).scalar_one()
            if result is not True:
                raise RuntimeError(
                    "orphan candidate was not recorded; workspace capability or index check failed"
                )
            db.commit()
        observed += 1
        recorded += 1

    return {"observed": observed, "recorded": recorded}
