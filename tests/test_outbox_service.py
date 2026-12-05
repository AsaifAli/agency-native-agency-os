import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.domain_models import Lead  # Register leads table in shared metadata.
from app.models import Organization, Workspace
from app.telephony.models import OutboxEvent
from app.outbox_service import (
    claim_outbox_batch,
    dispatch_outbox_batch,
    reconcile_outbox_events,
)


@pytest.fixture
def outbox_context(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'outbox-tests.db'}",
        connect_args={"check_same_thread": False},
    )
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:10]
    org = Organization(name=f"Outbox Org {suffix}")
    db.add(org)
    db.flush()
    workspace = Workspace(id=f"outbox-ws-{suffix}", org_id=org.id, name="Outbox Workspace")
    db.add(workspace)
    db.commit()
    try:
        yield {"db": db, "Session": Session, "org_id": org.id, "workspace_id": workspace.id}
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def add_event(ctx, **overrides):
    values = {
        "org_id": ctx["org_id"],
        "workspace_id": ctx["workspace_id"],
        "event_type": "test.event",
        "schema_version": 1,
        "aggregate_type": "test",
        "aggregate_id": str(uuid.uuid4()),
        "idempotency_key": f"test:{uuid.uuid4().hex}",
        "payload": {"safe": True},
    }
    values.update(overrides)
    row = OutboxEvent(**values)
    ctx["db"].add(row)
    ctx["db"].commit()
    return row.id


def test_safe_error_type_uses_an_allowlist_and_never_exposes_legacy_prefixes():
    from app.outbox_service import _safe_error_type

    assert _safe_error_type("TimeoutError: delivery handler failed") == "TimeoutError"
    assert _safe_error_type("ReadTimeout: delivery handler failed") == "ReadTimeout"
    assert _safe_error_type("AnthropicApiKeyException: sk-ant-secret") == "DeliveryError"
    assert _safe_error_type("sk-proj-secret: provider rejected request") == "DeliveryError"
    assert _safe_error_type("invalid legacy error text") == "DeliveryError"
    assert _safe_error_type(None) == "DeliveryError"


def test_claim_is_scoped_to_registered_event_types_and_sets_lease(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)
    messages = claim_outbox_batch(
        ctx["db"], worker_id="outbox-worker-1", event_types={"test.event"},
        limit=10, lease_seconds=60,
    )
    ctx["db"].commit()
    assert [m.id for m in messages] == [event_id]
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert row.status == "processing"
    assert row.attempts == 1
    assert row.claimed_by == "outbox-worker-1"
    assert row.lease_expires_at is not None


def test_unknown_event_type_is_not_claimed(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)
    assert claim_outbox_batch(
        ctx["db"], worker_id="worker", event_types={"unhandled.event"}
    ) == []
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert row.status == "pending"
    assert row.attempts == 0


def test_dispatch_marks_success_published_and_passes_idempotency_key(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)
    received = []
    result = dispatch_outbox_batch(
        ctx["Session"], worker_id="worker-success",
        handlers={"test.event": lambda message: received.append(message.idempotency_key)},
    )
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (1, 0, 0)
    assert received == [row.idempotency_key]
    assert row.status == "published"
    assert row.published_at is not None
    assert row.claimed_by is None


def test_dispatch_failure_retries_and_redacts_credentials(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)

    def fail(_message):
        raise RuntimeError("provider failed Bearer supersecret api_key=abc123")

    result = dispatch_outbox_batch(
        ctx["Session"], worker_id="worker-fail", handlers={"test.event": fail},
        base_retry_seconds=1, max_retry_seconds=2,
    )
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (0, 1, 0)
    assert row.status == "pending"
    assert "supersecret" not in row.last_error
    assert "abc123" not in row.last_error
    assert row.last_error == "RuntimeError: delivery handler failed"
    assert "provider failed" not in row.last_error
    available_at = row.available_at
    if available_at.tzinfo is None:
        available_at = available_at.replace(tzinfo=timezone.utc)
    assert available_at > datetime.now(timezone.utc) - timedelta(seconds=1)


def test_exhausted_delivery_moves_to_dead_letter(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx, max_attempts=1)
    result = dispatch_outbox_batch(
        ctx["Session"], worker_id="worker-dead", handlers={
            "test.event": lambda _message: (_ for _ in ()).throw(RuntimeError("no"))
        },
    )
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (0, 0, 1)
    assert row.status == "dead_letter"
    assert row.attempts == 1


