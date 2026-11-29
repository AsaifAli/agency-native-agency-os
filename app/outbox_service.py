"""Durable, at-least-once transactional outbox delivery.

Handlers run outside database transactions. Consumers MUST deduplicate using
OutboxMessage.idempotency_key because a crash after a side effect but before
acknowledgement can cause redelivery.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.telephony.models import OutboxEvent

# MAX_OUTBOX_ERROR_LENGTH = 1000


@dataclass(frozen=True)
class OutboxMessage:
    id: str
    org_id: str
    workspace_id: str | None
    event_type: str
    schema_version: int
    aggregate_type: str
    aggregate_id: str
    idempotency_key: str
    payload: dict
    attempts: int


OutboxHandler = Callable[[OutboxMessage], None]


class OutboxOwnershipError(RuntimeError):
    """Raised when a worker no longer owns an outbox delivery lease."""


@dataclass
class OutboxLeaseHeartbeat:
    session_factory: Callable[[], Session]
    messages: tuple[OutboxMessage, ...]
    worker_id: str
    lease_seconds: int
    interval_seconds: float | None = None

    _stop_event: threading.Event = dataclass_field(default_factory=threading.Event, init=False)
    _thread: threading.Thread | None = dataclass_field(default=None, init=False)
    _error: Exception | None = dataclass_field(default=None, init=False)
    _active_ids: set[str] = dataclass_field(default_factory=set, init=False)
    _active_lock: threading.Lock = dataclass_field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        if not 15 <= self.lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 15 and 3600")
        if self.interval_seconds is None:
            self.interval_seconds = self.lease_seconds / 3
        if not 0 < self.interval_seconds < self.lease_seconds:
            raise ValueError("Heartbeat interval must be shorter than the lease")
        self._active_ids = {message.id for message in self.messages}

    def start(self) -> None:
        if not self._active_ids:
            return
        self._thread = threading.Thread(
            target=self._run, name=f"outbox-batch-heartbeat-{self.worker_id}", daemon=True
        )
        self._thread.start()

    def remove(self, message_id: str) -> None:
        with self._active_lock:
            self._active_ids.discard(message_id)

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                # Keep removal serialized with the database renewal transaction. Once
                # remove() returns, this heartbeat cannot race a completed ack/failure.
                with self._active_lock:
                    active_ids = set(self._active_ids)
                    if not active_ids:
                        return
                    with self.session_factory() as db:
                        rows = (
                            db.query(OutboxEvent)
                            .filter(OutboxEvent.id.in_(active_ids))
                            .with_for_update()
                            .all()
                        )
                        now = datetime.now(timezone.utc)
                        if len(rows) != len(active_ids):
                            raise OutboxOwnershipError(
                                "An outbox delivery lease is no longer valid"
                            )
                        for row in rows:
                            if (
                                row.status != "processing" or row.claimed_by != self.worker_id
                                or row.lease_expires_at is None
                                or _utc(row.lease_expires_at) <= now
                            ):
                                raise OutboxOwnershipError(
                                    "An outbox delivery lease is no longer valid"
                                )
                            row.lease_expires_at = now + timedelta(seconds=self.lease_seconds)
                        db.commit()
            except Exception as exc:
                self._error = exc
                self._stop_event.set()
                return

    def assert_healthy(self) -> None:
        if self._error is not None:
            raise OutboxOwnershipError(
                "Outbox delivery lease renewal could not be confirmed"
            ) from self._error

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is None:
            return
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            raise RuntimeError("Outbox heartbeat did not stop within its shutdown deadline")


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_error(value: Exception | str) -> str:
    """Persist a safe failure classification, never raw provider error text."""
    if isinstance(value, Exception):
        error_type = type(value).__name__
    else:
        error_type = "DeliveryError"

    error_type = re.sub(r"[^A-Za-z0-9_.-]", "", error_type)[:80]
    error_type = error_type or "DeliveryError"

    return f"{error_type}: delivery handler failed"


def _message(row: OutboxEvent) -> OutboxMessage:
    return OutboxMessage(
        id=row.id,
        org_id=row.org_id,
        workspace_id=row.workspace_id,
        event_type=row.event_type,
        schema_version=row.schema_version,
        aggregate_type=row.aggregate_type,
        aggregate_id=row.aggregate_id,
        idempotency_key=row.idempotency_key,
        payload=dict(row.payload or {}),
        attempts=row.attempts,
    )


def reconcile_outbox_events(db: Session, *, limit: int = 100) -> tuple[int, int]:
    """Reconcile expired processing leases and exhausted pending rows.

    Returns (requeued, dead_lettered). Caller owns and commits transaction.
    """
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    now = datetime.now(timezone.utc)
    rows = (
        db.query(OutboxEvent)
        .filter(
            or_(
                (OutboxEvent.status == "processing") &
                OutboxEvent.lease_expires_at.is_not(None) &
                (OutboxEvent.lease_expires_at <= now),
                (OutboxEvent.status == "pending") &
                (OutboxEvent.attempts >= OutboxEvent.max_attempts),
            )
        )
        .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    requeued = dead = 0
    for row in rows:
        row.claimed_by = None
        row.lease_expires_at = None
        if row.attempts >= row.max_attempts:
            row.status = "dead_letter"
            dead += 1
        else:
            row.status = "pending"
            row.available_at = now
            requeued += 1
    if rows:
        db.flush()
    return requeued, dead


def claim_outbox_batch(
    db: Session,
    *,
    worker_id: str,
    event_types: set[str],
    limit: int = 25,
    lease_seconds: int = 120,
) -> list[OutboxMessage]:
    """Claim deliverable rows using row locks; caller commits before handlers."""
    if not worker_id or len(worker_id) > 160:
        raise ValueError("worker_id must contain 1-160 characters")
    if not 1 <= limit <= 250:
        raise ValueError("limit must be between 1 and 250")
    if not 15 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 15 and 3600")
    if not event_types:
        return []

    now = datetime.now(timezone.utc)
    rows = (
        db.query(OutboxEvent)
        .filter(
            OutboxEvent.event_type.in_(event_types),
            or_(
                (OutboxEvent.status == "pending") & (OutboxEvent.available_at <= now),
                (OutboxEvent.status == "processing") &
                OutboxEvent.lease_expires_at.is_not(None) &
                (OutboxEvent.lease_expires_at <= now),
            ),
        )
        .order_by(OutboxEvent.available_at.asc(), OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )

    claimed: list[OutboxMessage] = []
    for row in rows:
        if row.attempts >= row.max_attempts:
            row.status = "dead_letter"
            row.claimed_by = None
            row.lease_expires_at = None
            continue
        row.status = "processing"
        row.attempts += 1
        row.claimed_by = worker_id
        row.lease_expires_at = now + timedelta(seconds=lease_seconds)
        claimed.append(_message(row))
    if rows:
        db.flush()
    return claimed


def _acknowledge(session_factory, *, message: OutboxMessage, worker_id: str) -> None:
    with session_factory() as db:
        row = db.query(OutboxEvent).filter(OutboxEvent.id == message.id).with_for_update().one_or_none()
        now = datetime.now(timezone.utc)
        if (
            row is None or row.status != "processing" or row.claimed_by != worker_id
            or row.lease_expires_at is None or _utc(row.lease_expires_at) <= now
        ):
            raise OutboxOwnershipError("Outbox delivery lease is no longer owned by this worker")
        row.status = "published"
        row.published_at = datetime.now(timezone.utc)
        row.claimed_by = None
        row.lease_expires_at = None
        row.last_error = None
        db.commit()


def _record_failure(
    session_factory, *, message: OutboxMessage, worker_id: str,
    error: Exception, base_retry_seconds: int, max_retry_seconds: int,
) -> None:
    with session_factory() as db:
        row = db.query(OutboxEvent).filter(OutboxEvent.id == message.id).with_for_update().one_or_none()
        now = datetime.now(timezone.utc)
        if (
            row is None or row.status != "processing" or row.claimed_by != worker_id
            or row.lease_expires_at is None or _utc(row.lease_expires_at) <= now
        ):
            # A later owner may have reclaimed the lease; expired owners cannot mutate it.
            return
        row.last_error = _safe_error(error)
        row.claimed_by = None
        row.lease_expires_at = None
        if row.attempts >= row.max_attempts:
            row.status = "dead_letter"
        else:
            delay = base_retry_seconds

            for _ in range(max(row.attempts - 1, 0)):
                if delay >= max_retry_seconds:
                    break
                delay = min(delay * 2, max_retry_seconds)
            row.status = "pending"
            row.available_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        db.commit()


def dispatch_outbox_batch(
    session_factory,
    *,
    worker_id: str,
    handlers: Mapping[str, OutboxHandler],
    limit: int = 25,
    lease_seconds: int = 120,
    base_retry_seconds: int = 15,
    max_retry_seconds: int = 3600,
    heartbeat_interval_seconds: float | None = None,
) -> tuple[int, int, int]:
    """Claim, deliver outside transactions, then acknowledge or retry.

    Returns (published, retried, dead_lettered). Unknown event types are not
    claimed. Handler side effects must use the message idempotency key.
    """
    if not handlers:
        return 0, 0, 0
    if base_retry_seconds < 1 or max_retry_seconds < base_retry_seconds:
        raise ValueError("Invalid outbox retry delay bounds")
    if not 15 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 15 and 3600")
    if heartbeat_interval_seconds is not None and not 0 < heartbeat_interval_seconds < lease_seconds:
        raise ValueError("Heartbeat interval must be shorter than the lease")

    with session_factory() as db:
        messages = claim_outbox_batch(
            db, worker_id=worker_id, event_types=set(handlers),
            limit=limit, lease_seconds=lease_seconds,
        )
        db.commit()

    heartbeat = OutboxLeaseHeartbeat(
        session_factory=session_factory, messages=tuple(messages), worker_id=worker_id,
        lease_seconds=lease_seconds, interval_seconds=heartbeat_interval_seconds,
    )
    published = retried = dead = 0
    heartbeat.start()
    try:
        # One bounded heartbeat renews all claimed events, including those waiting
        # their turn in this sequential batch, without creating one thread per row.
        for message in messages:
            try:
                heartbeat.assert_healthy()
                handlers[message.event_type](message)
                heartbeat.assert_healthy()
            except OutboxOwnershipError:
                heartbeat.remove(message.id)
                # A stale worker must not overwrite a newer owner's state.
                continue
            except Exception as exc:
                heartbeat.remove(message.id)
                _record_failure(
                    session_factory, message=message, worker_id=worker_id,
                    error=exc, base_retry_seconds=base_retry_seconds,
                    max_retry_seconds=max_retry_seconds,
                )
                # Count only transitions persisted by this attempt.
                with session_factory() as db:
                    row = db.query(OutboxEvent).filter_by(id=message.id).one_or_none()
                    if row is not None and row.status == "dead_letter":
                        dead += 1
                    elif row is not None and row.status == "pending":
                        retried += 1
            else:
                # Stop renewing before acknowledgement; acknowledgement independently
                # verifies ownership and the unexpired lease under a row lock.
                heartbeat.remove(message.id)
                try:
                    _acknowledge(session_factory, message=message, worker_id=worker_id)
                    published += 1
                except OutboxOwnershipError:
                    continue
    finally:
        heartbeat.stop()
    return published, retried, dead



def summarize_outbox(
    db: Session, *, org_id: str, workspace_id: str,
    now: datetime | None = None,
) -> dict:
    """Return payload-free operational counts for one exact tenant workspace."""
    from sqlalchemy import func

    now = _utc(now or datetime.now(timezone.utc))
    scope = (OutboxEvent.org_id == org_id, OutboxEvent.workspace_id == workspace_id)
    grouped = (
        db.query(OutboxEvent.status, func.count(OutboxEvent.id))
        .filter(*scope)
        .group_by(OutboxEvent.status)
        .all()
    )
    counts = {status: 0 for status in ("pending", "processing", "published", "dead_letter")}
    for status, count in grouped:
        if status in counts:
            counts[status] = int(count)

    oldest_pending = (
        db.query(func.min(OutboxEvent.created_at))
        .filter(*scope, OutboxEvent.status == "pending")
        .scalar()
    )
    expired_leases = (
        db.query(func.count(OutboxEvent.id))
        .filter(
            *scope,
            OutboxEvent.status == "processing",
            OutboxEvent.lease_expires_at.is_not(None),
            OutboxEvent.lease_expires_at <= now,
        )
        .scalar()
    )
    exhausted_pending = (
        db.query(func.count(OutboxEvent.id))
        .filter(
            *scope,
            OutboxEvent.status == "pending",
            OutboxEvent.attempts >= OutboxEvent.max_attempts,
        )
        .scalar()
    )
    oldest_pending_utc = _utc(oldest_pending) if oldest_pending else None
    age = max(0, int((now - oldest_pending_utc).total_seconds())) if oldest_pending_utc else None
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "oldest_pending_at": oldest_pending_utc.isoformat() if oldest_pending_utc else None,
        "oldest_pending_age_seconds": age,
        "expired_leases": int(expired_leases or 0),
        "exhausted_pending": int(exhausted_pending or 0),
        "as_of": now.isoformat(),
    }
