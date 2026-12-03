from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.execution_service import create_execution
# Register Delivery-domain tables (including milestones) before Base.metadata.create_all.
import app.domain_models  # noqa: F401

from app.models import (
    Agent, DataClass, Organization, ProviderSpendAccount,
    ProviderSpendLedgerEntry, ProviderSpendPolicy, ProviderSpendReservation,
    ProviderUsageObservation, Task, User, Workspace, Execution,
    ExecutionStatus, ExecutionAttempt, ExecutionAttemptStatus, AuditEvent,
)
from app.worker_service import InvalidExecutionState, attach_external_run_id, claim_next_execution, complete_execution, fail_execution, promote_due_retries, recover_expired_execution_leases, start_execution
from app.provider_spend import (
    ProviderSpendDispatchDisabled,
    ProviderSpendLimitExceeded,
    ProviderSpendReservationError,
    reserve_claude_provider_session,
    mark_claude_provider_session_unknown,
    release_claude_provider_session_reservation,
    settle_claude_provider_session_from_usage,
    _provider_usage_snapshot_sha256,
)
from app.provider_usage_reconciliation import _persist_snapshot


@pytest.fixture
def spend_context(tmp_path, monkeypatch):
    # This slice tests reservation accounting, not provider provisioning. Mark
    # the Claude adapter as available without enabling live credentials or
    # making any external provider call.
    import app.execution_service as execution_service
    monkeypatch.setattr(
        execution_service, "is_runtime_available",
        lambda runtime: runtime == "claude_managed_agents",
    )

    engine = create_engine(
        f"sqlite:///{tmp_path / 'provider-spend.db'}",
        connect_args={"check_same_thread": False},
    )
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:10]
    user = User(email=f"spend-{suffix}@test.local")
    org = Organization(name="Spend test")
    db.add_all([user, org])
    db.flush()
    workspace = Workspace(id=f"spend-ws-{suffix}", org_id=org.id, name="Spend")
    agent = Agent(
        org_id=org.id, workspace_id=workspace.id, name="Claude test",
        runtime="claude_managed_agents", data_class=DataClass.synthetic, enabled=True,
    )
    db.add_all([workspace, agent])
    db.flush()
    task = Task(
        org_id=org.id, workspace_id=workspace.id, title="Spend test",
        description="Synthetic test", created_by=user.id,
    )
    db.add(task)
    db.commit()
    ctx = {
        "db": db, "Session": Session, "engine": engine, "org_id": org.id,
        "workspace_id": workspace.id, "user_id": user.id, "agent_id": agent.id,
        "task_id": task.id,
    }
    try:
        yield ctx
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _running_attempt(ctx, worker_id="spend-worker"):
    db = ctx["db"]
    execution = create_execution(
        db, org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        task_id=ctx["task_id"], agent_id=ctx["agent_id"],
        requested_by=ctx["user_id"], idempotency_key=f"spend-{uuid.uuid4().hex}",
    )
    db.commit()
    claimed = claim_next_execution(db, worker_id=worker_id, lease_seconds=60)
    assert claimed is not None
    execution, attempt = claimed
    start_execution(
        db, execution_id=execution.id, attempt_id=attempt.id,
        worker_id=worker_id, lease_seconds=60,
    )
    db.commit()
    return execution, attempt


def test_disabled_or_missing_policy_still_persists_reservation_and_ledger(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)

    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250, now=now,
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    ledger = ctx["db"].query(ProviderSpendLedgerEntry).one()
    assert reservation.status == "reserved"
    assert reservation.amount_minor == 250
    assert account.reserved_minor == 250
    assert account.settled_minor == account.unknown_minor == 0
    assert ledger.event_type == "reserved"
    assert ledger.amount_minor == 250
    assert ledger.source == "worker"