def test_reconcile_requeues_expired_processing_lease(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    row.status = "processing"
    row.claimed_by = "crashed-worker"
    row.attempts = 1
    row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    ctx["db"].commit()

    assert reconcile_outbox_events(ctx["db"], limit=10) == (1, 0)
    ctx["db"].commit()
    assert row.status == "pending"
    assert row.claimed_by is None
    assert row.lease_expires_at is None

def test_outbox_model_declares_lease_recovery_index():
    index_names = {
        index.name
        for index in OutboxEvent.__table__.indexes
    }

    assert "ix_outbox_dispatch" in index_names
    assert "ix_outbox_lease_recovery" in index_names


def test_outbox_summary_is_workspace_scoped_and_never_returns_payload(outbox_context):
    from app.outbox_service import summarize_outbox

    ctx = outbox_context
    now = datetime.now(timezone.utc)
    add_event(
        ctx,
        payload={"secret": "must-not-leak"},
        created_at=now - timedelta(seconds=90),
        available_at=now - timedelta(seconds=90),
    )
    add_event(ctx, status="published")

    other_workspace = Workspace(
        id=f"other-{uuid.uuid4().hex[:10]}", org_id=ctx["org_id"],
        name="Other Workspace",
    )
    ctx["db"].add(other_workspace)
    ctx["db"].commit()
    add_event({
        **ctx, "workspace_id": other_workspace.id,
    }, payload={"other_workspace": True})

    summary = summarize_outbox(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], now=now,
    )
    assert summary["counts"] == {
        "pending": 1, "processing": 0, "published": 1, "dead_letter": 0,
    }
    assert summary["total"] == 2
    assert summary["oldest_pending_age_seconds"] == 90
    assert "payload" not in summary
    assert "secret" not in str(summary)
    assert "other_workspace" not in str(summary)


def test_outbox_summary_reports_expired_and_exhausted_work(outbox_context):
    from app.outbox_service import summarize_outbox

    ctx = outbox_context
    add_event(ctx, status="processing", claimed_by="stale-worker",
              lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=10))
    add_event(ctx, attempts=8, max_attempts=8)
    summary = summarize_outbox(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        now=datetime.now(timezone.utc),
    )
    assert summary["expired_leases"] == 1
    assert summary["exhausted_pending"] == 1

def test_dispatch_renews_lease_during_long_running_handler(outbox_context):
    import time

    ctx = outbox_context
    event_id = add_event(ctx)

    def long_handler(_message):
        # Force the lease close to expiry while the handler remains active long enough for multiple heartbeat cycles.
        with ctx["Session"]() as db:
            row = db.query(OutboxEvent).filter_by(id=event_id).one()
            row.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=1.0)
            db.commit()
        time.sleep(1.25)

    result = dispatch_outbox_batch(
        ctx["Session"],
        worker_id="worker-long-handler",
        handlers={"test.event": long_handler},
        lease_seconds=15,
        heartbeat_interval_seconds=0.02,
    )

    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (1, 0, 0)
    assert row.status == "published"


def test_outbox_summary_evaluates_configurable_warning_thresholds(outbox_context, monkeypatch):
    from app.config import settings
    from app.outbox_service import summarize_outbox

    ctx = outbox_context
    now = datetime.now(timezone.utc)
    add_event(
        ctx,
        created_at=now - timedelta(seconds=120),
        available_at=now - timedelta(seconds=120),
    )
    add_event(
        ctx,
        status="processing",
        claimed_by="expired-worker",
        lease_expires_at=now - timedelta(seconds=5),
    )
    add_event(ctx, status="dead_letter", attempts=3, max_attempts=3)

    monkeypatch.setattr(settings, "outbox_pending_age_warning_seconds", 60)
    monkeypatch.setattr(settings, "outbox_expired_lease_warning_count", 1)
    monkeypatch.setattr(settings, "outbox_dead_letter_warning_count", 1)

    summary = summarize_outbox(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], now=now,
    )

    assert summary["health"] == "warning"
    assert summary["alerts"] == [
        "pending_age_exceeded",
        "expired_leases_detected",
        "dead_letter_threshold_exceeded",
    ]
    assert summary["thresholds"] == {
        "pending_age_warning_seconds": 60,
        "expired_lease_warning_count": 1,
        "dead_letter_warning_count": 1,
        "exhausted_pending_warning_count": 1,
    }


def test_outbox_summary_does_not_warn_for_pending_retry_still_in_backoff(
    outbox_context, monkeypatch,
):
    from app.config import settings
    from app.outbox_service import summarize_outbox

    ctx = outbox_context
    now = datetime.now(timezone.utc)
    add_event(
        ctx,
        created_at=now - timedelta(hours=2),
        available_at=now + timedelta(minutes=5),
    )
    monkeypatch.setattr(settings, "outbox_pending_age_warning_seconds", 60)

    summary = summarize_outbox(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], now=now,
    )

    assert summary["counts"]["pending"] == 1
    assert summary["oldest_pending_at"] is None
    assert summary["oldest_pending_age_seconds"] is None
    assert "pending_age_exceeded" not in summary["alerts"]


