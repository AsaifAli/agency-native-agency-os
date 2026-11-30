"""Claude provider spend reservation service.

Reservations are committed by the worker before a new billable Claude session
is dispatched. Provider adapters never own accounting state.
"""
from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.audit import record_event
from app.models import (
    ExecutionAttemptStatus,
    ExecutionStatus,
    ProviderSpendAccount,
    ProviderSpendLedgerEntry,
    ProviderSpendPolicy,
    ProviderSpendReservation,
)
from app.worker_service import WorkerServiceError, _get_owned_execution_attempt


class ProviderSpendReservationError(RuntimeError):
    """Reservation could not be safely authorized or persisted."""


class ProviderSpendLimitExceeded(ProviderSpendReservationError):
    """The configured USD calendar-month cap would be exceeded."""


def _utc_month_bounds(value: datetime) -> tuple[datetime, datetime]:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ProviderSpendReservationError("Reservation time must be timezone-aware")
    instant = value.astimezone(timezone.utc)
    start = datetime(instant.year, instant.month, 1, tzinfo=timezone.utc)
    if instant.month == 12:
        end = datetime(instant.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(instant.year, instant.month + 1, 1, tzinfo=timezone.utc)
    return start, end


def reserve_claude_provider_session(
    db, *, execution_id: str, attempt_id: str, worker_id: str,
    amount_minor: int, now: datetime | None = None,
):
    """Reserve integer USD cents for one live Claude attempt.

    The caller owns the transaction and must commit before provider dispatch.
    Repeated calls for the same attempt return its existing reservation.
    """
    if (
        not isinstance(amount_minor, int)
        or isinstance(amount_minor, bool)
        or amount_minor <= 0
    ):
        raise ProviderSpendReservationError(
            "Reservation amount must be a positive integer number of USD cents"
        )
    if not isinstance(execution_id, str) or not execution_id:
        raise ProviderSpendReservationError("Execution ID is required")
    if not isinstance(attempt_id, str) or not attempt_id:
        raise ProviderSpendReservationError("Attempt ID is required")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ProviderSpendReservationError("Worker ID is required")

    reservation_time = now or datetime.now(timezone.utc)
    period_start, period_end = _utc_month_bounds(reservation_time)
    provider = "claude_managed_agents"
    idempotency_key = f"claude-managed:{execution_id}:{attempt_id}"
    if len(idempotency_key) > 160:
        raise ProviderSpendReservationError("Reservation identity exceeds its limit")

    # PostgreSQL requires the exact short-lived capability from the worker
    # claim path. Caller-supplied tenant identifiers never establish authority.
    if db.get_bind().dialect.name == "postgresql":
        capability = db.info.get("agency_os_worker_capability")
        if (
            capability is None
            or capability.execution_id != execution_id
            or capability.attempt_id != attempt_id
            or capability.worker_id != worker_id
            or not isinstance(capability.token, bytes)
            or len(capability.token) != 32
        ):
            raise ProviderSpendReservationError(
                "A matching live worker execution capability is required"
            )

    try:
        execution, attempt = _get_owned_execution_attempt(
            db, execution_id=execution_id, attempt_id=attempt_id, worker_id=worker_id,
        )
    except WorkerServiceError as exc:
        raise ProviderSpendReservationError(
            "The worker does not own a live execution attempt"
        ) from exc

    if (
        execution.runtime != provider
        or execution.status != ExecutionStatus.running
        or attempt.status != ExecutionAttemptStatus.running
    ):
        raise ProviderSpendReservationError(
            "Only a running Claude execution attempt may reserve provider spend"
        )
    if db.get_bind().dialect.name == "postgresql":
        capability = db.info["agency_os_worker_capability"]
        if (
            capability.org_id != execution.org_id
            or capability.workspace_id != execution.workspace_id
            or capability.lease_generation != attempt.lease_generation
        ):
            raise ProviderSpendReservationError(
                "Worker capability scope or lease generation does not match the attempt"
            )

    existing = (
        db.query(ProviderSpendReservation)
        .filter_by(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            provider=provider, idempotency_key=idempotency_key,
        )
        .with_for_update()
        .one_or_none()
    )
    if existing is not None:
        existing_period_start = existing.period_start
        if existing_period_start.tzinfo is None:
            existing_period_start = existing_period_start.replace(tzinfo=timezone.utc)
        else:
            existing_period_start = existing_period_start.astimezone(timezone.utc)
        if existing.amount_minor != amount_minor or existing_period_start != period_start:
            raise ProviderSpendReservationError(
                "An idempotent reservation was retried with different terms"
            )
        if existing.status != "reserved":
            raise ProviderSpendReservationError(
                "This attempt already has a terminal or uncertain spend reservation"
            )
        return existing

    # Spend policies are founder-managed control-plane state. Workers may
    # read them but deliberately have no UPDATE privilege, so do not request
    # a row lock here (PostgreSQL SELECT FOR UPDATE requires UPDATE privilege).
    # The monthly account row below is the serialization point for competing
    # reservations. Any future policy mutation path must coordinate by locking
    # that same account row before changing the policy.
    policy = (
        db.query(ProviderSpendPolicy)
        .filter_by(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            provider=provider, currency="USD", period_kind="calendar_month",
        )
        .one_or_none()
    )

    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            pg_insert(ProviderSpendAccount).values(
                org_id=execution.org_id,
                workspace_id=execution.workspace_id,
                provider=provider,
                currency="USD",
                period_start=period_start,
                period_end=period_end,
                reserved_minor=0,
                settled_minor=0,
                unknown_minor=0,
                version=1,
            ).on_conflict_do_nothing(constraint="uq_provider_spend_account_period")
        )
    else:
        account_exists = (
            db.query(ProviderSpendAccount)
            .filter_by(
                org_id=execution.org_id, workspace_id=execution.workspace_id,
                provider=provider, currency="USD", period_start=period_start,
            )
            .one_or_none()
        )
        if account_exists is None:
            db.add(ProviderSpendAccount(
                org_id=execution.org_id, workspace_id=execution.workspace_id,
                provider=provider, currency="USD", period_start=period_start,
                period_end=period_end, reserved_minor=0, settled_minor=0,
                unknown_minor=0, version=1,
            ))
            db.flush()

    account = (
        db.query(ProviderSpendAccount)
        .filter_by(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            provider=provider, currency="USD", period_start=period_start,
        )
        .with_for_update()
        .one_or_none()
    )
    if account is None:
        raise ProviderSpendReservationError(
            "The monthly provider spend account could not be locked"
        )

    if policy is not None and policy.enabled:
        if policy.limit_minor is None or policy.limit_minor <= 0:
            raise ProviderSpendReservationError(
                "Enabled provider spend policy has no valid USD cap"
            )
        projected = (
            account.settled_minor + account.reserved_minor
            + account.unknown_minor + amount_minor
        )
        if projected > policy.limit_minor:
            raise ProviderSpendLimitExceeded(
                "Claude provider monthly USD spend limit would be exceeded"
            )

    reservation = ProviderSpendReservation(
        org_id=execution.org_id, workspace_id=execution.workspace_id,
        execution_id=execution.id, attempt_id=attempt.id, provider=provider,
        currency="USD", period_start=period_start, amount_minor=amount_minor,
        status="reserved", idempotency_key=idempotency_key,
    )
    db.add(reservation)
    account.reserved_minor += amount_minor
    account.version += 1
    account.updated_at = reservation_time.astimezone(timezone.utc)
    db.flush()

    db.add(ProviderSpendLedgerEntry(
        org_id=execution.org_id, workspace_id=execution.workspace_id,
        reservation_id=reservation.id, event_type="reserved",
        amount_minor=amount_minor,
        idempotency_key=f"provider-spend:reserved:{reservation.id}",
        reason="Reserved configured maximum before Claude provider session creation",
        source="worker",
    ))
    record_event(
        db, execution.org_id, None, "provider_spend.reserved",
        "provider_spend_reservation", reservation.id, execution.workspace_id,
        {
            "provider": provider, "currency": "USD", "amount_minor": amount_minor,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "execution_id": execution.id, "attempt_id": attempt.id,
        },
    )
    db.flush()
    return reservation