def test_reservation_is_idempotent_for_the_same_execution_attempt(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    kwargs = dict(
        execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )

    first = reserve_claude_provider_session(ctx["db"], **kwargs)
    ctx["db"].commit()
    second = reserve_claude_provider_session(ctx["db"], **kwargs)
    ctx["db"].commit()

    assert first.id == second.id
    assert ctx["db"].query(ProviderSpendReservation).count() == 1
    assert ctx["db"].query(ProviderSpendLedgerEntry).count() == 1
    assert ctx["db"].query(ProviderSpendAccount).one().reserved_minor == 250


def test_enabled_monthly_cap_blocks_reservation_before_ledger_or_provider_dispatch(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    ctx["db"].add(ProviderSpendPolicy(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        provider="claude_managed_agents", currency="USD",
        period_kind="calendar_month", limit_minor=200, enabled=True,
        created_by=ctx["user_id"],
    ))
    ctx["db"].commit()

    with pytest.raises(ProviderSpendLimitExceeded):
        reserve_claude_provider_session(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="spend-worker", amount_minor=250,
            now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
        )

    ctx["db"].rollback()
    assert ctx["db"].query(ProviderSpendReservation).count() == 0
    assert ctx["db"].query(ProviderSpendLedgerEntry).count() == 0


def test_reservation_rejects_wrong_worker_or_non_running_attempt(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)

    with pytest.raises(ProviderSpendReservationError):
        reserve_claude_provider_session(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="different-worker", amount_minor=250,
            now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
        )

    assert ctx["db"].query(ProviderSpendReservation).count() == 0




def test_definitive_provider_rejection_releases_unlinked_reservation_once(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()

    released = release_claude_provider_session_reservation(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        reason="Provider definitively rejected session creation with HTTP 400",
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    entries = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id,
    ).order_by(ProviderSpendLedgerEntry.created_at.asc()).all()
    assert released.id == reservation.id
    assert reservation.status == "released"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 0
    assert [entry.event_type for entry in entries] == ["reserved", "released"]
    assert entries[-1].amount_minor == 250
    assert entries[-1].source == "worker"

    # A duplicate callback cannot decrement the bucket or append another entry.
    again = release_claude_provider_session_reservation(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        reason="Duplicate definitive rejection callback",
    )
    ctx["db"].commit()
    assert again.id == reservation.id
    assert account.reserved_minor == 0
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="released",
    ).count() == 1


def test_provider_session_reservation_cannot_be_released_after_session_link(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-already-created",
    )
    ctx["db"].commit()

    with pytest.raises(ProviderSpendReservationError, match="linked provider session"):
        release_claude_provider_session_reservation(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="spend-worker", reason="Synthetic rejection",
        )
    ctx["db"].rollback()
    ctx["db"].refresh(reservation)
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert reservation.status == "reserved"
    assert account.reserved_minor == 250
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="released",
    ).count() == 0


def test_provider_session_reservation_release_requires_current_worker(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()

    with pytest.raises(ProviderSpendReservationError, match="does not own"):
        release_claude_provider_session_reservation(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="different-worker", reason="Synthetic rejection",
        )
    ctx["db"].rollback()
    ctx["db"].refresh(reservation)
    assert reservation.status == "reserved"
    assert ctx["db"].query(ProviderSpendAccount).one().reserved_minor == 250

def test_reservation_rejects_invalid_or_float_amount(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)

    for amount in (0, -1, 2.5, True, "250", 9_223_372_036_854_775_808):
        with pytest.raises((ProviderSpendReservationError, ValueError)):
            reserve_claude_provider_session(
                ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
                worker_id="spend-worker", amount_minor=amount,
                now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
            )



def test_provider_session_id_is_linked_to_its_spend_reservation(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()

    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-123",
    )
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    assert attempt.external_run_id == "claude-session-123"
    assert reservation.provider_session_id == "claude-session-123"


def test_repeated_provider_session_link_does_not_duplicate_audit_events(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    session_id = "claude-session-idempotent-link"

    for _ in range(2):
        attach_external_run_id(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="spend-worker", external_run_id=session_id,
        )
        ctx["db"].commit()

    assert reservation.provider_session_id == session_id
    assert ctx["db"].query(AuditEvent).filter_by(
        resource_type="execution",
        resource_id=execution.id,
        event_type="execution.external_run_linked",
    ).count() == 1
    assert ctx["db"].query(AuditEvent).filter_by(
        resource_type="execution",
        resource_id=execution.id,
        event_type="provider_spend.session_linked",
    ).count() == 1


def test_provider_session_link_rejects_a_conflicting_reservation_session_id(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    reservation.provider_session_id = "claude-session-original"
    ctx["db"].commit()

    with pytest.raises(InvalidExecutionState, match="another provider session"):
        attach_external_run_id(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="spend-worker", external_run_id="claude-session-different",
        )

def test_expired_claude_attempt_moves_reservation_to_unknown_without_releasing_it(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    # No provider session ID is persisted: the create request may have been
    # accepted before the worker died, so this must remain a conservative hold.
    attempt.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    ctx["db"].commit()

    assert recover_expired_execution_leases(ctx["db"]) == 1
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    account = ctx["db"].query(ProviderSpendAccount).one()
    ledger = ctx["db"].query(ProviderSpendLedgerEntry).order_by(
        ProviderSpendLedgerEntry.created_at.asc()
    ).all()
    assert reservation.status == "unknown"
    assert reservation.provider_session_id is None
    assert account.reserved_minor == 0
    assert account.unknown_minor == 250
    assert account.settled_minor == 0
    assert [entry.event_type for entry in ledger] == ["reserved", "unknown"]
    assert ledger[-1].amount_minor == 250
    assert ledger[-1].source == "worker"
    unknown_event = ctx["db"].query(AuditEvent).filter_by(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        event_type="provider_spend.reservation_unknown",
    ).one()
    assert unknown_event.resource_type == "execution_attempt"
    assert unknown_event.resource_id == attempt.id
    assert unknown_event.payload["execution_id"] == execution.id

def test_successful_claude_completion_settles_linked_session_cost_from_usage_snapshot(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-settle",
    )
    ctx["db"].commit()

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-settle",
            "status": "succeeded",
            "detail": "done",
            "usage": {
                "input_tokens": 1200,
                "output_tokens": 300,
                "list_cost_minor": 90,
                "currency": "USD",
            },
        },
    )
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    account = ctx["db"].query(ProviderSpendAccount).one()
    settlement = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).one()
    observation = ctx["db"].query(ProviderUsageObservation).filter_by(
        execution_id=execution.id,
        provider_session_id="claude-session-settle",
    ).one()
    assert reservation.status == "settled"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 90
    assert settlement.amount_minor == 90
    assert settlement.observation_id == observation.id
    assert settlement.source == "provider_reconciliation"





def test_successful_claude_completion_settles_previously_unknown_session(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-unknown-settle",
    )
    ctx["db"].commit()
    mark_claude_provider_session_unknown(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        reason="Provider session outcome temporarily uncertain",
    )
    ctx["db"].commit()

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-unknown-settle",
            "status": "succeeded",
            "detail": "reconciled completion",
            "usage": {"input_tokens": 1200, "output_tokens": 300,
                      "list_cost_minor": 90, "currency": "USD"},
        },
    )
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    account = ctx["db"].query(ProviderSpendAccount).one()
    settlement = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).one()
    assert reservation.status == "settled"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 90
    assert settlement.amount_minor == 90