def test_outbox_summary_warns_when_pending_events_have_exhausted_attempts(outbox_context, monkeypatch):
    from app.config import settings
    from app.outbox_service import summarize_outbox

    ctx = outbox_context
    add_event(ctx, attempts=4, max_attempts=4)
    monkeypatch.setattr(settings, "outbox_pending_age_warning_seconds", 900)
    monkeypatch.setattr(settings, "outbox_expired_lease_warning_count", 10)
    monkeypatch.setattr(settings, "outbox_dead_letter_warning_count", 10)
    monkeypatch.setattr(settings, "outbox_exhausted_pending_warning_count", 1)

    summary = summarize_outbox(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        now=datetime.now(timezone.utc),
    )

    assert summary["health"] == "warning"
    assert summary["alerts"] == ["exhausted_pending_detected"]
    assert summary["exhausted_pending"] == 1
    assert summary["thresholds"]["exhausted_pending_warning_count"] == 1


def test_redelivery_after_consumer_commit_before_outbox_ack_is_idempotent(
    outbox_context, monkeypatch,
):
    """A crash after consumer commit must not duplicate its side effect."""
    from sqlalchemy import Column, MetaData, String, Table, func, select
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    import app.outbox_service as outbox_module

    ctx = outbox_context
    event_id = add_event(ctx)

    # Model the consumer's durable idempotency ledger independently of the
    # outbox. The unique key makes replay safe across worker/process restarts.
    consumer_metadata = MetaData()
    consumer_receipts = Table(
        "test_consumer_receipts",
        consumer_metadata,
        Column("idempotency_key", String, primary_key=True),
        Column("side_effect", String, nullable=False),
    )
    consumer_metadata.create_all(ctx["db"].get_bind())
    observed_keys = []

    def idempotent_consumer(message):
        observed_keys.append(message.idempotency_key)
        with ctx["Session"]() as consumer_db:
            consumer_db.execute(
                sqlite_insert(consumer_receipts)
                .values(
                    idempotency_key=message.idempotency_key,
                    side_effect=f"created:{message.aggregate_id}",
                )
                .on_conflict_do_nothing(index_elements=["idempotency_key"])
            )
            consumer_db.commit()

    real_acknowledge = outbox_module._acknowledge

    def crash_before_ack(*_args, **_kwargs):
        raise RuntimeError("simulated process crash before acknowledgement")

    monkeypatch.setattr(outbox_module, "_acknowledge", crash_before_ack)
    with pytest.raises(RuntimeError, match="simulated process crash"):
        dispatch_outbox_batch(
            ctx["Session"], worker_id="crash-worker",
            handlers={"test.event": idempotent_consumer},
        )

    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert row.status == "processing"
    assert row.attempts == 1
    with ctx["Session"]() as consumer_db:
        assert consumer_db.execute(
            select(func.count()).select_from(consumer_receipts)
        ).scalar_one() == 1

    # Simulate lease expiry after the worker process has disappeared.
    row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    ctx["db"].commit()
    assert reconcile_outbox_events(ctx["db"], limit=10) == (1, 0)
    ctx["db"].commit()
    assert row.status == "pending"

    monkeypatch.setattr(outbox_module, "_acknowledge", real_acknowledge)
    result = dispatch_outbox_batch(
        ctx["Session"], worker_id="recovery-worker",
        handlers={"test.event": idempotent_consumer},
    )

    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    ctx["db"].refresh(row)
    with ctx["Session"]() as consumer_db:
        receipt_count = consumer_db.execute(
            select(func.count()).select_from(consumer_receipts)
        ).scalar_one()
        receipt = consumer_db.execute(select(consumer_receipts)).one()

    assert result == (1, 0, 0)
    assert row.status == "published"
    assert row.attempts == 2
    assert observed_keys == [row.idempotency_key, row.idempotency_key]
    assert receipt_count == 1
    assert receipt.side_effect == f"created:{row.aggregate_id}"


def test_dispatch_rejects_invalid_heartbeat_interval_before_claiming(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)
    with pytest.raises(ValueError, match="heartbeat_interval_seconds"):
        dispatch_outbox_batch(
            ctx["Session"], worker_id="worker-invalid-heartbeat",
            handlers={"test.event": lambda _message: None}, lease_seconds=15,
            heartbeat_interval_seconds=15,
        )
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert row.status == "pending"
    assert row.attempts == 0


def test_expired_owner_cannot_acknowledge_delivery(outbox_context):
    from app.outbox_service import OutboxOwnershipError, _acknowledge, _message

    ctx = outbox_context
    event_id = add_event(ctx)
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    row.status = "processing"
    row.claimed_by = "expired-worker"
    row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    message = _message(row)
    ctx["db"].commit()

    with pytest.raises(OutboxOwnershipError):
        _acknowledge(ctx["Session"], message=message, worker_id="expired-worker")

    ctx["db"].expire_all()
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert row.status == "processing"
    assert row.claimed_by == "expired-worker"


