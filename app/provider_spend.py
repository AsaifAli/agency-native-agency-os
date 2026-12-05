"""Claude provider spend reservation service.

Reservations are committed by the worker before a new billable Claude session
is dispatched. Provider adapters never own accounting state.
"""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.audit import record_event
from app.models import (
    ExecutionAttemptStatus,
    ExecutionStatus,
    ProviderSpendAccount,
    ProviderSpendLedgerEntry,
    ProviderSpendPolicy,
    ProviderSpendReservation,
    ProviderUsageObservation,
    CouncilParticipant,
    CouncilSession,
)
from app.worker_service import WorkerServiceError, _get_owned_execution_attempt


class ProviderSpendReservationError(RuntimeError):
    """Reservation could not be safely authorized or persisted."""


class ProviderSpendLimitExceeded(ProviderSpendReservationError):
    """The configured USD calendar-month cap would be exceeded."""


class ProviderSpendDispatchDisabled(ProviderSpendReservationError):
    """Founder emergency stop prevents creation of new Claude sessions."""


_PROVIDER_SPEND_BIGINT_MAX = 9_223_372_036_854_775_807
_PROVIDER_SPEND_VERSION_MAX = 2_147_483_647


def _ensure_provider_spend_account_capacity(
    account,
    *,
    reserved_minor: int = 0,
    settled_minor: int = 0,
    unknown_minor: int = 0,
) -> None:
    """Fail before an account mutation can overflow a PostgreSQL integer column.

    SQLAlchemy's SQLite tests may accept values that PostgreSQL rejects, so
    enforce the production column bounds in application logic as well.
    """
    increments = {
        "reserved_minor": reserved_minor,
        "settled_minor": settled_minor,
        "unknown_minor": unknown_minor,
    }
    for field, increment in increments.items():
        current = getattr(account, field)
        if (
            isinstance(current, bool)
            or not isinstance(current, int)
            or current < 0
            or current > _PROVIDER_SPEND_BIGINT_MAX
            or isinstance(increment, bool)
            or not isinstance(increment, int)
            or increment < 0
            or current > _PROVIDER_SPEND_BIGINT_MAX - increment
        ):
            raise ProviderSpendReservationError(
                f"Provider spend account {field} would exceed PostgreSQL BIGINT capacity"
            )

    version = account.version
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version < 1
        or version >= _PROVIDER_SPEND_VERSION_MAX
    ):
        raise ProviderSpendReservationError(
            "Provider spend account version cannot be incremented safely"
        )