def test_provider_usage_snapshot_hash_is_canonical():
    assert _provider_usage_snapshot_sha256({
        "output_tokens": 300,
        "input_tokens": 1200,
        "currency": "USD",
        "list_cost_minor": 90,
    }) == _provider_usage_snapshot_sha256({
        "list_cost_minor": 90,
        "currency": "USD",
        "input_tokens": 1200,
        "output_tokens": 300,
    })


def test_complete_execution_records_usage_while_worker_attempt_is_live(spend_context, monkeypatch):
    import app.worker_service as worker_service

    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    original = worker_service._record_provider_usage_observation
    observed = {"called": False}

    def assert_live_attempt(db, current_execution, current_attempt, usage, *, source):
        assert current_execution.status == ExecutionStatus.running
        assert current_attempt.status == ExecutionAttemptStatus.running
        observed["called"] = True
        return original(db, current_execution, current_attempt, usage, source=source)

    monkeypatch.setattr(worker_service, "_record_provider_usage_observation", assert_live_attempt)
    complete_execution(
        ctx["db"],
        execution_id=execution.id,
        attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "status": "succeeded",
            "detail": "synthetic completion",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    )
    assert observed["called"] is True


def test_failed_execution_records_usage_while_worker_attempt_is_live(spend_context, monkeypatch):
    import app.worker_service as worker_service

    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    original = worker_service._record_provider_usage_observation
    observed = {"called": False}

    def assert_live_attempt(db, current_execution, current_attempt, usage, *, source):
        assert current_execution.status == ExecutionStatus.running
        assert current_attempt.status == ExecutionAttemptStatus.running
        observed["called"] = True
        return original(db, current_execution, current_attempt, usage, source=source)

    monkeypatch.setattr(worker_service, "_record_provider_usage_observation", assert_live_attempt)
    fail_execution(
        ctx["db"],
        execution_id=execution.id,
        attempt_id=attempt.id,
        worker_id="spend-worker",
        error_code="SYNTHETIC_FAILURE",
        error_message="synthetic provider failure",
        provider_usage={"input_tokens": 10, "output_tokens": 5},
    )
    assert observed["called"] is True