def test_expired_handler_failure_is_not_counted_as_a_retry(outbox_context):
    ctx = outbox_context
    event_id = add_event(ctx)

    def expire_then_fail(_message):
        with ctx["Session"]() as db:
            row = db.query(OutboxEvent).filter_by(id=event_id).one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        raise RuntimeError("late handler failure")

    result = dispatch_outbox_batch(
        ctx["Session"], worker_id="expired-handler",
        handlers={"test.event": expire_then_fail}, lease_seconds=15,
        heartbeat_interval_seconds=4,
    )
    ctx["db"].expire_all()
    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (0, 0, 0)
    assert row.status == "processing"
    assert row.claimed_by == "expired-handler"
    lease_expiry = row.lease_expires_at
    if lease_expiry.tzinfo is None:
        lease_expiry = lease_expiry.replace(tzinfo=timezone.utc)
    assert lease_expiry <= datetime.now(timezone.utc)


def test_dispatch_renews_leases_for_events_waiting_in_claimed_batch(outbox_context):
    ctx = outbox_context
    batch_created_at = datetime.now(timezone.utc)
    first_id = add_event(ctx, available_at=batch_created_at, created_at=batch_created_at)
    second_id = add_event(
        ctx, available_at=batch_created_at,
        created_at=batch_created_at + timedelta(microseconds=1),
    )
    first_started = threading.Event()
    release_first = threading.Event()
    delivered = []

    def handler(message):
        delivered.append(message.id)
        if message.id == first_id:
            first_started.set()
            assert release_first.wait(timeout=3)

    dispatch_thread = threading.Thread(
        target=lambda: dispatch_outbox_batch(
            ctx["Session"], worker_id="batch-heartbeat-worker",
            handlers={"test.event": handler}, limit=2, lease_seconds=15,
            heartbeat_interval_seconds=0.02,
        ),
        daemon=True,
    )
    dispatch_thread.start()
    try:
        assert first_started.wait(timeout=2)
        with ctx["Session"]() as db:
            second = db.query(OutboxEvent).filter_by(id=second_id).one()
            initial_expiry = second.lease_expires_at
        time.sleep(0.08)
        with ctx["Session"]() as db:
            second = db.query(OutboxEvent).filter_by(id=second_id).one()
            renewed_expiry = second.lease_expires_at
        assert renewed_expiry > initial_expiry
    finally:
        release_first.set()
        dispatch_thread.join(timeout=3)
    assert not dispatch_thread.is_alive()
    assert set(delivered) == {first_id, second_id}

def test_dispatch_does_not_ack_after_lease_is_reclaimed_during_handler(outbox_context):
    """A handler finishing after lease loss cannot publish another worker's claim."""
    ctx = outbox_context
    event_id = add_event(ctx)

    def handler(_message):
        # Simulate another worker reclaiming the event while this handler is
        # still running. The claim generation changes even if worker IDs match.
        with ctx["Session"]() as db:
            row = db.query(OutboxEvent).filter_by(id=event_id).one()
            row.attempts += 1
            row.claimed_by = "replacement-worker"
            row.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)
            db.commit()
        time.sleep(0.05)

    result = dispatch_outbox_batch(
        ctx["Session"],
        worker_id="original-worker",
        handlers={"test.event": handler},
        lease_seconds=15,
        heartbeat_interval_seconds=0.01,
    )

    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    assert result == (0, 0, 0)
    assert row.status == "processing"
    assert row.claimed_by == "replacement-worker"
    assert row.attempts == 2
    assert row.published_at is None



def test_acknowledge_accepts_atomic_consumer_completion_for_same_claim_generation(outbox_context):
    from app.outbox_service import _acknowledge

    ctx = outbox_context
    event_id = add_event(ctx)
    messages = claim_outbox_batch(
        ctx["db"], worker_id="atomic-worker", event_types={"test.event"},
        limit=1, lease_seconds=60,
    )
    ctx["db"].commit()
    message = messages[0]

    row = ctx["db"].query(OutboxEvent).filter_by(id=event_id).one()
    row.status = "published"
    row.published_at = datetime.now(timezone.utc)
    row.claimed_by = None
    row.lease_expires_at = None
    ctx["db"].commit()

    # A capability RPC may atomically commit its domain transition and outbox
    # acknowledgement. The dispatcher acknowledgement must treat that same
    # attempt as complete rather than misclassifying it as lost ownership.
    _acknowledge(ctx["Session"], message=message, worker_id="atomic-worker")

    assert row.status == "published"
    assert row.attempts == 1
