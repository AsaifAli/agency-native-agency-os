import json
import os
from concurrent.futures import ThreadPoolExecutor
import select
import subprocess
import sys
import uuid
from threading import Barrier

import pytest

from app.config import settings
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.execution_service import create_execution
from app.models import (
    Agent,
    AuditEvent,
    DataClass,
    Execution,
    ExecutionStatus,
    ExecutionAttempt,
    ExecutionAttemptStatus,
    Organization,
    Task,
    User,
    Workspace,
)
from app.worker_service import (
    claim_next_execution,
    recover_expired_execution_leases,
    _record_provider_usage_observation,
)
from datetime import datetime, timedelta, timezone
import app.security_models  # noqa: F401 — register security FK metadata
from app.telephony.models import OutboxEvent
from app.outbox_service import (
    OutboxOwnershipError,
    _acknowledge,
    _record_failure,
    _renew_lease,
    dispatch_outbox_batch,
    reconcile_outbox_events,
    claim_outbox_batch,
)


def test_postgres_workers_claim_different_executions(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL concurrency test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    org_id = None
    workspace_id = None
    task_id = None
    agent_id = None
    user_id = None
    execution_ids = []

    try:
        with engine.connect() as connection:
            database_name = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            assert database_name == "agency_os_worker_test"

            migration_version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert migration_version, "Database migrations must be applied"

        setup = Session()
        try:
            suffix = uuid.uuid4().hex[:12]

            user = User(
                email=f"pg-worker-{suffix}@test.local",
                display_name="PostgreSQL Worker Test",
            )
            org = Organization(name=f"PostgreSQL Worker Test {suffix}")
            setup.add_all([user, org])
            setup.flush()

            workspace = Workspace(
                id=f"pg-ws-{suffix}",
                org_id=org.id,
                name="PostgreSQL Worker Test Workspace",
            )
            setup.add(workspace)
            setup.flush()

            agent = Agent(
                org_id=org.id,
                workspace_id=workspace.id,
                name=f"PostgreSQL Worker Agent {suffix}",
                runtime="mock",
                data_class=DataClass.synthetic,
                enabled=True,
            )
            task = Task(
                org_id=org.id,
                workspace_id=workspace.id,
                title="PostgreSQL concurrent claim test",
                description="Synthetic test task",
                created_by=user.id,
            )
            setup.add_all([agent, task])
            setup.flush()

            org_id = org.id
            workspace_id = workspace.id
            task_id = task.id
            agent_id = agent.id
            user_id = user.id

            first = create_execution(
                setup,
                org_id=org_id,
                workspace_id=workspace_id,
                task_id=task_id,
                agent_id=agent_id,
                requested_by=user_id,
                idempotency_key=f"pg-worker-{suffix}-1",
            )
            second = create_execution(
                setup,
                org_id=org_id,
                workspace_id=workspace_id,
                task_id=task_id,
                agent_id=agent_id,
                requested_by=user_id,
                idempotency_key=f"pg-worker-{suffix}-2",
            )
            # Keep this fixture ahead of unrelated queued rows in the shared
            # disposable database. The first row simulates a stale denormalized
            # counter: persisted attempt history is ahead of attempt_count.
            first.queued_at = datetime(1900, 1, 1, tzinfo=timezone.utc)
            second.queued_at = datetime(1900, 1, 2, tzinfo=timezone.utc)
            setup.add(ExecutionAttempt(
                execution_id=first.id,
                attempt_number=1,
                runtime="mock",
                status=ExecutionAttemptStatus.abandoned,
                finished_at=datetime(1900, 1, 1, tzinfo=timezone.utc),
            ))
            execution_ids = [first.id, second.id]
            setup.commit()
        finally:
            setup.close()

        worker_a = Session()
        worker_b = Session()

        try:
            # Both sessions have a short lock timeout. If SKIP LOCKED
            # regresses, the second claim fails instead of hanging.
            worker_a.execute(text("SET LOCAL lock_timeout = '2s'"))
            worker_b.execute(text("SET LOCAL lock_timeout = '2s'"))

            claim_a = claim_next_execution(
                worker_a,
                worker_id=f"postgres-worker-a-{uuid.uuid4().hex[:8]}",
            )
            assert claim_a is not None

            # Worker A deliberately keeps its transaction open and its
            # execution row locked while worker B attempts to claim.
            claim_b = claim_next_execution(
                worker_b,
                worker_id=f"postgres-worker-b-{uuid.uuid4().hex[:8]}",
            )
            assert claim_b is not None

            execution_a, attempt_a = claim_a
            execution_b, attempt_b = claim_b

            assert execution_a.id != execution_b.id
            assert {execution_a.id, execution_b.id} == set(execution_ids)
            assert attempt_a.execution_id == execution_a.id
            assert attempt_b.execution_id == execution_b.id
            assert attempt_a.attempt_number == 2
            assert attempt_b.attempt_number == 1
            assert attempt_a.worker_id != attempt_b.worker_id

            worker_a.commit()
            worker_b.commit()
        finally:
            worker_a.rollback()
            worker_b.rollback()
            worker_a.close()
            worker_b.close()

        verification = Session()
        try:
            attempts = (
                verification.query(ExecutionAttempt)
                .filter(ExecutionAttempt.execution_id.in_(execution_ids))
                .all()
            )
            assert len(attempts) == 3
            assert {
                (attempt.execution_id, attempt.attempt_number)
                for attempt in attempts
            } == {
                (execution_ids[0], 1),
                (execution_ids[0], 2),
                (execution_ids[1], 1),
            }

            events = (
                verification.query(AuditEvent)
                .filter(
                    AuditEvent.event_type == "execution.claimed",
                    AuditEvent.resource_id.in_(execution_ids),
                )
                .all()
            )
            assert len(events) == 2
            assert {event.resource_id for event in events} == set(execution_ids)
        finally:
            verification.close()

        # Simulate a worker process disappearing after its claim was committed.
        # The persisted lease expiry must make the attempt recoverable.
        recovery = Session()
        try:
            crashed_attempt = (
                recovery.query(ExecutionAttempt)
                .filter(
                    ExecutionAttempt.execution_id == execution_ids[0],
                    ExecutionAttempt.attempt_number == 2,
                )
                .one()
            )
            crashed_attempt.lease_expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=5)
            )
            recovery.commit()

            recovered_count = recover_expired_execution_leases(
                recovery,
                base_delay_seconds=5,
                max_delay_seconds=30,
            )
            # Recovery is intentionally global across workspaces. A prior test may
            # leave another expired lease in this shared disposable database; assert
            # this invocation recovered work, then verify this execution specifically.
            assert recovered_count >= 1
            recovery.commit()

            recovered_execution = recovery.query(Execution).filter(
                Execution.id == execution_ids[0]
            ).one()
            recovered_attempt = recovery.query(ExecutionAttempt).filter(
                ExecutionAttempt.id == crashed_attempt.id
            ).one()
            assert recovered_execution.status.value == "retry_wait"
            assert recovered_execution.next_retry_at is not None
            assert recovered_attempt.status.value == "abandoned"
            assert recovered_attempt.lease_expires_at is None
            assert recovered_attempt.error_code == "WORKER_LEASE_EXPIRED"

            recovery_event = recovery.query(AuditEvent).filter_by(
                event_type="execution.attempt_abandoned",
                resource_id=recovered_attempt.id,
            ).one()
            assert recovery_event.payload["error_code"] == "WORKER_LEASE_EXPIRED"
            assert recovery_event.payload["worker_id"].startswith(
                "postgres-worker-"
            )
        finally:
            recovery.close()

    finally:
        # Remove only records created by this test.
        if org_id is not None:
            cleanup = Session()
            try:
                if execution_ids:
                    # Recovery emits attempt-scoped audit rows as well.
                    cleanup.query(AuditEvent).filter(
                        AuditEvent.org_id == org_id
                    ).delete(synchronize_session=False)
                    cleanup.query(ExecutionAttempt).filter(
                        ExecutionAttempt.execution_id.in_(execution_ids)
                    ).delete(synchronize_session=False)
                    cleanup.query(Execution).filter(
                        Execution.id.in_(execution_ids)
                    ).delete(synchronize_session=False)

                if task_id:
                    cleanup.query(Task).filter(Task.id == task_id).delete(
                        synchronize_session=False
                    )
                # Agent configuration versions are immutable and deliberately
                # RESTRICT agent deletion. Keep the isolated org/workspace/agent
                # fixture rows; the CI database is ephemeral and IDs are unique.
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()

        engine.dispose()

