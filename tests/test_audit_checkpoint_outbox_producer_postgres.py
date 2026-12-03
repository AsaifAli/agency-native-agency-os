"""PostgreSQL proof for atomic, organization-scoped audit checkpoint requests."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


ADMIN_URL = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not ADMIN_URL,
    reason="Set AGENCY_OS_TEST_DATABASE_URL for PostgreSQL checkpoint producer tests",
)


def _engine(url):
    parsed = make_url(url)
    assert parsed.get_backend_name() == "postgresql"
    assert parsed.database == "agency_os_worker_test", (
        "Safety check: checkpoint producer tests may only use agency_os_worker_test"
    )
    return create_engine(url, pool_pre_ping=True)


def _insert_org(connection, org_id):
    connection.execute(
        text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
        {"id": org_id, "name": "Synthetic checkpoint producer test"},
    )


def _insert_audit_event(connection, org_id, event_number):
    event_id = str(uuid.uuid4())
    connection.execute(text("""
        INSERT INTO public.audit_events
            (id, org_id, workspace_id, actor_user_id, event_type,
             resource_type, resource_id, payload, created_at)
        VALUES
            (:id, :org_id, NULL, NULL, 'test.checkpoint_producer',
             'test', :resource_id, CAST(:payload AS json), now())
    """), {
        "id": event_id,
        "org_id": org_id,
        "resource_id": event_id,
        "payload": '{"synthetic": true, "event_number": %d}' % event_number,
    })


def test_checkpoint_request_is_created_at_configured_org_sequence_only():
    engine = _engine(ADMIN_URL)
    org_id = str(uuid.uuid4())
    try:
        with engine.begin() as connection:
            _insert_org(connection, org_id)
            for number in range(1, 100):
                _insert_audit_event(connection, org_id, number)

            assert connection.execute(text("""
                SELECT count(*) FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id}).scalar_one() == 0

            _insert_audit_event(connection, org_id, 100)
            row = connection.execute(text("""
                SELECT org_id, workspace_id, event_type, schema_version,
                       aggregate_type, aggregate_id, idempotency_key,
                       payload, status, attempts, max_attempts
                FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id}).mappings().one()

            assert row["org_id"] == org_id
            assert row["workspace_id"] is None
            assert row["event_type"] == "security.audit_checkpoint.requested"
            assert row["schema_version"] == 1
            assert row["aggregate_type"] == "audit_chain"
            assert row["aggregate_id"] == org_id
            assert row["idempotency_key"] == f"audit-checkpoint:v1:{org_id}:100:1"
            assert row["payload"] == {"organization_id": org_id, "chain_sequence": 100}
            assert row["status"] == "pending"
            assert row["attempts"] == 0
            assert row["max_attempts"] == 8
    finally:
        with engine.begin() as connection:
            connection.execute(text("""
                DELETE FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(
                text("DELETE FROM public.audit_events WHERE org_id = :org_id"),
                {"org_id": org_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        engine.dispose()


def test_checkpoint_request_rolls_back_with_the_audit_chain_append():
    engine = _engine(ADMIN_URL)
    org_id = str(uuid.uuid4())

    class RollbackCheckpointTransaction(Exception):
        pass

    try:
        with engine.begin() as connection:
            _insert_org(connection, org_id)
            for number in range(1, 100):
                _insert_audit_event(connection, org_id, number)

        with pytest.raises(RollbackCheckpointTransaction):
            with engine.begin() as connection:
                _insert_audit_event(connection, org_id, 100)
                pending = connection.execute(text("""
                    SELECT count(*) FROM public.outbox_events
                    WHERE org_id = :org_id
                      AND event_type = 'security.audit_checkpoint.requested'
                """), {"org_id": org_id}).scalar_one()
                assert pending == 1
                raise RollbackCheckpointTransaction()

        with engine.connect() as connection:
            assert connection.execute(text("""
                SELECT count(*) FROM public.audit_events WHERE org_id = :org_id
            """), {"org_id": org_id}).scalar_one() == 99
            head = connection.execute(text("""
                SELECT last_sequence FROM agency_os_private.audit_event_chain_heads
                WHERE org_id = :org_id
            """), {"org_id": org_id}).scalar_one()
            assert head == 99
            assert connection.execute(text("""
                SELECT count(*) FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id}).scalar_one() == 0
    finally:
        with engine.begin() as connection:
            connection.execute(text("""
                DELETE FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(
                text("DELETE FROM public.audit_events WHERE org_id = :org_id"),
                {"org_id": org_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        engine.dispose()


@pytest.mark.skipif(
    not WORKER_URL,
    reason="Set AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL for workspace-worker isolation proof",
)
def test_workspace_worker_cannot_read_org_level_checkpoint_requests():
    admin = _engine(ADMIN_URL)
    worker = _engine(WORKER_URL)
    org_id = str(uuid.uuid4())
    try:
        with admin.begin() as connection:
            _insert_org(connection, org_id)
            for number in range(1, 101):
                _insert_audit_event(connection, org_id, number)

        with worker.connect() as connection:
            visible = connection.execute(text("""
                SELECT count(*) FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id}).scalar_one()
            assert visible == 0
    finally:
        with admin.begin() as connection:
            connection.execute(text("""
                DELETE FROM public.outbox_events
                WHERE org_id = :org_id
                  AND event_type = 'security.audit_checkpoint.requested'
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(
                text("DELETE FROM public.audit_events WHERE org_id = :org_id"),
                {"org_id": org_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        admin.dispose()
        worker.dispose()