def test_expired_claude_session_reconciliation_settles_unknown_hold_idempotently(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-reconcile",
    )
    ctx["db"].commit()

    attempt.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    ctx["db"].commit()
    assert recover_expired_execution_leases(ctx["db"]) == 1
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    account = ctx["db"].query(ProviderSpendAccount).one()
    assert reservation.status == "unknown"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 250
    assert account.settled_minor == 0

    # A lease expiry alone schedules a retry. Reconciliation may settle only
    # after the OS has exhausted retries and made the execution terminal.
    execution.status = ExecutionStatus.failed
    ctx["db"].commit()

    usage = {
        "input_tokens": 1200,
        "output_tokens": 300,
        "list_cost_minor": 90,
        "currency": "USD",
    }
    observed_at = datetime.now(timezone.utc)
    outcome = _persist_snapshot(
        ctx["Session"],
        execution_id=execution.id,
        attempt_id=attempt.id,
        external_run_id="claude-session-reconcile",
        usage=usage,
        observed_at=observed_at,
    )
    assert outcome == "reconciled"

    ctx["db"].expire_all()
    reservation = ctx["db"].query(ProviderSpendReservation).one()
    account = ctx["db"].query(ProviderSpendAccount).one()
    settlement = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).one()
    observation = ctx["db"].query(ProviderUsageObservation).filter_by(
        execution_id=execution.id,
        attempt_id=attempt.id,
        provider_session_id="claude-session-reconcile",
    ).one()
    assert reservation.status == "settled"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 90
    assert settlement.amount_minor == 90
    assert settlement.observation_id == observation.id
    assert settlement.source == "provider_reconciliation"

    duplicate = _persist_snapshot(
        ctx["Session"],
        execution_id=execution.id,
        attempt_id=attempt.id,
        external_run_id="claude-session-reconcile",
        usage=usage,
        observed_at=observed_at + timedelta(minutes=1),
    )
    assert duplicate == "skipped"
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 1
    assert ctx["db"].query(ProviderUsageObservation).filter_by(
        execution_id=execution.id,
        attempt_id=attempt.id,
        snapshot_sha256=_provider_usage_snapshot_sha256(usage),
    ).count() == 1



def test_claude_completion_settles_actual_cost_above_reserved_amount_once(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    ctx["db"].add(ProviderSpendPolicy(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        provider="claude_managed_agents",
        currency="USD",
        period_kind="calendar_month",
        limit_minor=350,
        enabled=True,
        created_by=ctx["user_id"],
    ))
    ctx["db"].commit()
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-overrun",
    )
    ctx["db"].commit()

    usage = {
        "input_tokens": 5000,
        "output_tokens": 2000,
        "list_cost_minor": 400,
        "currency": "USD",
    }
    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-overrun",
            "status": "succeeded",
            "detail": "completed above reserved estimate",
            "usage": usage,
        },
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    settlements = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).all()
    assert reservation.status == "settled"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 400
    assert len(settlements) == 1
    assert settlements[0].amount_minor == 400

    # Reprocessing the same persisted observation must not debit or ledger twice.
    settled_again = settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id, usage=usage,
    )
    ctx["db"].commit()
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert settled_again.id == reservation.id
    assert account.settled_minor == 400
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 1

    # The actual $4.00 settlement exceeds the $3.50 monthly cap.
    # A later reservation must be rejected before it creates another hold.
    next_execution, next_attempt = _running_attempt(ctx)
    with pytest.raises(ProviderSpendLimitExceeded):
        reserve_claude_provider_session(
            ctx["db"],
            execution_id=next_execution.id,
            attempt_id=next_attempt.id,
            worker_id="spend-worker",
            amount_minor=1,
            now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
        )

    ctx["db"].rollback()
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert account.settled_minor == 400
    assert account.reserved_minor == 0
    assert ctx["db"].query(ProviderSpendReservation).count() == 1
    assert ctx["db"].query(ProviderSpendLedgerEntry).count() == 2


def test_claude_completion_without_provider_cost_keeps_reservation_held(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-no-cost",
    )
    ctx["db"].commit()

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-no-cost",
            "status": "succeeded",
            "detail": "provider omitted billable cost",
            "usage": {"input_tokens": 5000, "output_tokens": 2000},
        },
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    assert reservation.status == "reserved"
    assert account.reserved_minor == 250
    assert account.unknown_minor == 0
    assert account.settled_minor == 0
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 0



def test_resumed_claude_attempt_settles_original_session_reservation(spend_context):
    ctx = spend_context
    execution, first_attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=first_attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=first_attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-resumed",
    )
    ctx["db"].commit()

    # Simulate worker loss after the provider session ID was persisted.
    first_attempt.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    ctx["db"].commit()
    assert recover_expired_execution_leases(ctx["db"]) == 1
    ctx["db"].commit()
    ctx["db"].refresh(reservation)
    assert reservation.status == "unknown"
    assert reservation.attempt_id == first_attempt.id
    assert reservation.provider_session_id == "claude-session-resumed"

    # Make the retry due, then claim a distinct attempt for the same execution.
    execution.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    ctx["db"].commit()
    assert promote_due_retries(ctx["db"]) == 1
    ctx["db"].commit()

    claimed = claim_next_execution(ctx["db"], worker_id="spend-worker-retry")
    assert claimed is not None
    resumed_execution, resumed_attempt = claimed
    assert resumed_execution.id == execution.id
    assert resumed_attempt.id != first_attempt.id
    start_execution(
        ctx["db"], execution_id=execution.id, attempt_id=resumed_attempt.id,
        worker_id="spend-worker-retry",
    )
    ctx["db"].commit()

    # The resumed worker attaches to the existing provider session; no second
    # spend reservation is created for this attempt.
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=resumed_attempt.id,
        worker_id="spend-worker-retry", external_run_id="claude-session-resumed",
    )
    ctx["db"].commit()
    assert ctx["db"].query(ProviderSpendReservation).count() == 1

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=resumed_attempt.id,
        worker_id="spend-worker-retry",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-resumed",
            "status": "succeeded",
            "detail": "resumed provider session completed",
            "usage": {
                "input_tokens": 3200,
                "output_tokens": 900,
                "list_cost_minor": 175,
                "currency": "USD",
            },
        },
    )
    ctx["db"].commit()
    ctx["db"].refresh(reservation)

    account = ctx["db"].query(ProviderSpendAccount).one()
    settlement = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).one()
    observation = ctx["db"].query(ProviderUsageObservation).filter_by(
        execution_id=execution.id,
        attempt_id=resumed_attempt.id,
        provider_session_id="claude-session-resumed",
    ).one()

    assert reservation.status == "settled"
    assert reservation.attempt_id == first_attempt.id
    assert reservation.provider_session_id == "claude-session-resumed"
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 175
    assert settlement.amount_minor == 175
    assert settlement.observation_id == observation.id
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 1



