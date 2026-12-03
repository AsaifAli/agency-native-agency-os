"""Bounded Red Team evidence reconciliation using workspace maintenance leases."""
from __future__ import annotations

from typing import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.artifact_storage import PrivateObjectStorage
from app.red_team_evidence import inspect_red_team_evidence_index_record
from app.worker_service import claim_worker_maintenance_scope


def reconcile_one_red_team_evidence_workspace(
    *,
    session_factory: Callable[[], Session],
    worker_id: str,
    storage: PrivateObjectStorage,
    limit: int = 25,
    after_workspace_id: str | None = None,
) -> dict[str, int | bool | str | None]:
    """Verify a bounded evidence batch for one workspace without direct table access."""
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
    counts = {"verified": 0, "missing": 0, "unverified": 0}
    try:
        with scoped_factory() as db:
            rows = db.execute(
                text("""
                    SELECT *
                    FROM agency_os_private.list_red_team_evidence_reconciliation(:limit)
                """),
                {"limit": limit},
            ).mappings().all()
            rows = [dict(row) for row in rows]
            db.commit()

        for row in rows:
            # Renew the workspace lease before each potentially slow provider call.
            with scoped_factory() as db:
                renewed = db.execute(
                    text("SELECT agency_os_private.renew_worker_maintenance_scope(300)")
                ).scalar_one()
                db.commit()
                if renewed is not True:
                    raise RuntimeError("evidence reconciliation workspace lease expired")

            outcome = inspect_red_team_evidence_index_record(storage, row)
            with scoped_factory() as db:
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
                    raise RuntimeError("evidence reconciliation lost its workspace or row fence")
                db.commit()
            counts[outcome.status] += 1

        return {
            "claimed": True,
            "workspace_id": capability.workspace_id,
            "checked": len(rows),
            **counts,
        }
    finally:
        with scoped_factory() as db:
            released = db.execute(
                text("SELECT agency_os_private.release_worker_maintenance_scope()")
            ).scalar_one()
            db.commit()
            if released is not True:
                raise RuntimeError("evidence reconciliation workspace capability could not be released")
