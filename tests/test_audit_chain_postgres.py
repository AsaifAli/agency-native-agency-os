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


def test_migrator_is_trusted_chain_owner_but_cannot_rewrite_audit_events():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain trusted owner test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain.owner_guard',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

        # The migrator is the documented trusted owner of private chain tables.
        # It must retain DDL/recovery authority; app/worker roles are tested
        # separately and have no direct privileges on these tables.
        with engines["migrator"].connect() as connection:
            assert connection.execute(text("""
                SELECT pg_catalog.pg_get_userbyid(c.relowner)
                  FROM pg_catalog.pg_class AS c
                 WHERE c.oid = 'agency_os_private.audit_event_chain'::regclass
            """)).scalar_one() == "agency_os_migrator"
            assert connection.execute(text("""
                SELECT has_table_privilege(
                    current_user, 'agency_os_private.audit_event_chain', 'UPDATE'
                )
            """)).scalar_one() is True

        # Even the trusted migrator cannot rewrite or delete audit events:
        # the append-only trigger checks session_user, not table ownership.
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    UPDATE public.audit_events
                       SET event_type = 'test.audit_chain.tampered'
                     WHERE id = :event_id
                """), {"event_id": event_id})
        with pytest.raises(DBAPIError):
            with engines["migrator"].begin() as connection:
                connection.execute(text("""
                    DELETE FROM public.audit_events WHERE id = :event_id
                """), {"event_id": event_id})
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

def test_audit_chain_verifier_detects_nonzero_hash_on_empty_chain_head():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain empty head tamper test"},
            )
            connection.execute(text("""
                INSERT INTO agency_os_private.audit_event_chain_heads
                    (org_id, last_sequence, last_hash)
                VALUES (:org_id, 0, :last_hash)
            """), {"org_id": org_id, "last_hash": bytes([1]) * 32})

        with engines["migrator"].connect() as connection:
            result = verify_audit_chain(connection, org_id)

        assert result["valid"] is False
        assert any(
            failure["code"] == "CHAIN_HEAD_HASH_MISMATCH"
            for failure in result["failures"]
        )
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain_heads
                 WHERE org_id = :org_id
            """), {"org_id": org_id})
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        for engine in engines.values():
            engine.dispose()