def test_successful_session_with_missing_cost_is_reconciled_later(spend_context):
    from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage

    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-cost-recovery",
    )
    ctx["db"].commit()

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-cost-recovery",
            "status": "succeeded",
            "detail": "initial response omitted cost",
            "usage": {"input_tokens": 5000, "output_tokens": 2000},
        },
    )
    ctx["db"].commit()

    class Runtime:
        calls = 0

        def fetch_idle_session_usage(self, session_id):
            self.calls += 1
            assert session_id == "claude-session-cost-recovery"
            return {
                "input_tokens": 5000,
                "output_tokens": 2000,
                "list_cost_minor": 75,
                "currency": "USD",
            }

    runtime = Runtime()
    result = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=5,
    )

    assert result == {"reconciled": 1, "pending": 0, "skipped": 0}
    assert runtime.calls == 1
    ctx["db"].expire_all()
    assert ctx["db"].get(ProviderSpendReservation, reservation.id).status == "settled"
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert account.reserved_minor == 0
    assert account.unknown_minor == 0
    assert account.settled_minor == 75
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 1
    assert ctx["db"].get(ExecutionAttempt, attempt.id).result["usage_reconciliation"]["status"] == "settled"
    second = reconcile_abandoned_managed_agent_usage(
        ctx["Session"],
        runtime=runtime,
        limit=5,
        now=datetime.now(timezone.utc) + timedelta(seconds=301),
    )
    assert second == {"reconciled": 0, "pending": 0, "skipped": 1}
    assert runtime.calls == 1


def test_reconciler_skips_provider_sessions_whose_reservation_was_settled_at_completion(
    spend_context,
):
    from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage

    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-already-settled",
    )
    ctx["db"].commit()

    complete_execution(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker",
        result={
            "provider": "claude_managed_agents",
            "external_run_id": "claude-session-already-settled",
            "status": "succeeded",
            "detail": "usage and spend settled in the completion transaction",
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 250,
                "list_cost_minor": 42,
                "currency": "USD",
            },
        },
    )
    ctx["db"].commit()
    ctx["db"].refresh(reservation)
    assert reservation.status == "settled"

    class Runtime:
        calls = 0

        def fetch_idle_session_usage(self, session_id):
            self.calls += 1
            raise AssertionError("settled provider sessions must not be polled again")

    runtime = Runtime()
    result = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=5,
    )

    assert runtime.calls == 0
    assert result == {"reconciled": 0, "pending": 0, "skipped": 1}




def test_provider_usage_read_failure_keeps_hold_and_obeys_retry_cooldown(spend_context):
    from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage

    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-read-failure",
    )
    ctx["db"].commit()

    execution.status = ExecutionStatus.failed
    attempt.status = ExecutionAttemptStatus.abandoned
    attempt.finished_at = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    ctx["db"].commit()

    class Runtime:
        calls = 0

        def fetch_idle_session_usage(self, session_id):
            self.calls += 1
            assert session_id == "claude-session-read-failure"
            raise RuntimeError("synthetic provider failure containing private metadata")

    runtime = Runtime()
    checked_at = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)
    first = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=5, now=checked_at,
    )
    assert first == {"reconciled": 0, "pending": 1, "skipped": 0}
    assert runtime.calls == 1

    ctx["db"].expire_all()
    current_reservation = ctx["db"].get(ProviderSpendReservation, reservation.id)
    account = ctx["db"].query(ProviderSpendAccount).one()
    current_attempt = ctx["db"].get(ExecutionAttempt, attempt.id)
    marker = current_attempt.result["usage_reconciliation"]
    assert current_reservation.status == "reserved"
    assert account.reserved_minor == 250
    assert account.unknown_minor == 0
    assert account.settled_minor == 0
    assert marker["status"] == "pending"
    assert marker["reason"] == "provider_read_failed"
    assert "private metadata" not in str(current_attempt.result)

    during_cooldown = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=5,
        now=checked_at + timedelta(seconds=299),
    )
    assert during_cooldown == {"reconciled": 0, "pending": 0, "skipped": 0}
    assert runtime.calls == 1

    after_cooldown = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=5,
        now=checked_at + timedelta(seconds=301),
    )
    assert after_cooldown == {"reconciled": 0, "pending": 1, "skipped": 0}
    assert runtime.calls == 2
    ctx["db"].expire_all()
    assert ctx["db"].query(ProviderSpendAccount).one().reserved_minor == 250