def test_postgres_provider_usage_observation_is_concurrency_safe(monkeypatch):
    """Two workers recording the same snapshot create one ledger row and audit event."""
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL for PostgreSQL usage concurrency test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: usage concurrency test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_size=5, max_overflow=0, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    org_id = execution_id = attempt_id = None
    usage = {"input_tokens": 31, "output_tokens": 12}
    insert_barrier = Barrier(2)
    listener_registered = False

    def synchronize_duplicate_inserts(connection, cursor, statement, parameters, context, executemany):
        if "insert into provider_usage_observations" in statement.lower():
            insert_barrier.wait(timeout=20)

    try:
        with Session() as setup:
            suffix = uuid.uuid4().hex[:12]
            user = User(email=f"usage-race-{suffix}@test.local")
            org = Organization(name=f"Usage race {suffix}")
            setup.add_all([user, org])
            setup.flush()
            workspace = Workspace(
                id=f"usage-race-ws-{suffix}", org_id=org.id,
                name="Usage race workspace",
            )
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Usage race agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Concurrent usage observation",
                description="Synthetic idempotency test", created_by=user.id,
            )
            setup.add(workspace)
            setup.flush()
            setup.add_all([agent, task])
            setup.flush()
            execution = create_execution(
                setup, org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"usage-race-{suffix}",
            )
            now = datetime.now(timezone.utc)
            execution.status = ExecutionStatus.succeeded
            execution.attempt_count = 1
            execution.finished_at = now
            attempt = ExecutionAttempt(
                execution_id=execution.id, attempt_number=1,
                runtime=execution.runtime, status=ExecutionAttemptStatus.succeeded,
                finished_at=now, result={"usage": usage},
            )
            setup.add(attempt)
            setup.flush()
            org_id, execution_id, attempt_id = org.id, execution.id, attempt.id
            setup.commit()

        def record_same_snapshot():
            with Session() as db:
                execution = db.get(Execution, execution_id)
                attempt = db.get(ExecutionAttempt, attempt_id)
                assert execution is not None and attempt is not None
                _record_provider_usage_observation(
                    db, execution, attempt, usage, source="runtime_result",
                )
                db.commit()

        event.listen(engine, "before_cursor_execute", synchronize_duplicate_inserts)
        listener_registered = True
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(record_same_snapshot) for _ in range(2)]
                for future in futures:
                    future.result(timeout=30)
        finally:
            event.remove(engine, "before_cursor_execute", synchronize_duplicate_inserts)
            listener_registered = False

        with Session() as verify:
            observation_count = verify.execute(text("""
                SELECT count(*) FROM public.provider_usage_observations
                WHERE execution_id = :execution_id AND attempt_id = :attempt_id
            """), {"execution_id": execution_id, "attempt_id": attempt_id}).scalar_one()
            audit_count = verify.execute(text("""
                SELECT count(*) FROM public.audit_events
                WHERE event_type = 'execution.provider_usage_observed'
                  AND resource_type = 'execution_attempt'
                  AND resource_id = :attempt_id
            """), {"attempt_id": attempt_id}).scalar_one()
            assert observation_count == 1
            assert audit_count == 1
    finally:
        if listener_registered:
            event.remove(engine, "before_cursor_execute", synchronize_duplicate_inserts)
        if execution_id and attempt_id:
            with engine.begin() as connection:
                connection.execute(text("""
                    DELETE FROM public.provider_usage_observations
                    WHERE execution_id = :execution_id
                """), {"execution_id": execution_id})
                connection.execute(text("""
                    DELETE FROM public.audit_events
                    WHERE event_type = 'execution.provider_usage_observed'
                      AND resource_type = 'execution_attempt'
                      AND resource_id = :attempt_id
                """), {"attempt_id": attempt_id})
                connection.execute(
                    text("DELETE FROM public.execution_attempts WHERE id = :attempt_id"),
                    {"attempt_id": attempt_id},
                )
                connection.execute(
                    text("DELETE FROM public.executions WHERE id = :execution_id"),
                    {"execution_id": execution_id},
                )
        engine.dispose()


