"""Bounded recovery of missing usage after the OS execution reaches a terminal state.

Provider reads run outside database transactions. Persistence re-locks and
revalidates the target attempt and terminal execution state before recording the
normalized cumulative snapshot.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import func
from sqlalchemy.orm import Session, aliased
from sqlalchemy.orm.attributes import flag_modified

from app.models import (
    Execution,
    ExecutionAttempt,
    ExecutionAttemptStatus,
    ExecutionStatus,
    ProviderSpendReservation,
)
from app.worker_service import (
    _aggregate_provider_usage,
    _record_provider_usage_observation,
    _validate_provider_usage,
)
from app.provider_spend import settle_claude_provider_session_from_usage

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]
RECONCILIATION_RETRY_SECONDS = 300
MAX_RECONCILIATION_BATCH = 100


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _recently_checked(result: dict, now: datetime) -> bool:
    marker = result.get("usage_reconciliation")
    if not isinstance(marker, dict):
        return False
    if marker.get("status") == "settled":
        return True
    if marker.get("status") not in {"pending", "reconciled"}:
        return False
    raw = marker.get("checked_at")
    if not isinstance(raw, str):
        return False
    try:
        checked_at = _utc(datetime.fromisoformat(raw))
    except ValueError:
        return False
    return now - checked_at < timedelta(seconds=RECONCILIATION_RETRY_SECONDS)


def _has_settled_session_reservation(db: Session, execution: Execution, session_id: str) -> bool:
    return db.query(ProviderSpendReservation.id).filter_by(
        org_id=execution.org_id,
        workspace_id=execution.workspace_id,
        execution_id=execution.id,
        provider="claude_managed_agents",
        provider_session_id=session_id,
        status="settled",
    ).first() is not None


def _persist_snapshot(
    session_factory: SessionFactory,
    *,
    execution_id: str,
    attempt_id: str,
    external_run_id: str,
    usage: dict | None,
    observed_at: datetime,
    pending_reason: str = "provider_session_not_idle_or_usage_unavailable",
) -> str:
    with session_factory() as db:
        # Keep the same lock order as worker lifecycle operations.
        execution = (
            db.query(Execution)
            .filter(Execution.id == execution_id)
            .with_for_update(skip_locked=True)
            .one_or_none()
        )
        if execution is None or execution.status not in (
            ExecutionStatus.succeeded, ExecutionStatus.failed,
        ):
            return "skipped"

        attempt = (
            db.query(ExecutionAttempt)
            .filter(
                ExecutionAttempt.id == attempt_id,
                ExecutionAttempt.execution_id == execution_id,
            )
            .with_for_update()
            .one_or_none()
        )
        if (
            attempt is None
            or attempt.status not in (
                ExecutionAttemptStatus.succeeded,
                ExecutionAttemptStatus.abandoned,
                ExecutionAttemptStatus.failed,
            )
            or attempt.runtime != "claude_managed_agents"
            or attempt.external_run_id != external_run_id
        ):
            return "skipped"

        result = dict(attempt.result or {})
        current_usage = result.get("usage")
        if not isinstance(current_usage, dict):
            current_usage = None

        checked_at = observed_at.isoformat()
        if usage is None:
            marker = dict(result.get("usage_reconciliation") or {})
            marker.update({
                "status": "pending",
                "checked_at": checked_at,
                "reason": pending_reason,
            })
            result["usage_reconciliation"] = marker
            attempt.result = result
            db.commit()
            return "pending"

        normalized = _validate_provider_usage(usage)
        if normalized is None:
            marker = dict(result.get("usage_reconciliation") or {})
            marker.update({
                "status": "pending",
                "checked_at": checked_at,
                "reason": pending_reason,
            })
            result["usage_reconciliation"] = marker
            attempt.result = result
            db.commit()
            return "pending"

        canonical = json.dumps(
            normalized, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        snapshot_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        previous_marker = result.get("usage_reconciliation")
        if (
            current_usage == normalized
            and isinstance(previous_marker, dict)
            and previous_marker.get("snapshot_sha256") == snapshot_hash
        ):
            previous_marker.update({
                "status": "reconciled",
                "checked_at": checked_at,
            })
            result["usage_reconciliation"] = previous_marker
            attempt.result = result
            # Older reconciled snapshots may predate spend settlement wiring.
            # Re-recording is idempotent and lets this path backfill the hold.
            _record_provider_usage_observation(
                db,
                execution,
                attempt,
                normalized,
                source="provider_session_reconciliation",
            )
            settle_claude_provider_session_from_usage(
                db,
                execution_id=execution.id,
                attempt_id=attempt.id,
                usage=normalized,
                now=observed_at,
            )
            if _has_settled_session_reservation(db, execution, external_run_id):
                previous_marker["status"] = "settled"
                flag_modified(attempt, "result")
            db.commit()
            return "skipped"

        result["usage"] = normalized
        result["usage_reconciliation"] = {
            "status": "reconciled",
            "source": "provider_session_snapshot",
            "checked_at": checked_at,
            "snapshot_sha256": snapshot_hash,
        }
        attempt.result = result
        db.flush()

        aggregated = _aggregate_provider_usage(db, execution.id)
        if aggregated is not None:
            execution_result = dict(execution.result or {})
            execution_result["usage"] = aggregated
            execution.result = execution_result

        _record_provider_usage_observation(
            db,
            execution,
            attempt,
            normalized,
            source="provider_session_reconciliation",
        )
        settle_claude_provider_session_from_usage(
            db,
            execution_id=execution.id,
            attempt_id=attempt.id,
            usage=normalized,
            now=observed_at,
        )
        if _has_settled_session_reservation(db, execution, external_run_id):
            result["usage_reconciliation"]["status"] = "settled"
            flag_modified(attempt, "result")
        db.commit()
        return "reconciled"


def reconcile_abandoned_managed_agent_usage(
    session_factory: SessionFactory,
    *,
    runtime,
    limit: int = 10,
    now: datetime | None = None,
    execution_id: str | None = None,
) -> dict[str, int]:
    """Reconcile a bounded batch, optionally scoped to one OS execution."""
    if execution_id is not None and (
        not isinstance(execution_id, str) or not execution_id.strip()
    ):
        raise ValueError("execution_id must be a non-empty string when provided")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_RECONCILIATION_BATCH:
        raise ValueError(f"limit must be between 1 and {MAX_RECONCILIATION_BATCH}")
    if not callable(getattr(runtime, "fetch_idle_session_usage", None)):
        raise ValueError("runtime must provide fetch_idle_session_usage")

    observed_at = _utc(now or datetime.now(timezone.utc))
    counts = {"reconciled": 0, "pending": 0, "skipped": 0}
    candidates = []
    scan_offset = 0
    scan_page_size = 1000
    latest_attempt = aliased(ExecutionAttempt)
    sort_time = func.coalesce(ExecutionAttempt.finished_at, ExecutionAttempt.created_at)

    # Page through the ordered candidate set. The correlated anti-join keeps
    # only the latest terminal attempt for each provider session before paging,
    # so a retry just beyond a page boundary cannot cause an older attempt to
    # be selected. Offset paging avoids relying on driver-specific round trips
    # for the untyped COALESCE expression. Each page uses a short DB scope;
    # provider calls happen only after all selection scopes have closed.
    while len(candidates) < limit:
        with session_factory() as db:
            newer_terminal_attempt = (
                db.query(latest_attempt.id)
                .filter(
                    latest_attempt.execution_id == ExecutionAttempt.execution_id,
                    latest_attempt.external_run_id == ExecutionAttempt.external_run_id,
                    latest_attempt.attempt_number > ExecutionAttempt.attempt_number,
                    latest_attempt.runtime == "claude_managed_agents",
                    latest_attempt.status.in_((
                        ExecutionAttemptStatus.succeeded,
                        ExecutionAttemptStatus.abandoned,
                        ExecutionAttemptStatus.failed,
                    )),
                )
                .exists()
            )
            query = (
                db.query(
                    ExecutionAttempt.id,
                    ExecutionAttempt.execution_id,
                    ExecutionAttempt.external_run_id,
                    ExecutionAttempt.result,
                    ExecutionAttempt.attempt_number,
                )
                .join(Execution, Execution.id == ExecutionAttempt.execution_id)
                .filter(
                    Execution.runtime == "claude_managed_agents",
                    Execution.status.in_((ExecutionStatus.succeeded, ExecutionStatus.failed)),
                    ExecutionAttempt.runtime == "claude_managed_agents",
                    ExecutionAttempt.status.in_((
                        ExecutionAttemptStatus.succeeded,
                        ExecutionAttemptStatus.abandoned,
                        ExecutionAttemptStatus.failed,
                    )),
                    ExecutionAttempt.external_run_id.is_not(None),
                    *(
                        [ExecutionAttempt.execution_id == execution_id]
                        if execution_id is not None else []
                    ),
                    ~newer_terminal_attempt,
                )
            )
            rows = (
                query
                .order_by(sort_time.asc(), ExecutionAttempt.id.asc())
                .offset(scan_offset)
                .limit(scan_page_size)
                .all()
            )
            if not rows:
                break
            scan_offset += len(rows)

            for attempt_id, execution_id, external_run_id, raw_result, _number in rows:
                settled = db.query(ProviderSpendReservation.id).filter_by(
                    execution_id=execution_id,
                    provider="claude_managed_agents",
                    provider_session_id=external_run_id,
                    status="settled",
                ).first()
                if settled is not None:
                    counts["skipped"] += 1
                    continue

                result = raw_result if isinstance(raw_result, dict) else {}
                if _recently_checked(result, observed_at):
                    # This row is ineligible for this scan window, not a
                    # reconciliation outcome; keep searching without counting it.
                    continue

                candidates.append((attempt_id, execution_id, external_run_id))
                if len(candidates) >= limit:
                    break

    for attempt_id, execution_id, external_run_id in candidates:
        try:
            usage = runtime.fetch_idle_session_usage(external_run_id)
        except Exception as exc:
            # Do not persist exception text: provider errors can contain
            # request metadata. Persist a cooldown marker to bound retries.
            logger.warning(
                "Provider usage reconciliation read failed for attempt %s (%s)",
                attempt_id,
                type(exc).__name__,
            )
            outcome = _persist_snapshot(
                session_factory,
                execution_id=execution_id,
                attempt_id=attempt_id,
                external_run_id=external_run_id,
                usage=None,
                observed_at=observed_at,
                pending_reason="provider_read_failed",
            )
            counts[outcome] += 1
            continue

        try:
            outcome = _persist_snapshot(
                session_factory,
                execution_id=execution_id,
                attempt_id=attempt_id,
                external_run_id=external_run_id,
                usage=usage,
                observed_at=observed_at,
            )
        except (TypeError, ValueError):
            logger.warning(
                "Provider usage reconciliation rejected invalid usage for attempt %s",
                attempt_id,
            )
            outcome = _persist_snapshot(
                session_factory,
                execution_id=execution_id,
                attempt_id=attempt_id,
                external_run_id=external_run_id,
                usage=None,
                observed_at=observed_at,
                pending_reason="invalid_usage_snapshot",
            )
            counts[outcome] += 1
            continue
        counts[outcome] += 1

    return counts