def test_reconciler_selects_latest_retry_even_when_it_crosses_scan_page(spend_context):
    from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage

    ctx = spend_context
    execution, first_attempt = _running_attempt(ctx)
    checked_at = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    session_id = "claude-session-retried-across-page"
    old_finished_at = checked_at - timedelta(days=1)

    first_attempt.runtime = "claude_managed_agents"
    first_attempt.status = ExecutionAttemptStatus.abandoned
    first_attempt.external_run_id = session_id
    first_attempt.finished_at = old_finished_at

    retries = [
        ExecutionAttempt(
            id=str(uuid.uuid4()),
            execution_id=execution.id,
            attempt_number=number,
            runtime="claude_managed_agents",
            status=ExecutionAttemptStatus.abandoned,
            external_run_id=session_id,
            finished_at=old_finished_at,
            result={"attempt_marker": number},
        )
        for number in range(2, 1002)
    ]
    latest_attempt = retries[-1]
    execution.status = ExecutionStatus.failed
    ctx["db"].add_all(retries)
    ctx["db"].commit()

    class Runtime:
        calls = []

        def fetch_idle_session_usage(self, requested_session_id):
            self.calls.append(requested_session_id)
            return {
                "input_tokens": 100,
                "output_tokens": 25,
                "list_cost_minor": 9,
                "currency": "USD",
            }

    runtime = Runtime()
    result = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=1, now=checked_at,
    )

    ctx["db"].refresh(latest_attempt)
    ctx["db"].refresh(first_attempt)
    assert result == {"reconciled": 1, "pending": 0, "skipped": 0}
    assert runtime.calls == [session_id]
    assert latest_attempt.result["usage"]["list_cost_minor"] == 9
    assert first_attempt.result is None

def test_reconciler_scans_past_skipped_rows(spend_context):
    from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage

    ctx = spend_context
    execution, first_attempt = _running_attempt(ctx)
    checked_at = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    old_finished_at = checked_at - timedelta(days=1)
    first_attempt.runtime = "claude_managed_agents"
    first_attempt.status = ExecutionAttemptStatus.abandoned
    first_attempt.external_run_id = "claude-session-recent-0000"
    first_attempt.finished_at = old_finished_at
    first_attempt.result = {
        "usage_reconciliation": {
            "status": "pending",
            "checked_at": (checked_at - timedelta(seconds=60)).isoformat(),
        },
    }

    attempts = []
    for number in range(2, 1001):
        attempts.append(ExecutionAttempt(
            id=str(uuid.uuid4()),
            execution_id=execution.id,
            attempt_number=number,
            runtime="claude_managed_agents",
            status=ExecutionAttemptStatus.abandoned,
            external_run_id=f"claude-session-recent-{number:04d}",
            finished_at=old_finished_at,
            result={
                "usage_reconciliation": {
                    "status": "pending",
                    "checked_at": (checked_at - timedelta(seconds=60)).isoformat(),
                },
            },
        ))

    eligible_attempt = ExecutionAttempt(
        id=str(uuid.uuid4()),
        execution_id=execution.id,
        attempt_number=1001,
        runtime="claude_managed_agents",
        status=ExecutionAttemptStatus.abandoned,
        external_run_id="claude-session-eligible-after-scan-window",
        finished_at=checked_at,
        result={"detail": "no prior reconciliation marker"},
    )
    attempts.append(eligible_attempt)
    execution.status = ExecutionStatus.failed
    ctx["db"].add_all(attempts)
    ctx["db"].commit()

    class Runtime:
        calls = []

        def fetch_idle_session_usage(self, session_id):
            self.calls.append(session_id)
            return {
                "input_tokens": 100,
                "output_tokens": 25,
                "list_cost_minor": 7,
                "currency": "USD",
            }

    runtime = Runtime()
    result = reconcile_abandoned_managed_agent_usage(
        ctx["Session"], runtime=runtime, limit=1, now=checked_at,
    )

    assert result == {"reconciled": 1, "pending": 0, "skipped": 0}
    assert runtime.calls == ["claude-session-eligible-after-scan-window"]