def test_postgres_outbox_workers_claim_different_events(monkeypatch):
    """PostgreSQL SKIP LOCKED prevents two dispatchers claiming one event."""
    from app.telephony.models import OutboxEvent
    from app.outbox_service import claim_outbox_batch

    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox concurrency test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    org_id = workspace_id = None
    event_ids = []
    suffix = uuid.uuid4().hex[:12]
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_database()")).scalar_one() == "agency_os_worker_test"
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()

        setup = Session()
        try:
            org = Organization(name=f"Outbox PG Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(id=f"outbox-pg-{suffix}", org_id=org.id, name="Outbox PG Test")
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id
            for index in range(2):
                event = OutboxEvent(
                    org_id=org_id, workspace_id=workspace_id,
                    event_type="test.postgres.claim", schema_version=1,
                    aggregate_type="test", aggregate_id=f"aggregate-{index}-{suffix}",
                    idempotency_key=f"outbox-pg-{suffix}-{index}", payload={"synthetic": True},
                )
                setup.add(event)
                setup.flush()
                event_ids.append(event.id)
            setup.commit()
        finally:
            setup.close()

        worker_a, worker_b = Session(), Session()
        try:
            worker_a.execute(text("SET LOCAL lock_timeout = '2s'"))
            worker_b.execute(text("SET LOCAL lock_timeout = '2s'"))
            claim_a = claim_outbox_batch(
                worker_a, worker_id=f"outbox-a-{suffix}",
                event_types={"test.postgres.claim"}, limit=1,
            )
            assert len(claim_a) == 1
            claim_b = claim_outbox_batch(
                worker_b, worker_id=f"outbox-b-{suffix}",
                event_types={"test.postgres.claim"}, limit=1,
            )
            assert len(claim_b) == 1
            assert claim_a[0].id != claim_b[0].id
            assert {claim_a[0].id, claim_b[0].id} == set(event_ids)
            worker_a.commit()
            worker_b.commit()
        finally:
            worker_a.rollback()
            worker_b.rollback()
            worker_a.close()
            worker_b.close()
    finally:
        if org_id:
            cleanup = Session()
            try:
                cleanup.query(OutboxEvent).filter(OutboxEvent.id.in_(event_ids)).delete(synchronize_session=False)
                cleanup.query(Workspace).filter(Workspace.id == workspace_id).delete(synchronize_session=False)
                cleanup.query(Organization).filter(Organization.id == org_id).delete(synchronize_session=False)
                cleanup.commit()
            finally:
                cleanup.close()
        engine.dispose()


def test_postgres_outbox_recovers_expired_lease_and_dead_letters_exhausted_event():
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL recovery test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    org_id = None
    workspace_id = None
    event_ids = []
    suffix = uuid.uuid4().hex[:12]
    event_type = f"test.postgres.recovery.{suffix}"

    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT current_database()")
            ).scalar_one() == "agency_os_worker_test"

            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()

        setup = Session()
        try:
            org = Organization(name=f"Outbox Recovery Test {suffix}")
            setup.add(org)
            setup.flush()

            workspace = Workspace(
                id=f"outbox-recovery-{suffix}",
                org_id=org.id,
                name="Outbox Recovery Test",
            )
            setup.add(workspace)
            setup.flush()

            org_id = org.id
            workspace_id = workspace.id
            expired_at = datetime.now(timezone.utc) - timedelta(minutes=5)

            expired_event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"expired-{suffix}",
                idempotency_key=f"recovery-expired-{suffix}",
                payload={"synthetic": True},
                status="processing",
                attempts=2,
                max_attempts=8,
                claimed_by=f"crashed-worker-{suffix}",
                lease_expires_at=expired_at,
            )

            exhausted_event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"exhausted-{suffix}",
                idempotency_key=f"recovery-exhausted-{suffix}",
                payload={"synthetic": True},
                status="pending",
                attempts=8,
                max_attempts=8,
            )

            setup.add_all([expired_event, exhausted_event])
            setup.flush()

            event_ids.extend([expired_event.id, exhausted_event.id])
            setup.commit()
        finally:
            setup.close()

        recovery = Session()
        try:
            requeued, dead_lettered = reconcile_outbox_events(
                recovery,
                limit=10,
            )
            recovery.commit()

            assert requeued == 1
            assert dead_lettered == 1
        finally:
            recovery.close()

        verification = Session()
        try:
            recovered = verification.query(OutboxEvent).filter(
                OutboxEvent.id == event_ids[0]
            ).one()

            dead = verification.query(OutboxEvent).filter(
                OutboxEvent.id == event_ids[1]
            ).one()

            assert recovered.status == "pending"
            assert recovered.attempts == 2
            assert recovered.claimed_by is None
            assert recovered.lease_expires_at is None

            assert dead.status == "dead_letter"
            assert dead.attempts == dead.max_attempts
            assert dead.claimed_by is None
            assert dead.lease_expires_at is None
        finally:
            verification.close()

        # Confirm that a recovered event can be claimed by a new worker.
        claimant = Session()
        try:
            claimed = claim_outbox_batch(
                claimant,
                worker_id=f"recovery-worker-{suffix}",
                event_types={event_type},
                limit=10,
            )

            assert len(claimed) == 1
            assert claimed[0].id == event_ids[0]
            assert claimed[0].attempts == 3
            assert claimed[0].idempotency_key == f"recovery-expired-{suffix}"

            claimant.commit()
        finally:
            claimant.rollback()
            claimant.close()

    finally:
        if org_id:
            cleanup = Session()
            try:
                cleanup.query(OutboxEvent).filter(
                    OutboxEvent.id.in_(event_ids)
                ).delete(synchronize_session=False)

                cleanup.query(Workspace).filter(
                    Workspace.id == workspace_id
                ).delete(synchronize_session=False)

                cleanup.query(Organization).filter(
                    Organization.id == org_id
                ).delete(synchronize_session=False)

                cleanup.commit()
            finally:
                cleanup.close()

        engine.dispose()



