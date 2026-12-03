"""Bounded Red Team evidence reconciliation using workspace maintenance leases."""
from __future__ import annotations

from typing import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.artifact_storage import PrivateObjectStorage
from app.red_team_evidence import inspect_red_team_evidence_index_record
from app.worker_service import claim_worker_maintenance_scope


def reconcile_red_team_evidence_in_scoped_workspace(
    *,
    scoped_session_factory: Callable[[], Session],
    storage: PrivateObjectStorage,
    limit: int = 25,
) -> dict[str, int]:
    """Verify a bounded evidence batch inside an already-established workspace lease."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 25:
        raise ValueError("limit must be an integer between 1 and 25")
    if storage is None:
        raise ValueError("a private evidence storage provider is required")

    with scoped_session_factory() as db:
        rows = db.execute(
            text("""
                SELECT *
                FROM agency_os_private.list_red_team_evidence_reconciliation(:limit)
            """),
            {"limit": limit},
        ).mappings().all()
        rows = [dict(row) for row in rows]
        db.commit()

    counts = {"verified": 0, "missing": 0, "unverified": 0}
    for row in rows:
        # The runner's maintenance heartbeat renews the workspace capability;
        # renew immediately before each potentially slow object-store operation.
        with scoped_session_factory() as db:
            renewed = db.execute(
                text("SELECT agency_os_private.renew_worker_maintenance_scope(300)")
            ).scalar_one()
            db.commit()
            if renewed is not True:
                raise RuntimeError("evidence reconciliation workspace lease expired")

        outcome = inspect_red_team_evidence_index_record(storage, row)
        with scoped_session_factory() as db:
            recorded = db.execute(
                text("""
                    SELECT agency_os_private.record_red_team_evidence_reconciliation(
                        :evidence_id, :reference, :status, :error_code
                    )
                """),
                {
                    "evidence_id": row["id"],
                    "reference": row["reference"],
                    "status": outcome.status,
                    "error_code": outcome.error_code,
                },
            ).scalar_one()
            if recorded is not True:
                raise RuntimeError("evidence reconciliation lost its workspace capability")
            db.commit()
        counts[outcome.status] += 1

    return {"checked": len(rows), **counts}


def reconcile_one_red_team_evidence_workspace(
    *,
    session_factory: Callable[[], Session],
    worker_id: str,
    storage: PrivateObjectStorage,
    limit: int = 25,
    after_workspace_id: str | None = None,
) -> dict[str, int | bool | str | None]:
    """Claim one workspace, reconcile a bounded batch, then release the lease."""
    if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 160:
        raise ValueError("worker_id must contain 1-160 characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 25:
        raise ValueError("limit must be an integer between 1 and 25")

    with session_factory() as claim_db:
        capability = claim_worker_maintenance_scope(
            claim_db,
            worker_id=worker_id,
            after_workspace_id=after_workspace_id,
            lease_seconds=300,
        )
        claim_db.commit()

    if capability is None:
        return {
            "claimed": False,
            "workspace_id": None,
            "checked": 0,
            "verified": 0,
            "missing": 0,
            "unverified": 0,
        }

    from app.db import scoped_worker_workspace_session_factory

    scoped_factory = scoped_worker_workspace_session_factory(
        capability,
        session_factory=session_factory,
    )
    try:
        totals = reconcile_red_team_evidence_in_scoped_workspace(
            scoped_session_factory=scoped_factory,
            storage=storage,
            limit=limit,
        )
        return {
            "claimed": True,
            "workspace_id": capability.workspace_id,
            **totals,
        }
    finally:
        with scoped_factory() as db:
            released = db.execute(
                text("SELECT agency_os_private.release_worker_maintenance_scope()")
            ).scalar_one()
            db.commit()
            if released is not True:
                raise RuntimeError("evidence reconciliation workspace capability could not be released")