def test_emergency_dispatch_stop_blocks_new_claude_session_reservations(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    ctx["db"].add(ProviderSpendPolicy(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        provider="claude_managed_agents", currency="USD",
        period_kind="calendar_month", limit_minor=None, enabled=False,
        dispatch_enabled=False, created_by=ctx["user_id"],
    ))
    ctx["db"].commit()

    with pytest.raises(ProviderSpendDispatchDisabled):
        reserve_claude_provider_session(
            ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
            worker_id="spend-worker", amount_minor=250,
            now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
        )

    ctx["db"].rollback()
    assert ctx["db"].query(ProviderSpendReservation).count() == 0
    assert ctx["db"].query(ProviderSpendAccount).count() == 0



def test_monthly_spend_limit_fails_execution_without_retry_or_provider_call(
    spend_context, monkeypatch,
):
    ctx = spend_context
    now = datetime.now(timezone.utc)
    period_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    if now.month == 12:
        period_end = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        period_end = datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)
    execution = create_execution(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        task_id=ctx["task_id"], agent_id=ctx["agent_id"],
        requested_by=ctx["user_id"], idempotency_key=f"cap-{uuid.uuid4().hex}",
    )
    ctx["db"].add_all([
        ProviderSpendPolicy(
            org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            provider="claude_managed_agents", currency="USD",
            period_kind="calendar_month", limit_minor=100, enabled=True,
            dispatch_enabled=True, created_by=ctx["user_id"],
        ),
        ProviderSpendAccount(
            org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            provider="claude_managed_agents", currency="USD",
            period_start=period_start, period_end=period_end,
            reserved_minor=0, settled_minor=100, unknown_minor=0, version=1,
        ),
    ])
    ctx["db"].commit()

    import app.worker.processor as processor
    provider_calls = []

    class Runtime:
        def start(self, request):
            request.reserve_provider_session()
            provider_calls.append("create")
            raise AssertionError("provider create must not run after cap rejection")

    monkeypatch.setattr(processor, "get_runtime", lambda runtime_name: Runtime())
    processed = processor.process_one_execution(
        worker_id="spend-cap-worker", session_factory=ctx["Session"],
    )

    assert processed == execution.id
    ctx["db"].expire_all()
    saved = ctx["db"].get(Execution, execution.id)
    assert saved.status == ExecutionStatus.failed
    assert saved.error_code == "PROVIDER_SPEND_LIMIT_EXCEEDED"
    assert saved.next_retry_at is None
    assert provider_calls == []
    assert ctx["db"].query(ProviderSpendReservation).count() == 0
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert account.reserved_minor == 0
    assert account.settled_minor == 100


def test_emergency_dispatch_stop_fails_execution_without_retry_or_provider_call(
    spend_context, monkeypatch,
):
    ctx = spend_context
    execution = create_execution(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        task_id=ctx["task_id"], agent_id=ctx["agent_id"],
        requested_by=ctx["user_id"], idempotency_key=f"stop-{uuid.uuid4().hex}",
    )
    ctx["db"].add(ProviderSpendPolicy(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        provider="claude_managed_agents", currency="USD",
        period_kind="calendar_month", limit_minor=None, enabled=False,
        dispatch_enabled=False, created_by=ctx["user_id"],
    ))
    ctx["db"].commit()

    import app.worker.processor as processor

    class Runtime:
        def start(self, request):
            request.reserve_provider_session()
            raise AssertionError("provider session creation must not be reached")

    monkeypatch.setattr(processor, "get_runtime", lambda runtime_name: Runtime())
    processed = processor.process_one_execution(
        worker_id="spend-worker", session_factory=ctx["Session"],
    )

    assert processed == execution.id
    ctx["db"].expire_all()
    saved = ctx["db"].get(Execution, execution.id)
    assert saved.status == ExecutionStatus.failed
    assert saved.error_code == "PROVIDER_DISPATCH_DISABLED"
    assert saved.next_retry_at is None
    assert ctx["db"].query(ProviderSpendReservation).count() == 0
    assert ctx["db"].query(ProviderSpendAccount).count() == 0

def test_provider_spend_account_rejects_bucket_increment_past_bigint_limit():
    from types import SimpleNamespace
    from app.provider_spend import _ensure_provider_spend_account_capacity

    maximum = 9_223_372_036_854_775_807
    account = SimpleNamespace(
        reserved_minor=maximum, settled_minor=0, unknown_minor=0, version=1,
    )

    with pytest.raises(ProviderSpendReservationError, match="BIGINT"):
        _ensure_provider_spend_account_capacity(account, reserved_minor=1)


