"""Durable reconciliation of outbox health conditions into workspace alerts.

The caller owns the transaction. This module never sends notifications and
stores only fixed alert keys plus bounded numeric operational facts.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.operations_models import OperationalAlert


ALERT_KEYS = frozenset({
    "pending_age_exceeded",
    "expired_leases_detected",
    "dead_letter_threshold_exceeded",
    "exhausted_pending_detected",
})


def _non_negative_int(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _alert_facts(summary: dict) -> dict:
    if not isinstance(summary, dict):
        raise ValueError("summary must be an object")
    counts = summary.get("counts")
    if not isinstance(counts, dict):
        raise ValueError("summary counts must be an object")
    oldest_age = summary.get("oldest_pending_age_seconds")
    return {
        "oldest_pending_age_seconds": _non_negative_int(
            0 if oldest_age is None else oldest_age,
            "oldest_pending_age_seconds",
        ),
        "expired_leases": _non_negative_int(
            summary.get("expired_leases"), "expired_leases",
        ),
        "dead_letter_count": _non_negative_int(
            counts.get("dead_letter"), "counts.dead_letter",
        ),
        "exhausted_pending": _non_negative_int(
            summary.get("exhausted_pending"), "exhausted_pending",
        ),
    }


def sync_outbox_alerts(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    summary: dict,
    now: datetime | None = None,
) -> dict[str, int]:
    """Upsert currently observed alerts and resolve conditions no longer present.

    The database unique constraint is the final deduplication guard. Callers
    must commit this function's changes in the same transaction as their
    operational observation record, if one is being persisted.
    """
    if not org_id or not workspace_id:
        raise ValueError("org_id and workspace_id are required")
    if not isinstance(summary, dict) or not isinstance(summary.get("alerts"), list):
        raise ValueError("summary alerts must be a list")

    observed_list = summary["alerts"]
    if any(not isinstance(key, str) or key not in ALERT_KEYS for key in observed_list):
        raise ValueError("summary contains an unsupported alert key")
    observed = set(observed_list)
    if len(observed) != len(observed_list):
        raise ValueError("summary contains duplicate alert keys")

    facts = _alert_facts(summary)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    rows = (
        db.query(OperationalAlert)
        .filter(
            OperationalAlert.org_id == org_id,
            OperationalAlert.workspace_id == workspace_id,
            OperationalAlert.source == "outbox",
        )
        .with_for_update()
        .all()
    )
    by_key = {row.alert_key: row for row in rows}
    result = {"created": 0, "updated": 0, "resolved": 0}

    for key in sorted(observed):
        row = by_key.get(key)
        if row is None:
            db.add(OperationalAlert(
                org_id=org_id,
                workspace_id=workspace_id,
                source="outbox",
                alert_key=key,
                severity="warning",
                status="active",
                facts=dict(facts),
                occurrence_count=1,
                first_observed_at=current,
                last_observed_at=current,
            ))
            result["created"] += 1
            continue

        row.facts = dict(facts)
        row.last_observed_at = current
        row.occurrence_count += 1
        if row.status == "resolved":
            row.status = "active"
            row.acknowledged_by_user_id = None
            row.acknowledged_at = None
            row.resolved_at = None
        result["updated"] += 1

    for key, row in by_key.items():
        if key not in observed and row.status in {"active", "acknowledged"}:
            row.status = "resolved"
            row.resolved_at = current
            result["resolved"] += 1

    db.flush()
    return result
