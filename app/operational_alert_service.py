"""Durable reconciliation of outbox health conditions into workspace alerts.

The caller owns the transaction. This module never sends notifications and
stores only fixed alert keys plus bounded numeric operational facts.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.audit import record_event
from app.operations_models import OperationalAlert
from app.telephony.models import OutboxEvent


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
    transitions: list[tuple[OperationalAlert, str]] = []

    for key in sorted(observed):
        row = by_key.get(key)
        if row is None:
            row = OperationalAlert(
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
            )
            db.add(row)
            result["created"] += 1
            transitions.append((row, "created"))
            continue

        row.facts = dict(facts)
        row.last_observed_at = current
        if row.status == "resolved":
            row.status = "active"
            row.resolved_at = None
            row.occurrence_count += 1
            transitions.append((row, "reopened"))
        result["updated"] += 1

    for key, row in by_key.items():
        if key not in observed and row.status in {"active", "acknowledged"}:
            row.status = "resolved"
            row.resolved_at = current
            result["resolved"] += 1
            transitions.append((row, "resolved"))

    db.flush()
    for row, transition in transitions:
        status = row.status
        payload = {
            "source": "outbox",
            "alert_key": row.alert_key,
            "status": status,
            "transition": transition,
        }
        record_event(
            db,
            org_id,
            None,
            f"operations.alert.{transition}",
            "operational_alert",
            row.id,
            workspace_id=workspace_id,
            payload=payload,
        )
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text(
                "SELECT agency_os_private.enqueue_operational_alert_event("
                ":org_id, :workspace_id, :alert_id, :alert_key, :status, "
                ":transition, :observed_at)"
            ), {
                "org_id": org_id,
                "workspace_id": workspace_id,
                "alert_id": row.id,
                "alert_key": row.alert_key,
                "status": status,
                "transition": transition,
                "observed_at": current,
            })
        else:
            db.add(OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type="operations.alert.lifecycle",
                schema_version=1,
                aggregate_type="operational_alert",
                aggregate_id=row.id,
                idempotency_key=f"operational-alert:{row.id}:{transition}:{current.isoformat()}",
                payload={"alert_id": row.id, **payload},
                status="pending",
                attempts=0,
                max_attempts=8,
                available_at=current,
            ))
    db.flush()
    return result