def test_postgres_worker_process_killed_during_runtime_recovers_execution(monkeypatch):
    """A real worker process killed mid-runtime leaves a recoverable persisted lease."""
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL process recovery test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    org_id = workspace_id = task_id = agent_id = user_id = execution_id = None
    process = None
    suffix = uuid.uuid4().hex[:12]
    # Keep the worker identifier alphabetic: the CI log redactor otherwise
    # mistakes a UUID hex suffix containing digits for a government ID.
    worker_id_suffix = suffix.translate(str.maketrans("0123456789", "abcdefghij"))
    worker_id = f"crash-test-worker-{worker_id_suffix}"

    try:
        setup = Session()
        try:
            user = User(
                email=f"pg-crash-{suffix}@test.local",
                display_name="PostgreSQL Worker Crash Test",
            )
            org = Organization(name=f"PostgreSQL Worker Crash Test {suffix}")
            setup.add_all([user, org])
            setup.flush()

            workspace = Workspace(
                id=f"pg-crash-{suffix}",
                org_id=org.id,
                name="PostgreSQL Worker Crash Test Workspace",
            )
            setup.add(workspace)
            setup.flush()

            agent = Agent(
                org_id=org.id,
                workspace_id=workspace.id,
                name=f"PostgreSQL Crash Agent {suffix}",
                runtime="mock",
                data_class=DataClass.synthetic,
                enabled=True,
            )
            task = Task(
                org_id=org.id,
                workspace_id=workspace.id,
                title="Crash worker during provider execution",
                description="Synthetic process-crash recovery test",
                created_by=user.id,
            )
            setup.add_all([agent, task])
            setup.flush()

            org_id, workspace_id = org.id, workspace.id
            task_id, agent_id, user_id = task.id, agent.id, user.id
            execution = create_execution(
                setup,
                org_id=org_id,
                workspace_id=workspace_id,
                task_id=task_id,
                agent_id=agent_id,
                requested_by=user_id,
                idempotency_key=f"pg-worker-crash-{suffix}",
            )
            # The worker claims globally. Make this synthetic fixture the
            # oldest queued row so the child process cannot consume another
            # test's pending execution and leave this fixture untouched.
            execution.queued_at = datetime(1800, 1, 1, tzinfo=timezone.utc)
            execution_id = execution.id
            setup.commit()
        finally:
            setup.close()

        # Exercise the actual process_one_execution lifecycle. The test runtime
        # blocks after the execution has been claimed, started and its heartbeat
        # thread has begun. The parent then terminates the entire child process.
        child_code = r"""
import json
import os
import time
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.worker import processor

class BlockingRuntime:
    def start(self, request):
        print(json.dumps({"stage": "runtime_started"}), flush=True)
        time.sleep(300)

processor.get_runtime = lambda runtime_name: BlockingRuntime()
engine = create_engine(os.environ["AGENCY_OS_TEST_DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
try:
    processor.process_one_execution(
        worker_id=os.environ["AGENCY_OS_TEST_WORKER_ID"],
        lease_seconds=15,
        heartbeat_interval_seconds=2,
        session_factory=Session,
    )
finally:
    engine.dispose()
"""
        worker_database_url = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
        if not worker_database_url:
            pytest.fail(
                "AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL must point to the "
                "agency_os_worker role for the real worker-process test"
            )
        worker_parsed_url = make_url(worker_database_url)
        assert worker_parsed_url.get_backend_name() == "postgresql"
        assert worker_parsed_url.database == "agency_os_worker_test"

        child_env = os.environ.copy()
        # The SECURITY DEFINER claim RPC intentionally checks session_user.
        # Run the child as the actual least-privilege worker role, not the
        # admin role used by the parent to seed and inspect test data.
        child_env["AGENCY_OS_TEST_DATABASE_URL"] = worker_database_url
        child_env["AGENCY_OS_TEST_WORKER_ID"] = worker_id
        child_env["APP_ENV"] = "test"
        child_env["MOCK_RUNTIME_ENABLED"] = "true"
        process = subprocess.Popen(
            [sys.executable, "-c", child_code],
            cwd=os.getcwd(),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        ready, _, _ = select.select([process.stdout], [], [], 20)
        if not ready:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Worker child did not reach the runtime before timeout. "
                f"stdout={stdout!r}; stderr={stderr!r}"
            )

        marker = process.stdout.readline()
        if not marker:
            stdout_tail, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Worker child exited before confirming runtime start. "
                f"stdout_tail={stdout_tail!r}; stderr={stderr!r}; "
                f"returncode={process.returncode}"
            )
        if json.loads(marker) != {"stage": "runtime_started"}:
            stdout_tail, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Worker child emitted an unexpected startup marker. "
                f"marker={marker!r}; stdout_tail={stdout_tail!r}; stderr={stderr!r}"
            )

        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        assert process.returncode is not None and process.returncode != 0

        # The execution and attempt were committed before the provider runtime
        # began. Verify that killing the process did not erase that state.
        with Session() as verification:
            crashed_execution = verification.query(Execution).filter_by(
                id=execution_id
            ).one()
            crashed_attempt = verification.query(ExecutionAttempt).filter_by(
                execution_id=execution_id
            ).one()
            assert crashed_execution.status.value == "running"
            assert crashed_attempt.status.value == "running"
            assert crashed_attempt.worker_id == worker_id
            attempt_id = crashed_attempt.id

            # Fast-forward only this test-owned lease; process termination above
            # is real, while waiting a full 15-second lease adds no test value.
            crashed_attempt.lease_expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=5)
            )
            verification.commit()

            recovered_count = recover_expired_execution_leases(
                verification,
                base_delay_seconds=5,
                max_delay_seconds=30,
            )
            assert recovered_count >= 1
            verification.commit()

            recovered_execution = verification.query(Execution).filter_by(
                id=execution_id
            ).one()
            recovered_attempt = verification.query(ExecutionAttempt).filter_by(
                id=attempt_id
            ).one()
            assert recovered_execution.status.value == "retry_wait"
            assert recovered_execution.next_retry_at is not None
            assert recovered_attempt.status.value == "abandoned"
            assert recovered_attempt.lease_expires_at is None
            assert recovered_attempt.error_code == "WORKER_LEASE_EXPIRED"

            recovery_event = verification.query(AuditEvent).filter_by(
                event_type="execution.attempt_abandoned",
                resource_id=attempt_id,
            ).one()
            assert recovery_event.payload["error_code"] == "WORKER_LEASE_EXPIRED"
            assert recovery_event.payload["worker_id"] == worker_id

    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process is not None:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()

        if org_id is not None:
            cleanup = Session()
            try:
                if execution_id:
                    cleanup.query(AuditEvent).filter(
                        AuditEvent.org_id == org_id
                    ).delete(synchronize_session=False)
                    cleanup.query(ExecutionAttempt).filter(
                        ExecutionAttempt.execution_id == execution_id
                    ).delete(synchronize_session=False)
                    cleanup.query(Execution).filter(
                        Execution.id == execution_id
                    ).delete(synchronize_session=False)
                if task_id:
                    cleanup.query(Task).filter(Task.id == task_id).delete(
                        synchronize_session=False
                    )
                # Keep the immutable Agent/version fixture and its parent scope.
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        engine.dispose()