def test_provider_spend_account_rejects_settlement_bucket_increment_past_bigint_limit():
    from types import SimpleNamespace
    from app.provider_spend import _ensure_provider_spend_account_capacity

    maximum = 9_223_372_036_854_775_807
    account = SimpleNamespace(
        reserved_minor=0, settled_minor=maximum - 1, unknown_minor=0, version=1,
    )

    with pytest.raises(ProviderSpendReservationError, match="BIGINT"):
        _ensure_provider_spend_account_capacity(account, settled_minor=2)


def test_provider_spend_account_rejects_version_increment_past_integer_limit():
    from types import SimpleNamespace
    from app.provider_spend import _ensure_provider_spend_account_capacity

    account = SimpleNamespace(
        reserved_minor=0, settled_minor=0, unknown_minor=0, version=2_147_483_647,
    )

    with pytest.raises(ProviderSpendReservationError, match="version"):
        _ensure_provider_spend_account_capacity(account, reserved_minor=1)


def test_later_authoritative_cumulative_snapshot_replaces_prior_settlement(spend_context):
    ctx = spend_context
    execution, attempt = _running_attempt(ctx)
    reservation = reserve_claude_provider_session(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", amount_minor=250,
        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
    )
    ctx["db"].commit()
    attach_external_run_id(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="spend-worker", external_run_id="claude-session-cumulative",
    )
    ctx["db"].commit()

    first_usage = {
        "input_tokens": 5000, "output_tokens": 2000,
        "list_cost_minor": 400, "currency": "USD",
    }
    second_usage = {
        "input_tokens": 7000, "output_tokens": 3000,
        "list_cost_minor": 525, "currency": "USD",
    }
    corrected_usage = {
        "input_tokens": 6800, "output_tokens": 2900,
        "list_cost_minor": 500, "currency": "USD",
    }
    older_usage = {
        "input_tokens": 4000, "output_tokens": 1500,
        "list_cost_minor": 300, "currency": "USD",
    }

    def add_observation(usage, observed_at):
        observation = ProviderUsageObservation(
            org_id=execution.org_id,
            workspace_id=execution.workspace_id,
            execution_id=execution.id,
            attempt_id=attempt.id,
            provider="claude_managed_agents",
            provider_session_id="claude-session-cumulative",
            source="provider_session_reconciliation",
            snapshot_sha256=_provider_usage_snapshot_sha256(usage),
            usage=usage,
            observed_at=observed_at,
        )
        ctx["db"].add(observation)
        ctx["db"].flush()
        return observation

    first_at = datetime(2026, 11, 30, 12, 1, tzinfo=timezone.utc)
    second_at = datetime(2026, 11, 30, 12, 10, tzinfo=timezone.utc)
    corrected_at = datetime(2026, 11, 30, 12, 20, tzinfo=timezone.utc)
    older_at = datetime(2026, 11, 30, 11, 55, tzinfo=timezone.utc)
    first_observation = add_observation(first_usage, first_at)
    settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        usage=first_usage, now=first_at,
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    assert account.settled_minor == 400
    assert reservation.status == "settled"

    second_observation = add_observation(second_usage, second_at)
    settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        usage=second_usage, now=second_at,
    )
    ctx["db"].commit()

    account = ctx["db"].query(ProviderSpendAccount).one()
    entries = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).order_by(ProviderSpendLedgerEntry.created_at.asc()).all()
    assert account.settled_minor == 525
    assert account.reserved_minor == account.unknown_minor == 0
    assert {entry.amount_minor for entry in entries} == {400, 525}
    assert {entry.observation_id for entry in entries} == {
        first_observation.id, second_observation.id,
    }
    assert len({entry.idempotency_key for entry in entries}) == 2

    # A later authoritative correction can also reduce the booked cumulative
    # amount without treating the new snapshot as an additive charge.
    corrected_observation = add_observation(corrected_usage, corrected_at)
    settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        usage=corrected_usage, now=corrected_at,
    )
    ctx["db"].commit()
    account = ctx["db"].query(ProviderSpendAccount).one()
    assert account.settled_minor == 500
    corrected_entry = ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, observation_id=corrected_observation.id,
    ).one()
    assert corrected_entry.amount_minor == 500

    # A duplicate latest observation is idempotent.
    settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        usage=corrected_usage, now=corrected_at + timedelta(minutes=1),
    )
    ctx["db"].commit()
    assert ctx["db"].query(ProviderSpendAccount).one().settled_minor == 500
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 3

    # An older observation arriving late cannot overwrite the latest snapshot.
    add_observation(older_usage, older_at)
    settle_claude_provider_session_from_usage(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        usage=older_usage, now=older_at,
    )
    ctx["db"].commit()
    assert ctx["db"].query(ProviderSpendAccount).one().settled_minor == 500
    assert ctx["db"].query(ProviderSpendLedgerEntry).filter_by(
        reservation_id=reservation.id, event_type="settled",
    ).count() == 3