def lock_provider_spend_policy_scope(db, *, org_id: str, workspace_id: str, provider: str) -> None:
    """Serialize founder policy changes with worker dispatch authorization.

    The transaction-scoped advisory lock is independent of the monthly bucket,
    so a policy change and dispatch check remain ordered across month boundaries.
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    lock_key = f"provider-spend-policy:{org_id}:{workspace_id}:{provider}"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )


def _provider_usage_snapshot_sha256(usage: dict) -> str:
    """Return the same canonical digest persisted with a normalized usage snapshot."""
    canonical = json.dumps(
        usage, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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
    A committed reservation is the durable authorization point for that create
    request; a later emergency stop blocks subsequent reservations but cannot
    recall a create request already authorized by a committed reservation.
    Repeated calls for the same attempt return its existing reservation unless
    the stop has since been enabled and no provider session has been linked.
    """
    if (
        not isinstance(amount_minor, int)
        or isinstance(amount_minor, bool)
        or amount_minor <= 0
        or amount_minor > 9_223_372_036_854_775_807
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

    # Policy reads and mutations share one transaction-scoped lock. This
    # prevents a stale policy snapshot from authorizing a reservation while a
    # founder update is committing concurrently.
    lock_provider_spend_policy_scope(
        db, org_id=execution.org_id, workspace_id=execution.workspace_id,
        provider=provider,
    )
    policy = (
        db.query(ProviderSpendPolicy)
        .filter_by(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            provider=provider, currency="USD", period_kind="calendar_month",
        )
        .one_or_none()
    )
    dispatch_enabled = policy.dispatch_enabled if policy is not None else True
    # A reservation without a linked provider session is still a pending
    # create intent. Stop it even on an idempotent retry. Existing linked
    # sessions may resume; the switch governs only creation of new sessions.
    if not dispatch_enabled and attempt.external_run_id is None:
        raise ProviderSpendDispatchDisabled(
            "Claude provider dispatch is disabled by founder policy"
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

    # Council participants share one founder-configured cumulative budget.
    # Locking the Council row serializes concurrent participant reservations.
    council_participant = db.query(CouncilParticipant).filter_by(
        org_id=execution.org_id, workspace_id=execution.workspace_id,
        execution_id=execution.id,
    ).one_or_none()
    if council_participant is not None:
        council_session = db.query(CouncilSession).filter_by(
            id=council_participant.council_session_id,
            org_id=execution.org_id, workspace_id=execution.workspace_id,
        ).with_for_update().one_or_none()
        if council_session is None:
            raise ProviderSpendReservationError("Council budget owner is missing")
        council_reserved = (
            db.query(func.coalesce(func.sum(ProviderSpendReservation.amount_minor), 0))
            .join(
                CouncilParticipant,
                (CouncilParticipant.org_id == ProviderSpendReservation.org_id)
                & (CouncilParticipant.workspace_id == ProviderSpendReservation.workspace_id)
                & (CouncilParticipant.execution_id == ProviderSpendReservation.execution_id),
            )
            .filter(
                CouncilParticipant.org_id == execution.org_id,
                CouncilParticipant.workspace_id == execution.workspace_id,
                CouncilParticipant.council_session_id == council_session.id,
                ProviderSpendReservation.status.in_(("reserved", "settled", "unknown")),
            )
            .scalar()
        ) or 0
        if council_reserved + amount_minor > council_session.provider_budget_limit_minor:
            raise ProviderSpendLimitExceeded("Council cumulative provider budget would be exceeded")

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

    _ensure_provider_spend_account_capacity(
        account, reserved_minor=amount_minor,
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
        db, execution.org_id, None, "execution.provider_spend_reserved",
        "execution", execution.id, execution.workspace_id,
        {
            "reservation_id": reservation.id,
            "provider": provider, "currency": "USD", "amount_minor": amount_minor,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "attempt_id": attempt.id,
        },
    )
    db.flush()
    return reservation

def settle_claude_provider_session_from_usage(
    db, *, execution_id: str, attempt_id: str, usage: dict,
    now: datetime | None = None,
):
    """Settle the exact Claude provider session represented by a usage snapshot.

    A resumed attempt may report the final usage for a reservation created by
    an earlier attempt. Resolve the observation first, then correlate the
    reservation by its tenant-scoped provider session ID. Both reserved and
    unknown holds can be settled; missing cost data leaves the hold intact.
    """
    if not isinstance(usage, dict):
        return None
    amount_minor = usage.get("list_cost_minor")
    if (
        isinstance(amount_minor, bool)
        or not isinstance(amount_minor, int)
        or amount_minor < 0
        or usage.get("currency") != "USD"
    ):
        return None

    db.flush()
    observation = (
        db.query(ProviderUsageObservation)
        .filter_by(
            execution_id=execution_id,
            attempt_id=attempt_id,
            provider="claude_managed_agents",
            snapshot_sha256=_provider_usage_snapshot_sha256(usage),
        )
        .order_by(
            ProviderUsageObservation.observed_at.desc(),
            ProviderUsageObservation.id.desc(),
        )
        .first()
    )
    if observation is None or not observation.provider_session_id:
        return None

    reservation = (
        db.query(ProviderSpendReservation)
        .filter_by(
            org_id=observation.org_id,
            workspace_id=observation.workspace_id,
            execution_id=execution_id,
            provider="claude_managed_agents",
            provider_session_id=observation.provider_session_id,
        )
        .with_for_update()
        .one_or_none()
    )
    if reservation is None or reservation.status not in {"reserved", "unknown", "settled"}:
        return reservation

    latest_settlement = None
    if reservation.status == "settled":
        latest_settlement = (
            db.query(ProviderSpendLedgerEntry, ProviderUsageObservation.observed_at)
            .join(
                ProviderUsageObservation,
                ProviderUsageObservation.id == ProviderSpendLedgerEntry.observation_id,
            )
            .filter(
                ProviderSpendLedgerEntry.reservation_id == reservation.id,
                ProviderSpendLedgerEntry.event_type == "settled",
            )
            .order_by(
                ProviderUsageObservation.observed_at.desc(),
                ProviderUsageObservation.id.desc(),
            )
            .first()
        )
        if latest_settlement is None:
            raise ProviderSpendReservationError(
                "A settled reservation is missing its authoritative usage evidence"
            )
        latest_entry, latest_observed_at = latest_settlement

        def _as_utc(value: datetime) -> datetime:
            if value.tzinfo is None or value.utcoffset() is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)

        current_observation_key = (
            _as_utc(observation.observed_at),
            observation.id,
        )
        latest_observation_key = (
            _as_utc(latest_observed_at),
            latest_entry.observation_id or "",
        )
        # Provider snapshots are cumulative. Only a strictly newer
        # authoritative observation may replace the amount already booked.
        # This also makes retries of the same observation and late-arriving
        # older observations harmless.
        if current_observation_key <= latest_observation_key:
            return reservation

    account = (
        db.query(ProviderSpendAccount)
        .filter_by(
            org_id=reservation.org_id,
            workspace_id=reservation.workspace_id,
            provider=reservation.provider,
            currency=reservation.currency,
            period_start=reservation.period_start,
        )
        .with_for_update()
        .one_or_none()
    )
    if account is None:
        raise ProviderSpendReservationError(
            "The reservation's monthly account is missing"
        )

    settled_at = now or datetime.now(timezone.utc)
    if settled_at.tzinfo is None or settled_at.utcoffset() is None:
        raise ProviderSpendReservationError("Settlement time must be timezone-aware")

    prior_status = reservation.status
    previous_settled_amount = 0
    if reservation.status == "settled":
        previous_settled_amount = latest_entry.amount_minor
        if (
            isinstance(previous_settled_amount, bool)
            or not isinstance(previous_settled_amount, int)
            or previous_settled_amount < 0
            or account.settled_minor < previous_settled_amount
        ):
            raise ProviderSpendReservationError(
                "The monthly settled bucket is inconsistent with prior session evidence"
            )
        adjustment_minor = amount_minor - previous_settled_amount
        _ensure_provider_spend_account_capacity(
            account,
            settled_minor=max(adjustment_minor, 0),
        )
        account.settled_minor += adjustment_minor
    else:
        hold_bucket = (
            "reserved_minor" if reservation.status == "reserved" else "unknown_minor"
        )
        if getattr(account, hold_bucket) < reservation.amount_minor:
            raise ProviderSpendReservationError(
                "The reservation's monthly account bucket is missing or inconsistent"
            )
        _ensure_provider_spend_account_capacity(
            account, settled_minor=amount_minor,
        )
        setattr(account, hold_bucket, getattr(account, hold_bucket) - reservation.amount_minor)
        account.settled_minor += amount_minor
        reservation.status = "settled"

    account.version += 1
    account.updated_at = settled_at.astimezone(timezone.utc)
    reservation.updated_at = settled_at.astimezone(timezone.utc)

    db.add(ProviderSpendLedgerEntry(
        org_id=reservation.org_id,
        workspace_id=reservation.workspace_id,
        reservation_id=reservation.id,
        event_type="settled",
        amount_minor=amount_minor,
        idempotency_key=f"provider-spend:settled:{reservation.id}:{observation.id}",
        observation_id=observation.id,
        reason="Reconciled cumulative provider-reported USD session cost from authoritative usage snapshot",
        source="provider_reconciliation",
    ))
    record_event(
        db,
        reservation.org_id,
        None,
        "execution.provider_spend_settled",
        "execution",
        execution_id,
        reservation.workspace_id,
        {
            "reservation_id": reservation.id,
            "attempt_id": attempt_id,
            "reservation_prior_status": prior_status,
            "observation_id": observation.id,
            "provider_session_id": reservation.provider_session_id,
            "reserved_amount_minor": reservation.amount_minor,
            "previous_settled_amount_minor": previous_settled_amount,
            "amount_minor": amount_minor,
            "adjustment_minor": amount_minor - previous_settled_amount,
            "variance_minor": amount_minor - reservation.amount_minor,
            "currency": reservation.currency,
            "source": "provider_reconciliation",
        },
    )
    db.flush()
    return reservation


def mark_claude_provider_session_unknown(
    db, *, execution_id: str, attempt_id: str,
    reason: str, now: datetime | None = None,
):
    """Move an unresolved Claude session reservation into the held-unknown bucket.

    Used after a worker lease expires: the provider create request may have
    succeeded even when the worker never persisted the session ID. This never
    releases budget and is idempotent for already-unknown or terminal rows.
    The caller owns the transaction.
    """
    if not isinstance(execution_id, str) or not execution_id:
        raise ProviderSpendReservationError("Execution ID is required")
    if not isinstance(attempt_id, str) or not attempt_id:
        raise ProviderSpendReservationError("Attempt ID is required")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ProviderSpendReservationError("A bounded uncertainty reason is required")

    transition_time = now or datetime.now(timezone.utc)
    if transition_time.tzinfo is None or transition_time.utcoffset() is None:
        raise ProviderSpendReservationError("Transition time must be timezone-aware")

    reservation = (
        db.query(ProviderSpendReservation)
        .filter_by(
            execution_id=execution_id,
            attempt_id=attempt_id,
            provider="claude_managed_agents",
        )
        .with_for_update()
        .one_or_none()
    )
    if reservation is None or reservation.status != "reserved":
        return reservation

    account = (
        db.query(ProviderSpendAccount)
        .filter_by(
            org_id=reservation.org_id,
            workspace_id=reservation.workspace_id,
            provider=reservation.provider,
            currency=reservation.currency,
            period_start=reservation.period_start,
        )
        .with_for_update()
        .one_or_none()
    )
    if account is None or account.reserved_minor < reservation.amount_minor:
        raise ProviderSpendReservationError(
            "The reservation's monthly account bucket is missing or inconsistent"
        )

    _ensure_provider_spend_account_capacity(
        account, unknown_minor=reservation.amount_minor,
    )
    account.reserved_minor -= reservation.amount_minor
    account.unknown_minor += reservation.amount_minor
    account.version += 1
    account.updated_at = transition_time.astimezone(timezone.utc)
    reservation.status = "unknown"
    reservation.updated_at = transition_time.astimezone(timezone.utc)

    db.add(ProviderSpendLedgerEntry(
        org_id=reservation.org_id,
        workspace_id=reservation.workspace_id,
        reservation_id=reservation.id,
        event_type="unknown",
        amount_minor=reservation.amount_minor,
        idempotency_key=f"provider-spend:unknown:{reservation.id}",
        reason=reason,
        source="worker",
    ))
    record_event(
        db,
        reservation.org_id,
        None,
        "provider_spend.reservation_unknown",
        "execution_attempt",
        reservation.attempt_id,
        reservation.workspace_id,
        {
            "execution_id": reservation.execution_id,
            "attempt_id": reservation.attempt_id,
            "provider": reservation.provider,
            "amount_minor": reservation.amount_minor,
            "reason": reason,
            "provider_session_id": reservation.provider_session_id,
        },
    )
    db.flush()
    return reservation




def release_claude_provider_session_reservation(
    db, *, execution_id: str, attempt_id: str, worker_id: str,
    reason: str, now: datetime | None = None,
):
    """Release a reservation only after a definitive provider create rejection.

    The active worker lease and exact execution capability are revalidated.
    A linked provider session is never released; ambiguous outcomes remain held.
    The caller owns the transaction.
    """
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ProviderSpendReservationError("A bounded release reason is required")
    transition_time = now or datetime.now(timezone.utc)
    if transition_time.tzinfo is None or transition_time.utcoffset() is None:
        raise ProviderSpendReservationError("Release time must be timezone-aware")

    try:
        execution, attempt = _get_owned_execution_attempt(
            db, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id,
        )
    except WorkerServiceError as exc:
        raise ProviderSpendReservationError(
            "The worker does not own a live execution attempt"
        ) from exc

    provider = "claude_managed_agents"
    if (
        execution.runtime != provider
        or execution.status != ExecutionStatus.running
        or attempt.status != ExecutionAttemptStatus.running
    ):
        raise ProviderSpendReservationError(
            "Only a live Claude execution attempt may release provider spend"
        )

    if db.get_bind().dialect.name == "postgresql":
        capability = db.info.get("agency_os_worker_capability")
        if (
            capability is None
            or capability.execution_id != execution_id
            or capability.attempt_id != attempt_id
            or capability.worker_id != worker_id
            or capability.org_id != execution.org_id
            or capability.workspace_id != execution.workspace_id
            or capability.lease_generation != attempt.lease_generation
            or not isinstance(capability.token, bytes)
            or len(capability.token) != 32
        ):
            raise ProviderSpendReservationError(
                "A matching live worker execution capability is required"
            )

    reservation = (
        db.query(ProviderSpendReservation)
        .filter_by(
            org_id=execution.org_id,
            workspace_id=execution.workspace_id,
            execution_id=execution_id,
            attempt_id=attempt_id,
            provider=provider,
        )
        .with_for_update()
        .one_or_none()
    )
    if reservation is None or reservation.status == "released":
        return reservation
    if reservation.status != "reserved":
        return reservation
    if reservation.provider_session_id is not None or attempt.external_run_id is not None:
        raise ProviderSpendReservationError(
            "A linked provider session cannot be released"
        )

    account = (
        db.query(ProviderSpendAccount)
        .filter_by(
            org_id=reservation.org_id,
            workspace_id=reservation.workspace_id,
            provider=reservation.provider,
            currency=reservation.currency,
            period_start=reservation.period_start,
        )
        .with_for_update()
        .one_or_none()
    )
    if account is None or account.reserved_minor < reservation.amount_minor:
        raise ProviderSpendReservationError(
            "The reservation's monthly account bucket is missing or inconsistent"
        )

    released_at = transition_time.astimezone(timezone.utc)
    _ensure_provider_spend_account_capacity(account)
    account.reserved_minor -= reservation.amount_minor
    account.version += 1
    account.updated_at = released_at
    reservation.status = "released"
    reservation.updated_at = released_at

    db.add(ProviderSpendLedgerEntry(
        org_id=reservation.org_id,
        workspace_id=reservation.workspace_id,
        reservation_id=reservation.id,
        event_type="released",
        amount_minor=reservation.amount_minor,
        idempotency_key=f"provider-spend:released:{reservation.id}",
        reason=reason,
        source="worker",
    ))
    record_event(
        db,
        reservation.org_id,
        None,
        "execution.provider_spend_released",
        "execution",
        execution.id,
        reservation.workspace_id,
        {
            "reservation_id": reservation.id,
            "attempt_id": attempt.id,
            "provider": provider,
            "amount_minor": reservation.amount_minor,
            "currency": reservation.currency,
            "reason": reason,
        },
    )
    db.flush()
    return reservation