@pytest.mark.parametrize(
    ("mutation", "expected_failure"),
    [
        ("previous_hash", "PREVIOUS_HASH_MISMATCH"),
        ("event_hash", "EVENT_HASH_MISMATCH"),
        ("chain_sequence", "SEQUENCE_GAP"),
    ],
)
def test_audit_chain_verifier_detects_privileged_ledger_metadata_tampering(
    mutation, expected_failure
):
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    mutations = {
        "previous_hash": (
            text("""
                UPDATE agency_os_private.audit_event_chain
                   SET previous_hash = :value
                 WHERE org_id = :org_id AND event_id = :event_id
            """),
            bytes([1]) * 32,
        ),
        "event_hash": (
            text("""
                UPDATE agency_os_private.audit_event_chain
                   SET event_hash = :value
                 WHERE org_id = :org_id AND event_id = :event_id
            """),
            bytes([1]) * 32,
        ),
        "chain_sequence": (
            text("""
                UPDATE agency_os_private.audit_event_chain
                   SET chain_sequence = :value
                 WHERE org_id = :org_id AND event_id = :event_id
            """),
            2,
        ),
    }
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain metadata tamper test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain.metadata_tamper',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

        statement, value = mutations[mutation]
        with engines["admin"].begin() as connection:
            connection.execute(statement, {
                "org_id": org_id, "event_id": event_id, "value": value,
            })

        with engines["migrator"].connect() as connection:
            result = verify_audit_chain(connection, org_id)

        assert result["valid"] is False
        assert any(
            failure["code"] == expected_failure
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
                text("DELETE FROM public.audit_events WHERE org_id = :org_id"),
                {"org_id": org_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        for engine in engines.values():
            engine.dispose()

def test_audit_chain_verifier_detects_migrator_rewrite_after_disabling_append_only_trigger():
    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Audit chain migrator trigger-bypass test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.audit_chain.migrator_bypass',
                     'test', :resource_id, '{"synthetic": true}'::json, now())
            """), {"id": event_id, "org_id": org_id, "resource_id": event_id})

        with engines["migrator"].connect() as connection:
            before = verify_audit_chain(connection, org_id)
        assert before["valid"] is True

        # The migration role owns the database objects and can disable its
        # append-only trigger. This is a privileged-administrator boundary,
        # not a protection that a database-local trigger can enforce.
        with engines["migrator"].begin() as connection:
            connection.execute(text(
                "ALTER TABLE public.audit_events DISABLE TRIGGER audit_events_append_only"
            ))
            connection.execute(text("""
                UPDATE public.audit_events
                   SET payload = '{"tampered_by_migrator": true}'::json
                 WHERE id = :event_id
            """), {"event_id": event_id})
            connection.execute(text(
                "ALTER TABLE public.audit_events ENABLE TRIGGER audit_events_append_only"
            ))

        with engines["migrator"].connect() as connection:
            after = verify_audit_chain(connection, org_id)
        assert after["valid"] is False
        assert any(
            failure["code"] == "EVENT_HASH_MISMATCH"
            and failure["event_id"] == event_id
            for failure in after["failures"]
        )
    finally:
        # Ensure a failed assertion cannot leave the test database trigger
        # disabled for later tests.
        with engines["migrator"].begin() as connection:
            connection.execute(text(
                "ALTER TABLE public.audit_events ENABLE TRIGGER audit_events_append_only"
            ))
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


def test_checkpoint_snapshot_requires_repeatable_read_transaction():
    from app.audit_chain import read_audit_chain_checkpoint_snapshot

    class Result:
        def scalar_one(self):
            return "read committed"

    class Connection:
        def in_transaction(self):
            return True

        def execute(self, statement, params=None):
            return Result()

    with pytest.raises(RuntimeError, match="REPEATABLE READ"):
        read_audit_chain_checkpoint_snapshot(
            Connection(), "org-synthetic-001", checkpoint_sequence=1
        )


def test_checkpoint_snapshot_requires_an_explicit_transaction():
    from app.audit_chain import read_audit_chain_checkpoint_snapshot

    class Connection:
        def in_transaction(self):
            return False

    with pytest.raises(RuntimeError, match="active .* transaction"):
        read_audit_chain_checkpoint_snapshot(
            Connection(), "org-synthetic-001", checkpoint_sequence=1
        )


def test_checkpoint_snapshot_does_not_return_hash_for_invalid_local_chain(monkeypatch):
    from app import audit_chain

    class Result:
        def scalar_one(self):
            return "repeatable read"

    class Connection:
        def in_transaction(self):
            return True

        def execute(self, statement, params=None):
            return Result()

    monkeypatch.setattr(
        audit_chain,
        "verify_audit_chain",
        lambda connection, org_id: {
            "valid": False,
            "org_id": org_id,
            "head_sequence": 1,
            "head_hash": "a" * 64,
            "failures": [{"code": "EVENT_HASH_MISMATCH"}],
        },
    )

    result = audit_chain.read_audit_chain_checkpoint_snapshot(
        Connection(), "org-synthetic-001", checkpoint_sequence=1
    )
    assert result["status"] == "local_chain_invalid"
    assert result["database_hash_at_checkpoint"] is None


def test_checkpoint_snapshot_returns_verified_prefix_and_current_head(monkeypatch):
    from app import audit_chain

    class Result:
        def __init__(self, value=None, row=None):
            self.value = value
            self.row = row

        def scalar_one(self):
            return self.value

        def mappings(self):
            return self

        def first(self):
            return self.row

    class Connection:
        def in_transaction(self):
            return True

        def execute(self, statement, params=None):
            sql = str(statement)
            if "SHOW transaction_isolation" in sql:
                return Result(value="repeatable read")
            if "SELECT event_hash, serialization_version" in sql:
                assert params == {"org_id": "org-synthetic-001", "sequence": 1}
                return Result(row={
                    "event_hash": bytes.fromhex("a" * 64),
                    "serialization_version": 1,
                })
            raise AssertionError(f"Unexpected SQL in test: {sql}")

    monkeypatch.setattr(
        audit_chain,
        "verify_audit_chain",
        lambda connection, org_id: {
            "valid": True,
            "org_id": org_id,
            "head_sequence": 3,
            "head_hash": "b" * 64,
            "failures": [],
        },
    )

    result = audit_chain.read_audit_chain_checkpoint_snapshot(
        Connection(), "org-synthetic-001", checkpoint_sequence=1
    )
    assert result["status"] == "snapshot_verified"
    assert result["database_hash_at_checkpoint"] == "a" * 64
    assert result["database_head_sequence"] == 3
    assert result["database_head_hash"] == "b" * 64
    assert result["database_serialization_version"] == 1


def test_checkpoint_snapshot_reads_exact_prefix_in_repeatable_read_postgres_transaction():
    from app.audit_chain import read_audit_chain_checkpoint_snapshot

    engines = _test_engines()
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    try:
        with engines["admin"].begin() as connection:
            connection.execute(
                text("INSERT INTO public.organizations (id, name, created_at) VALUES (:id, :name, now())"),
                {"id": org_id, "name": "Checkpoint snapshot synthetic test"},
            )
            connection.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, NULL, NULL, 'test.checkpoint_snapshot',
                     'test', :resource_id, CAST(:payload AS json), now())
            """), {
                "id": event_id,
                "org_id": org_id,
                "resource_id": event_id,
                "payload": '{"synthetic": true, "checkpoint_snapshot": true}',
            })

        with engines["migrator"].connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                snapshot = read_audit_chain_checkpoint_snapshot(
                    connection, org_id, checkpoint_sequence=1
                )

        assert snapshot["status"] == "snapshot_verified"
        assert snapshot["org_id"] == org_id
        assert snapshot["database_head_sequence"] == 1
        assert snapshot["database_hash_at_checkpoint"] is not None
        assert len(snapshot["database_hash_at_checkpoint"]) == 64
        assert snapshot["database_head_hash"] == snapshot["database_hash_at_checkpoint"]
        assert snapshot["database_serialization_version"] == 1
        assert snapshot["failures"] == []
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