def test_postgres_outbox_claim_generation_fences_reused_worker_id():
    """A previous delivery cannot mutate a reclaimed row even with the same worker ID."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox fencing test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    org_id = workspace_id = event_id = None
    event_type = f"test.postgres.outbox.fencing.{suffix}"
    worker_id = f"same-worker-{suffix}"

    try:
        setup = Session()
        try:
            org = Organization(name=f"Outbox Fencing Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-fencing-{suffix}",
                org_id=org.id,
                name="Outbox Fencing Test Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id

            event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=f"outbox-fencing-{suffix}",
                payload={"synthetic": True},
                status="pending",
                attempts=0,
                max_attempts=5,
            )
            setup.add(event)
            setup.flush()
            event_id = event.id
            setup.commit()
        finally:
            setup.close()

        first_claim = Session()
        try:
            old_messages = claim_outbox_batch(
                first_claim,
                worker_id=worker_id,
                event_types={event_type},
                limit=1,
                lease_seconds=60,
            )
            assert len(old_messages) == 1
            old_message = old_messages[0]
            first_claim.commit()
        finally:
            first_claim.close()

        expire = Session()
        try:
            row = expire.query(OutboxEvent).filter_by(id=event_id).one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            expire.commit()
        finally:
            expire.close()

        second_claim = Session()
        try:
            new_messages = claim_outbox_batch(
                second_claim,
                worker_id=worker_id,
                event_types={event_type},
                limit=1,
                lease_seconds=60,
            )
            assert len(new_messages) == 1
            new_message = new_messages[0]
            assert new_message.id == old_message.id
            assert new_message.attempts == old_message.attempts + 1
            second_claim.commit()
        finally:
            second_claim.close()

        renewed = _renew_lease(
            Session,
            message=old_message,
            worker_id=worker_id,
            lease_seconds=60,
        )
        assert renewed is False

        with pytest.raises(OutboxOwnershipError):
            _acknowledge(Session, message=old_message, worker_id=worker_id)

        recorded = _record_failure(
            Session,
            message=old_message,
            worker_id=worker_id,
            error=RuntimeError("stale synthetic failure"),
            base_retry_seconds=1,
            max_retry_seconds=2,
        )
        assert recorded is False

        with Session() as verification:
            current = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert current.status == "processing"
            assert current.claimed_by == worker_id
            assert current.attempts == new_message.attempts
            assert current.lease_expires_at > datetime.now(timezone.utc)
            assert current.last_error is None
    finally:
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        engine.dispose()


def test_postgres_outbox_claim_survives_worker_process_crash_and_reclaims():
    """Kill a process after claim commit, then recover and reclaim its event."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox process recovery test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    org_id = workspace_id = event_id = None
    event_type = f"test.postgres.outbox.process-crash.{suffix}"
    idempotency_key = f"outbox-process-crash-{suffix}"
    worker_id = f"crashed-outbox-worker-{suffix}"
    process = None
    effect_table = f"agency_os_test_outbox_effect_{suffix}"

    try:
        with engine.begin() as connection:
            connection.execute(text(
                f'CREATE TABLE "{effect_table}" (idempotency_key TEXT PRIMARY KEY)'
            ))

        setup = Session()
        try:
            org = Organization(name=f"Outbox Process Crash Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-process-crash-{suffix}",
                org_id=org.id,
                name="Outbox Process Crash Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id

            event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=idempotency_key,
                payload={"synthetic": True},
                status="pending",
                attempts=0,
                max_attempts=5,
            )
            setup.add(event)
            setup.flush()
            event_id = event.id
            setup.commit()
        finally:
            setup.close()

        child_code = r"""
import json
import os
import time
import app.models  # register Organization and Workspace metadata
import app.security_models  # register security FK metadata
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from app.outbox_service import claim_outbox_batch

engine = create_engine(os.environ["AGENCY_OS_TEST_DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
try:
    with Session() as db:
        messages = claim_outbox_batch(
            db,
            worker_id=os.environ["AGENCY_OS_TEST_WORKER_ID"],
            event_types={os.environ["AGENCY_OS_TEST_EVENT_TYPE"]},
            limit=1,
            lease_seconds=15,
        )
        db.commit()
    if len(messages) != 1:
        raise RuntimeError("Expected exactly one synthetic outbox event")
    with engine.begin() as connection:
        connection.execute(
            text('INSERT INTO "' + os.environ["AGENCY_OS_TEST_EFFECT_TABLE"] +
                 '" (idempotency_key) VALUES (:key) ON CONFLICT DO NOTHING'),
            {"key": messages[0].idempotency_key},
        )
    print(json.dumps({
        "stage": "consumer_effect_committed_before_ack",
        "id": messages[0].id,
        "idempotency_key": messages[0].idempotency_key,
        "attempts": messages[0].attempts,
    }), flush=True)
    time.sleep(300)
finally:
    engine.dispose()
"""
        child_env = os.environ.copy()
        child_env["AGENCY_OS_TEST_WORKER_ID"] = worker_id
        child_env["AGENCY_OS_TEST_EVENT_TYPE"] = event_type
        child_env["AGENCY_OS_TEST_EFFECT_TABLE"] = effect_table
        process = subprocess.Popen(
            [sys.executable, "-c", child_code],
            cwd=os.getcwd(),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        ready, _, _ = select.select([process.stdout], [], [], 20)
        if not ready:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child did not commit its claim before timeout. "
                f"stdout={stdout!r}; stderr={stderr!r}"
            )
        marker = process.stdout.readline()
        if not marker:
            stdout_tail, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child exited before confirming claim commit. "
                f"stdout_tail={stdout_tail!r}; stderr={stderr!r}"
            )
        claimed = json.loads(marker)
        assert claimed == {
            "stage": "consumer_effect_committed_before_ack",
            "id": event_id,
            "idempotency_key": idempotency_key,
            "attempts": 1,
        }

        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        assert process.returncode is not None and process.returncode != 0

        recovery = Session()
        try:
            row = recovery.query(OutboxEvent).filter_by(id=event_id).one()
            assert row.status == "processing"
            assert row.claimed_by == worker_id
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            recovery.commit()

            recovery_worker_id = f"recovery-worker-{suffix}"
            reclaimed = claim_outbox_batch(
                recovery,
                worker_id=recovery_worker_id,
                event_types={event_type},
                limit=1,
                lease_seconds=60,
            )
            assert len(reclaimed) == 1
            assert reclaimed[0].id == event_id
            assert reclaimed[0].idempotency_key == idempotency_key
            assert reclaimed[0].attempts == 2
            recovery.commit()

            # Replay the consumer's idempotent side effect after redelivery.
            # The unique idempotency key makes the second insert a no-op.
            recovery.execute(
                text(f'INSERT INTO "{effect_table}" (idempotency_key) '
                     'VALUES (:key) ON CONFLICT DO NOTHING'),
                {"key": idempotency_key},
            )
            recovery.commit()
            _acknowledge(
                Session,
                message=reclaimed[0],
                worker_id=recovery_worker_id,
            )
        finally:
            recovery.close()

        with engine.connect() as connection:
            effect_count = connection.execute(
                text(f'SELECT count(*) FROM "{effect_table}" WHERE idempotency_key = :key'),
                {"key": idempotency_key},
            ).scalar_one()
            assert effect_count == 1

        with Session() as verification:
            published = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert published.status == "published"
            assert published.claimed_by is None
            assert published.lease_expires_at is None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process is not None:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        with engine.begin() as connection:
            connection.execute(text(f'DROP TABLE IF EXISTS "{effect_table}"'))
        engine.dispose()


