"""PostgreSQL integration tests for the cryptographic audit event chain."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.audit_chain import verify_audit_chain
from app.models import AuditEvent, Organization


def _test_engines():
    urls = {
        "admin": os.getenv("AGENCY_OS_TEST_DATABASE_URL"),
        "migrator": os.getenv("AGENCY_OS_TEST_MIGRATOR_DATABASE_URL"),
        "app": os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL"),
        "worker": os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL"),
    }
    if not all(urls.values()):
        pytest.skip("Set isolated admin, migrator, app and worker PostgreSQL URLs")
    for url in urls.values():
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: audit-chain tests may only use agency_os_worker_test"
        )
    return {name: create_engine(url, pool_pre_ping=True) for name, url in urls.items()}


def _new_event(org_id: str, event_id: str | None = None):
    return AuditEvent(
        id=event_id or str(uuid.uuid4()),
        org_id=org_id,
        workspace_id=None,
        actor_user_id=None,
        event_type="test.audit_chain",
        resource_type="test",
        resource_id=str(uuid.uuid4()),
        payload={"synthetic": True, "ordinal": 1},
    )


def test_audit_chain_assigns_contiguous_per_org_sequence_and_hash_links():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain synthetic test"},
            )
            for event_id in event_ids:
                event = _new_event(org_id, event_id)
                connection.execute(
                    text("""
                        INSERT INTO public.audit_events
                            (id, org_id, workspace_id, actor_user_id, event_type,
                             resource_type, resource_id, payload, created_at)
                        VALUES
                            (:id, :org_id, NULL, NULL, :event_type, :resource_type,
                             :resource_id, CAST(:payload AS json), now())
                    """),
                    {
                        "id": event.id,
                        "org_id": org_id,
                        "event_type": event.event_type,
                        "resource_type": event.resource_type,
                        "resource_id": event.resource_id,
                        "payload": '{"synthetic": true, "ordinal": 1}',
                    },
                )

        with engines["migrator"].connect() as connection:
            rows = connection.execute(text("""
                SELECT event_id, chain_sequence, previous_hash, event_hash,
                       serialization_version
                  FROM agency_os_private.audit_event_chain
                 WHERE org_id = :org_id
                 ORDER BY chain_sequence
            """), {"org_id": org_id}).mappings().all()

        assert [row["event_id"] for row in rows] == event_ids
        assert [row["chain_sequence"] for row in rows] == [1, 2]
        assert bytes(rows[0]["previous_hash"]) == bytes(32)
        assert bytes(rows[1]["previous_hash"]) == bytes(rows[0]["event_hash"])
        assert all(len(bytes(row["event_hash"])) == 32 for row in rows)
        assert {row["serialization_version"] for row in rows} == {1}
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("DELETE FROM public.audit_events WHERE org_id = :org_id"), {"org_id": org_id})
            connection.execute(text("DELETE FROM public.organizations WHERE id = :org_id"), {"org_id": org_id})
        for engine in engines.values():
            engine.dispose()


def test_application_and_worker_cannot_read_or_mutate_private_audit_chain():
    engines = _test_engines()
    try:
        for role in ("app", "worker"):
            with engines[role].connect() as connection:
                assert not connection.execute(text("""
                    SELECT has_table_privilege(
                        current_user,
                        'agency_os_private.audit_event_chain',
                        'SELECT'
                    )
                """)).scalar_one()
                assert not connection.execute(text("""
                    SELECT has_table_privilege(
                        current_user,
                        'agency_os_private.audit_event_chain',
                        'UPDATE'
                    )
                """)).scalar_one()
                assert not connection.execute(text("""
                    SELECT has_table_privilege(
                        current_user,
                        'agency_os_private.audit_event_chain',
                        'INSERT'
                    )
                """)).scalar_one()
            with pytest.raises(DBAPIError):
                with engines[role].begin() as connection:
                    connection.execute(text("""
                        INSERT INTO agency_os_private.audit_event_chain
                            (event_id, org_id, chain_sequence, previous_hash,
                             event_hash, serialization_version)
                        VALUES
                            (:event_id, :org_id, 1, :previous_hash,
                             :event_hash, 1)
                    """), {
                        "event_id": str(uuid.uuid4()),
                        "org_id": str(uuid.uuid4()),
                        "previous_hash": bytes(32),
                        "event_hash": bytes(32),
                    })
            with pytest.raises(DBAPIError):
                with engines[role].begin() as connection:
                    connection.execute(text(
                        "SELECT count(*) FROM agency_os_private.audit_event_chain"
                    ))
    finally:
        for engine in engines.values():
            engine.dispose()


def test_audit_chain_verifier_detects_payload_rewrite_by_database_superuser():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    original_payload = '{"synthetic": true}'
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain tamper test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain',
                     'test', :resource_id, CAST(:payload AS json), now())
            """), {
                "id": event_id, "org_id": org_id,
                "resource_id": event_id, "payload": original_payload,
            })

        with engines["migrator"].connect() as connection:
            valid = verify_audit_chain(connection, org_id)
        assert valid["valid"] is True
        assert valid["checked_events"] == 1

        # The test's isolated admin connection is a superuser and can simulate
        # a privileged rewrite; normal runtime roles cannot do this.
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                UPDATE public.audit_events
                   SET payload = '{"tampered": true}'::json
                 WHERE id = :event_id
            """), {"event_id": event_id})

        with engines["migrator"].connect() as connection:
            invalid = verify_audit_chain(connection, org_id)
        assert invalid["valid"] is False
        assert any(failure["code"] == "EVENT_HASH_MISMATCH" for failure in invalid["failures"])
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("DELETE FROM public.audit_events WHERE org_id = :org_id"), {"org_id": org_id})
            connection.execute(text("DELETE FROM public.organizations WHERE id = :org_id"), {"org_id": org_id})
        for engine in engines.values():
            engine.dispose()



def test_audit_chain_verifier_detects_superuser_deletion_of_audit_event():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain deletion test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

        with engines["admin"].begin() as connection:
            connection.execute(
                text("DELETE FROM public.audit_events WHERE id = :event_id"),
                {"event_id": event_id},
            )

        with engines["migrator"].connect() as connection:
            result = verify_audit_chain(connection, org_id)
        assert result["valid"] is False
        assert any(
            failure["code"] == "ORPHANED_CHAIN_ENTRY"
            and failure["event_id"] == event_id
            for failure in result["failures"]
        )
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(
                text("DELETE FROM public.audit_events WHERE id = :event_id"),
                {"event_id": event_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        for engine in engines.values():
            engine.dispose()



def test_audit_chain_serializes_concurrent_appends_per_org_without_cross_org_blocking():
    engines = _test_engines()
    org_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    event_specs = [
        (org_id, str(uuid.uuid4()))
        for org_id in org_ids
        for _ in range(6)
    ]
    barrier = Barrier(len(event_specs))

    def insert_event(spec):
        org_id, event_id = spec
        barrier.wait(timeout=20)
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain.concurrent',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

    try:
        with engines["admin"].begin() as connection:
            for org_id in org_ids:
                connection.execute(
                    text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                    {"id": org_id, "name": "Audit chain concurrent test"},
                )

        with ThreadPoolExecutor(max_workers=len(event_specs)) as pool:
            list(pool.map(insert_event, event_specs))

        with engines["migrator"].connect() as connection:
            for org_id in org_ids:
                rows = connection.execute(text("""
                    SELECT event_id, chain_sequence, previous_hash, event_hash
                      FROM agency_os_private.audit_event_chain
                     WHERE org_id = :org_id
                     ORDER BY chain_sequence
                """), {"org_id": org_id}).mappings().all()
                assert len(rows) == 6
                assert [row["chain_sequence"] for row in rows] == list(range(1, 7))
                assert bytes(rows[0]["previous_hash"]) == bytes(32)
                for prior, current in zip(rows, rows[1:]):
                    assert bytes(current["previous_hash"]) == bytes(prior["event_hash"])
                assert verify_audit_chain(connection, org_id)["valid"] is True
    finally:
        with engines["admin"].begin() as connection:
            for org_id in org_ids:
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
        for engine in engines.values():
            engine.dispose()


def test_migration_role_cannot_mutate_chain_entries_or_heads_directly():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain owner guard test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain.owner_guard',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    UPDATE agency_os_private.audit_event_chain
                       SET event_hash = pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex')
                     WHERE event_id = :event_id
                """), {"event_id": event_id})
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    DELETE FROM agency_os_private.audit_event_chain
                     WHERE event_id = :event_id
                """), {"event_id": event_id})
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    INSERT INTO agency_os_private.audit_event_chain (
                        event_id, org_id, chain_sequence, previous_hash,
                        event_hash, serialization_version
                    ) VALUES (
                        :event_id, :org_id, 2,
                        pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex'),
                        pg_catalog.decode(pg_catalog.repeat('11', 32), 'hex'), 1
                    )
                """), {"event_id": str(uuid.uuid4()), "org_id": org_id})
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    UPDATE agency_os_private.audit_event_chain_heads
                       SET last_sequence = 99
                     WHERE org_id = :org_id
                """), {"org_id": org_id})
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    DELETE FROM agency_os_private.audit_event_chain_heads
                     WHERE org_id = :org_id
                """), {"org_id": org_id})
    finally:
        with engines["admin"].begin() as connection:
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
        for engine in engines.values():
            engine.dispose()