def test_postgres_outbox_heartbeat_renews_lease_during_long_handler():
    """A live handler retains its lease through conditional PostgreSQL heartbeats."""
    import time
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox heartbeat test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    org_id = workspace_id = event_id = None
    event_type = f"test.postgres.outbox.heartbeat.{suffix}"

    try:
        setup = Session()
        try:
            org = Organization(name=f"Outbox Heartbeat Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-heartbeat-{suffix}",
                org_id=org.id,
                name="Outbox Heartbeat Test Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id
            event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=f"outbox-heartbeat-{suffix}",
                payload={"synthetic": True},
                status="pending",
                attempts=0,
                max_attempts=5,
                # Make readiness explicit: this test exercises lease renewal,
                # not the model's client-side available_at default.
                available_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            )
            setup.add(event)
            setup.flush()
            event_id = event.id
            setup.commit()
        finally:
            setup.close()

        def long_handler(_message):
            # Force a short but still-live lease, then keep the handler active
            # long enough that the heartbeat must extend it several times.
            with Session() as db:
                row = db.query(OutboxEvent).filter_by(id=event_id).one()
                row.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=0.2)
                db.commit()
            time.sleep(0.6)
            with Session() as db:
                row = db.query(OutboxEvent).filter_by(id=event_id).one()
                assert row.lease_expires_at > datetime.now(timezone.utc) + timedelta(seconds=5)

        result = dispatch_outbox_batch(
            Session,
            worker_id=f"heartbeat-worker-{suffix}",
            handlers={event_type: long_handler},
            limit=1,
            lease_seconds=15,
            heartbeat_interval_seconds=0.05,
        )
        assert result == (1, 0, 0)

        with Session() as verification:
            row = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert row.status == "published"
            assert row.claimed_by is None
            assert row.lease_expires_at is None
    finally:
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        engine.dispose()


def test_postgres_concurrent_consumer_redelivery_applies_one_side_effect():
    """Two concurrent deliveries of one event key must persist one consumer effect."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL consumer idempotency test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    effect_table = f"agency_os_test_outbox_concurrent_effect_{suffix}"
    org_id = workspace_id = event_id = None
    idempotency_key = f"outbox-concurrent-consumer-{suffix}"

    try:
        with engine.begin() as connection:
            connection.execute(text(
                f'CREATE TABLE "{effect_table}" ('
                "idempotency_key TEXT PRIMARY KEY, effect TEXT NOT NULL)"
            ))

        setup = Session()
        try:
            org = Organization(name=f"Outbox Concurrent Consumer {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-concurrent-{suffix}",
                org_id=org.id,
                name="Outbox Concurrent Consumer Workspace",
            )
            setup.add(workspace)
            setup.flush()
            event = OutboxEvent(
                org_id=org.id,
                workspace_id=workspace.id,
                event_type=f"test.postgres.outbox.concurrent-consumer.{suffix}",
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=idempotency_key,
                payload={"synthetic": True},
            )
            setup.add(event)
            setup.flush()
            org_id, workspace_id, event_id = org.id, workspace.id, event.id
            setup.commit()
        finally:
            setup.close()

        barrier = Barrier(2)

        def apply_consumer_effect(effect: str) -> int:
            with engine.begin() as connection:
                barrier.wait(timeout=10)
                result = connection.execute(
                    text(
                        f'INSERT INTO "{effect_table}" '
                        "(idempotency_key, effect) VALUES (:key, :effect) "
                        "ON CONFLICT (idempotency_key) DO NOTHING"
                    ),
                    {"key": idempotency_key, "effect": effect},
                )
                return result.rowcount

        with ThreadPoolExecutor(max_workers=2) as pool:
            inserted = list(pool.map(apply_consumer_effect, ("consumer-a", "consumer-b")))

        assert sorted(inserted) == [0, 1]
        with engine.connect() as connection:
            receipt = connection.execute(
                text(
                    f'SELECT idempotency_key, effect FROM "{effect_table}" '
                    "WHERE idempotency_key = :key"
                ),
                {"key": idempotency_key},
            ).one()
            receipt_count = connection.execute(
                text(f'SELECT count(*) FROM "{effect_table}"')
            ).scalar_one()

        assert receipt_count == 1
        assert receipt.idempotency_key == idempotency_key
        assert receipt.effect in {"consumer-a", "consumer-b"}
    finally:
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        with engine.begin() as connection:
            connection.execute(text(f'DROP TABLE IF EXISTS "{effect_table}"'))
        engine.dispose()


def test_postgres_outbox_process_crash_after_claim_before_handler():
    """A committed claim with no handler start is recoverable after process death."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox process recovery test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    org_id = workspace_id = event_id = None
    event_type = f"test.postgres.outbox.claim-crash.{suffix}"
    worker_id = f"pre-handler-worker-{suffix}"
    process = None

    try:
        setup = Session()
        try:
            org = Organization(name=f"Outbox Pre-handler Crash Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"precrash-{suffix}",
                org_id=org.id,
                name="Outbox Pre-handler Crash Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id
            event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=f"outbox-pre-handler-{suffix}",
                payload={"synthetic": True},
                status="pending",
                attempts=0,
                max_attempts=3,
            )
            setup.add(event)
            setup.flush()
            event_id = event.id
            setup.commit()
        finally:
            setup.close()

        child_code = r"""
import os
import time
import app.models
import app.security_models
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.telephony.models import OutboxEvent
from app.outbox_service import claim_outbox_batch

engine = create_engine(os.environ["AGENCY_OS_TEST_DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
try:
    with Session() as db:
        messages = claim_outbox_batch(
            db,
            worker_id=os.environ["AGENCY_OS_TEST_WORKER_ID"],
            event_types={os.environ["AGENCY_OS_TEST_EVENT_TYPE"]},
            limit=1,
            lease_seconds=15,
        )
        db.commit()
    if len(messages) != 1:
        raise RuntimeError("Expected exactly one synthetic outbox event")
    print("claim_committed_before_handler", flush=True)
    # Simulate a process that dies after the claim transaction commits but
    # before the dispatcher invokes any handler.
    time.sleep(300)
finally:
    engine.dispose()
"""
        child_env = os.environ.copy()
        child_env["AGENCY_OS_TEST_WORKER_ID"] = worker_id
        child_env["AGENCY_OS_TEST_EVENT_TYPE"] = event_type
        process = subprocess.Popen(
            [sys.executable, "-c", child_code],
            cwd=os.getcwd(),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        ready, _, _ = select.select([process.stdout], [], [], 20)
        if not ready:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child did not commit its claim before timeout. "
                f"stdout={stdout!r}; stderr={stderr!r}"
            )
        marker = process.stdout.readline().strip()
        assert marker == "claim_committed_before_handler", marker

        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        assert process.returncode is not None and process.returncode != 0

        recovery = Session()
        try:
            row = recovery.query(OutboxEvent).filter_by(id=event_id).one()
            assert row.status == "processing"
            assert row.claimed_by == worker_id
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            recovery.commit()

            recovery_worker_id = f"pre-handler-recovery-{suffix}"
            reclaimed = claim_outbox_batch(
                recovery,
                worker_id=recovery_worker_id,
                event_types={event_type},
                limit=1,
                lease_seconds=60,
            )
            assert len(reclaimed) == 1
            assert reclaimed[0].id == event_id
            assert reclaimed[0].attempts == 2
            recovery.commit()
            _acknowledge(
                Session,
                message=reclaimed[0],
                worker_id=recovery_worker_id,
            )
        finally:
            recovery.close()

        with Session() as verification:
            recovered = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert recovered.status == "published"
            assert recovered.attempts == 2
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process is not None:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        engine.dispose()


def test_postgres_outbox_crash_after_handler_error_before_failure_commit():
    """A process death before retry persistence leaves a recoverable leased event."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL to run PostgreSQL outbox process recovery test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    org_id = workspace_id = event_id = None
    event_type = f"test.postgres.outbox.error-crash.{suffix}"
    worker_id = f"error-crash-worker-{suffix}"
    process = None

    try:
        setup = Session()
        try:
            org = Organization(name=f"Outbox Error Crash Test {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-error-crash-{suffix}",
                org_id=org.id,
                name="Outbox Error Crash Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id
            event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type=event_type,
                schema_version=1,
                aggregate_type="test",
                aggregate_id=f"aggregate-{suffix}",
                idempotency_key=f"outbox-error-crash-{suffix}",
                payload={"synthetic": True},
                status="pending",
                attempts=0,
                max_attempts=3,
            )
            setup.add(event)
            setup.flush()
            event_id = event.id
            setup.commit()
        finally:
            setup.close()

        child_code = r"""
import os
import app.models
import app.security_models
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import app.outbox_service as outbox
from app.telephony.models import OutboxEvent

engine = create_engine(os.environ["AGENCY_OS_TEST_DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

def crash_before_failure_commit(*args, **kwargs):
    os._exit(73)

def failing_handler(_message):
    raise RuntimeError("synthetic handler failure before retry persistence")

outbox._record_failure = crash_before_failure_commit
outbox.dispatch_outbox_batch(
    Session,
    worker_id=os.environ["AGENCY_OS_TEST_WORKER_ID"],
    handlers={os.environ["AGENCY_OS_TEST_EVENT_TYPE"]: failing_handler},
    lease_seconds=15,
    heartbeat_interval_seconds=0.05,
)
os._exit(74)
"""
        child_env = os.environ.copy()
        child_env["AGENCY_OS_TEST_WORKER_ID"] = worker_id
        child_env["AGENCY_OS_TEST_EVENT_TYPE"] = event_type
        process = subprocess.Popen(
            [sys.executable, "-c", child_code],
            cwd=os.getcwd(),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            return_code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child did not reach injected crash. "
                f"stdout={stdout!r}; stderr={stderr!r}"
            )
        assert return_code == 73

        recovery = Session()
        try:
            row = recovery.query(OutboxEvent).filter_by(id=event_id).one()
            assert row.status == "processing"
            assert row.claimed_by == worker_id
            assert row.attempts == 1
            assert row.last_error is None
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            recovery.commit()

            recovery_worker_id = f"error-crash-recovery-{suffix}"
            recovered = dispatch_outbox_batch(
                Session,
                worker_id=recovery_worker_id,
                handlers={event_type: lambda _message: None},
                lease_seconds=15,
                heartbeat_interval_seconds=0.05,
            )
            assert recovered == (1, 0, 0)
        finally:
            recovery.close()

        with Session() as verification:
            final = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert final.status == "published"
            assert final.attempts == 2
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process is not None:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        if org_id is not None:
            cleanup = Session()
            try:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(
                        synchronize_session=False
                    )
                if workspace_id:
                    cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                        synchronize_session=False
                    )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
            except Exception:
                cleanup.rollback()
                raise
            finally:
                cleanup.close()
        engine.dispose()


def test_postgres_outbox_batch_heartbeat_renews_events_waiting_in_queue():
    """Renew every claimed event while an earlier batch handler is still running."""
    import threading
    import time

    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL for PostgreSQL outbox batch-heartbeat test")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test"

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    event_type = f"test.postgres.outbox.batch-heartbeat.{suffix}"
    org_id = workspace_id = None
    event_ids = []
    first_started = threading.Event()
    release_first = threading.Event()
    result = []
    errors = []
    dispatch_thread = None

    try:
        with Session() as setup:
            org = Organization(name=f"Outbox Batch Heartbeat {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-batch-{suffix}",
                org_id=org.id,
                name="Outbox Batch Heartbeat Workspace",
            )
            setup.add(workspace)
            setup.flush()
            org_id, workspace_id = org.id, workspace.id
            for index in range(2):
                event = OutboxEvent(
                    org_id=org_id,
                    workspace_id=workspace_id,
                    event_type=event_type,
                    schema_version=1,
                    aggregate_type="test",
                    aggregate_id=f"batch-{suffix}-{index}",
                    idempotency_key=f"outbox-batch-heartbeat-{suffix}-{index}",
                    payload={"synthetic": True},
                )
                setup.add(event)
                setup.flush()
                event_ids.append(event.id)
            setup.commit()

        def handler(message):
            if message.id == event_ids[0]:
                first_started.set()
                assert release_first.wait(timeout=10)

        def dispatch():
            try:
                result.append(dispatch_outbox_batch(
                    Session,
                    worker_id=f"batch-heartbeat-{suffix}",
                    handlers={event_type: handler},
                    limit=2,
                    lease_seconds=15,
                    heartbeat_interval_seconds=1,
                ))
            except BaseException as exc:
                errors.append(exc)

        dispatch_thread = threading.Thread(target=dispatch, daemon=True)
        dispatch_thread.start()
        assert first_started.wait(timeout=10), "First event handler did not start"

        with Session() as observe:
            waiting_event = observe.query(OutboxEvent).filter_by(id=event_ids[1]).one()
            initial_expiry = waiting_event.lease_expires_at
        assert initial_expiry is not None

        time.sleep(2.2)
        with Session() as observe:
            waiting_event = observe.query(OutboxEvent).filter_by(id=event_ids[1]).one()
            renewed_expiry = waiting_event.lease_expires_at
        assert renewed_expiry > initial_expiry

    finally:
        release_first.set()
        if dispatch_thread is not None:
            dispatch_thread.join(timeout=12)
        if org_id:
            with Session() as cleanup:
                cleanup.query(OutboxEvent).filter(
                    OutboxEvent.id.in_(event_ids)
                ).delete(synchronize_session=False)
                cleanup.query(Workspace).filter_by(id=workspace_id).delete(
                    synchronize_session=False
                )
                cleanup.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
        engine.dispose()

    assert dispatch_thread is None or not dispatch_thread.is_alive(), (
        "Outbox dispatch thread did not stop"
    )
    assert not errors, f"Outbox dispatch raised: {errors!r}"
    assert result == [(2, 0, 0)]


def test_postgres_outbox_process_killed_after_side_effect_retries_idempotently():
    """A killed dispatcher redelivers after recovery; consumer idempotency prevents duplicate effects."""
    database_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set AGENCY_OS_TEST_DATABASE_URL for PostgreSQL outbox process-crash recovery")

    parsed_url = make_url(database_url)
    assert parsed_url.get_backend_name() == "postgresql"
    assert parsed_url.database == "agency_os_worker_test", (
        "Safety check: this test may only use agency_os_worker_test"
    )

    from app.outbox_service import dispatch_outbox_batch

    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid.uuid4().hex[:12]
    event_type = f"test.postgres.process_crash.{suffix}"
    effect_table = f"outbox_effects_{suffix}"
    first_worker_id = f"outbox-crash-worker-{suffix}"
    org_id = workspace_id = event_id = None
    process = None

    try:
        with engine.begin() as connection:
            assert connection.execute(text("SELECT current_database()")).scalar_one() == "agency_os_worker_test"
            connection.execute(text(
                f'CREATE TABLE "{effect_table}" (idempotency_key text PRIMARY KEY)'
            ))

        with Session() as setup:
            org = Organization(name=f"Outbox Process Crash {suffix}")
            setup.add(org)
            setup.flush()
            workspace = Workspace(
                id=f"outbox-crash-{suffix}", org_id=org.id,
                name="Outbox Process Crash Workspace",
            )
            setup.add(workspace)
            setup.flush()
            event = OutboxEvent(
                org_id=org.id, workspace_id=workspace.id,
                event_type=event_type, schema_version=1,
                aggregate_type="test", aggregate_id=f"aggregate-{suffix}",
                idempotency_key=f"outbox-process-crash-{suffix}",
                payload={"synthetic": True},
            )
            setup.add(event)
            setup.commit()
            org_id, workspace_id, event_id = org.id, workspace.id, event.id

        child_code = r"""
import json
import os
import time
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
import app.models  # noqa: F401 — register workspace FK metadata in this child process
from app.outbox_service import dispatch_outbox_batch

engine = create_engine(os.environ["AGENCY_OS_TEST_DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
event_type = os.environ["OUTBOX_TEST_EVENT_TYPE"]
effect_table = os.environ["OUTBOX_TEST_EFFECT_TABLE"]

def handler(message):
    with engine.begin() as connection:
        connection.execute(
            text(f'INSERT INTO "{effect_table}" (idempotency_key) VALUES (:key) ON CONFLICT DO NOTHING'),
            {"key": message.idempotency_key},
        )
    print(json.dumps({"stage": "side_effect_committed"}), flush=True)
    time.sleep(300)

dispatch_outbox_batch(
    Session,
    worker_id=os.environ["OUTBOX_TEST_WORKER_ID"],
    handlers={event_type: handler},
    limit=1,
    lease_seconds=15,
    heartbeat_interval_seconds=2,
)
engine.dispose()
"""
        child_env = os.environ.copy()
        child_env["OUTBOX_TEST_EVENT_TYPE"] = event_type
        child_env["OUTBOX_TEST_EFFECT_TABLE"] = effect_table
        child_env["OUTBOX_TEST_WORKER_ID"] = first_worker_id
        process = subprocess.Popen(
            [sys.executable, "-c", child_code], cwd=os.getcwd(), env=child_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )

        ready, _, _ = select.select([process.stdout], [], [], 20)
        if not ready:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child did not commit its handler side effect before timeout. "
                f"stdout={stdout!r}; stderr={stderr!r}"
            )
        marker = process.stdout.readline()
        if not marker or json.loads(marker) != {"stage": "side_effect_committed"}:
            stdout, stderr = process.communicate(timeout=10)
            pytest.fail(
                "Outbox child did not confirm the committed side effect. "
                f"marker={marker!r}; stdout={stdout!r}; stderr={stderr!r}"
            )

        # Simulate a hard process loss after the side effect commits but before
        # the handler returns and the outbox acknowledgement can commit.
        process.kill()
        process.wait(timeout=10)
        assert process.returncode is not None and process.returncode != 0

        with Session() as recovery:
            crashed = recovery.query(OutboxEvent).filter_by(id=event_id).one()
            assert crashed.status == "processing"
            assert crashed.claimed_by == first_worker_id
            crashed.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            recovery.commit()

            requeued, dead_lettered = reconcile_outbox_events(recovery, limit=10)
            assert (requeued, dead_lettered) == (1, 0)
            recovery.commit()

        def idempotent_handler(message):
            with engine.begin() as connection:
                connection.execute(
                    text(f'INSERT INTO "{effect_table}" (idempotency_key) VALUES (:key) ON CONFLICT DO NOTHING'),
                    {"key": message.idempotency_key},
                )

        result = dispatch_outbox_batch(
            Session, worker_id=f"outbox-restart-worker-{suffix}",
            handlers={event_type: idempotent_handler}, limit=1,
            lease_seconds=15, heartbeat_interval_seconds=2,
        )
        assert result == (1, 0, 0)

        with Session() as verification:
            recovered = verification.query(OutboxEvent).filter_by(id=event_id).one()
            assert recovered.status == "published"
            assert recovered.attempts == 2
            assert recovered.claimed_by is None
            assert recovered.lease_expires_at is None
            effect_count = verification.execute(
                text(f'SELECT count(*) FROM "{effect_table}"')
            ).scalar_one()
            assert effect_count == 1
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process is not None:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        if org_id:
            with Session() as cleanup:
                if event_id:
                    cleanup.query(OutboxEvent).filter_by(id=event_id).delete(synchronize_session=False)
                cleanup.query(Workspace).filter_by(id=workspace_id).delete(synchronize_session=False)
                cleanup.query(Organization).filter_by(id=org_id).delete(synchronize_session=False)
                cleanup.commit()
        with engine.begin() as connection:
            connection.execute(text(f'DROP TABLE IF EXISTS "{effect_table}"'))
        engine.dispose()