def test_concurrent_audit_inserts_for_one_org_produce_contiguous_valid_chain():
    from concurrent.futures import ThreadPoolExecutor

    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_ids = [str(uuid.uuid4()) for _ in range(16)]
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Concurrent audit chain synthetic test"},
            )

        def insert_event(index: int) -> None:
            with engines["admin"].begin() as connection:
                connection.execute(text("""
                    INSERT INTO public.audit_events
                        (id, org_id, workspace_id, actor_user_id, event_type,
                         resource_type, resource_id, payload, created_at)
                    VALUES
                        (:id, :org_id, NULL, NULL, 'test.audit_chain.concurrent',
                         'test', :resource_id, CAST(:payload AS json), now())
                """), {
                    "id": event_ids[index],
                    "org_id": org_id,
                    "resource_id": event_ids[index],
                    "payload": '{"synthetic": true, "ordinal": %d}' % index,
                })

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(insert_event, range(len(event_ids))))

        with engines["migrator"].connect() as connection:
            rows = connection.execute(text("""
                SELECT event_id, chain_sequence, previous_hash, event_hash
                  FROM agency_os_private.audit_event_chain
                 WHERE org_id = :org_id
                 ORDER BY chain_sequence
            """), {"org_id": org_id}).mappings().all()
            result = verify_audit_chain(connection, org_id)

        assert len(rows) == len(event_ids)
        assert [row["chain_sequence"] for row in rows] == list(range(1, len(event_ids) + 1))
        assert len({row["event_id"] for row in rows}) == len(event_ids)
        assert all(
            bytes(rows[index]["previous_hash"]) == bytes(rows[index - 1]["event_hash"])
            for index in range(1, len(rows))
        )
        assert result["valid"] is True
        assert result["checked_events"] == len(event_ids)
    finally:
        with engines["admin"].begin() as connection:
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
        for engine in engines.values():
            engine.dispose()
