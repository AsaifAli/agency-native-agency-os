"""PostgreSQL integration tests for event-bound audit checkpoint capabilities."""

import hashlib
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


CHECKPOINT_URL = os.getenv("AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL")
ADMIN_URL = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")


def _engines():
    urls = {
        "admin": ADMIN_URL,
        "checkpoint": CHECKPOINT_URL,
        "app": APP_URL,
        "worker": WORKER_URL,
    }
    if not all(urls.values()):
        pytest.skip("Checkpoint capability PostgreSQL URLs are not configured")
    for url in urls.values():
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: checkpoint capability tests may only use agency_os_worker_test"
        )
    return {key: create_engine(value, pool_pre_ping=True) for key, value in urls.items()}


def _fixture_event(engine, *, attempts=0):
    org_id = str(uuid.uuid4())
    audit_id = str(uuid.uuid4())
    outbox_id = str(uuid.uuid4())
    key = f"audit-checkpoint:v1:{org_id}:1:1"
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO public.organizations (id, name, created_at) VALUES (:id, 'Checkpoint synthetic', now())"
        ), {"id": org_id})
        connection.execute(text("""
            INSERT INTO public.audit_events
                (id, org_id, workspace_id, actor_user_id, event_type,
                 resource_type, resource_id, payload, created_at)
            VALUES (:id, :org, NULL, NULL, 'test.checkpoint', 'test',
                    :resource, CAST(:payload AS json), now())
        """), {
            "id": audit_id, "org": org_id, "resource": audit_id,
            "payload": '{"synthetic":true}',
        })
        connection.execute(text("""
            INSERT INTO public.outbox_events
                (id, org_id, workspace_id, event_type, schema_version,
                 aggregate_type, aggregate_id, idempotency_key, payload,
                 status, attempts, max_attempts, available_at, created_at)
            VALUES (:id, :org, NULL, 'security.audit_checkpoint.requested', 1,
                    'audit_chain', :org, :key,
                    json_build_object('org_id', :org, 'chain_sequence', 1),
                    'pending', :attempts, 3, now(), now())
        """), {"id": outbox_id, "org": org_id, "key": key, "attempts": attempts})
    return org_id, outbox_id


def _token():
    raw = os.urandom(32)
    return raw, hashlib.sha256(raw).digest()


def test_checkpoint_role_has_no_direct_table_or_schema_access():
    engines = _engines()
    try:
        with engines["checkpoint"].connect() as connection:
            role = connection.execute(text("""
                SELECT session_user, current_user, rolsuper, rolbypassrls,
                       rolinherit, pg_has_role(session_user, 'agency_os_app', 'MEMBER') app_member,
                       pg_has_role(session_user, 'agency_os_worker', 'MEMBER') worker_member,
                       pg_has_role(session_user, 'agency_os_migrator', 'MEMBER') migrator_member
                  FROM pg_roles WHERE rolname = session_user
            """)).mappings().one()
            assert role["session_user"] == "agency_os_checkpoint_worker"
            assert role["current_user"] == "agency_os_checkpoint_worker"
            assert role["rolsuper"] is False
            assert role["rolbypassrls"] is False
            assert role["rolinherit"] is False
            assert role["app_member"] is False
            assert role["worker_member"] is False
            assert role["migrator_member"] is False
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'public', 'USAGE')"
            )).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'agency_os_private', 'USAGE')"
            )).scalar_one() is True
            for statement in (
                "SELECT id FROM public.outbox_events LIMIT 1",
                "SELECT id FROM public.audit_events LIMIT 1",
                "SELECT event_id FROM agency_os_private.audit_event_chain LIMIT 1",
                "SELECT event_id FROM agency_os_private.audit_checkpoint_capabilities LIMIT 1",
            ):
                with pytest.raises(DBAPIError):
                    connection.execute(text(statement))
                    connection.rollback()
    finally:
        for engine in engines.values():
            engine.dispose()


def test_checkpoint_claim_is_event_bound_and_reads_only_canonical_chain_head():
    engines = _engines()
    org_id, event_id = _fixture_event(engines["admin"])
    raw, digest = _token()
    try:
        with engines["checkpoint"].begin() as connection:
            claimed = connection.execute(text("""
                SELECT * FROM agency_os_private.claim_audit_checkpoint_event(
                    :worker_id, 60, :token_hash
                )
            """), {"worker_id": "checkpoint-ci", "token_hash": digest}).mappings().one()
            assert claimed["event_id"] == event_id
            assert claimed["org_id"] == org_id
            assert claimed["chain_sequence"] == 1
            assert claimed["lease_generation"] == 1

            material = connection.execute(text("""
                SELECT * FROM agency_os_private.read_audit_checkpoint_material(
                    :token_hash, :generation
                )
            """), {"token_hash": digest, "generation": 1}).mappings().one()
            assert material["org_id"] == org_id
            assert material["chain_sequence"] == 1
            assert len(bytes(material["chain_hash"])) == 32

            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT * FROM agency_os_private.read_audit_checkpoint_material(
                        :token_hash, :generation
                    )
                """), {"token_hash": hashlib.sha256(raw).digest(), "generation": 1})
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("DELETE FROM public.outbox_events WHERE id=:id"), {"id": event_id})
            connection.execute(text("DELETE FROM agency_os_private.audit_event_chain WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM agency_os_private.audit_event_chain_heads WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM public.audit_events WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM public.organizations WHERE id=:org"), {"org": org_id})
        for engine in engines.values():
            engine.dispose()


def test_checkpoint_lease_generation_fences_stale_capabilities_and_completion_is_idempotency_safe():
    engines = _engines()
    org_id, event_id = _fixture_event(engines["admin"])
    _, first_digest = _token()
    _, second_digest = _token()
    try:
        with engines["checkpoint"].begin() as connection:
            first = connection.execute(text("""
                SELECT * FROM agency_os_private.claim_audit_checkpoint_event(
                    'checkpoint-ci', 60, :token_hash
                )
            """), {"token_hash": first_digest}).mappings().one()
            assert first["lease_generation"] == 1

        with engines["admin"].begin() as connection:
            connection.execute(text("""
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET lease_expires_at = now() - interval '1 second'
                 WHERE event_id = :event
            """), {"event": event_id})

        with engines["checkpoint"].begin() as connection:
            second = connection.execute(text("""
                SELECT * FROM agency_os_private.claim_audit_checkpoint_event(
                    'checkpoint-ci', 60, :token_hash
                )
            """), {"token_hash": second_digest}).mappings().one()
            assert second["lease_generation"] == 2
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT * FROM agency_os_private.read_audit_checkpoint_material(
                        :token_hash, 1
                    )
                """), {"token_hash": first_digest})

            connection.execute(text("""
                SELECT agency_os_private.complete_audit_checkpoint_event(
                    :token_hash, 2
                )
            """), {"token_hash": second_digest})
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT agency_os_private.complete_audit_checkpoint_event(
                        :token_hash, 2
                    )
                """), {"token_hash": second_digest})
        with engines["admin"].connect() as connection:
            status = connection.execute(text(
                "SELECT status FROM public.outbox_events WHERE id=:id"
            ), {"id": event_id}).scalar_one()
            assert status == "published"
    finally:
        with engines["admin"].begin() as connection:
            connection.execute(text("DELETE FROM public.outbox_events WHERE id=:id"), {"id": event_id})
            connection.execute(text("DELETE FROM agency_os_private.audit_checkpoint_capabilities WHERE event_id=:id"), {"id": event_id})
            connection.execute(text("DELETE FROM agency_os_private.audit_event_chain WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM agency_os_private.audit_event_chain_heads WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM public.audit_events WHERE org_id=:org"), {"org": org_id})
            connection.execute(text("DELETE FROM public.organizations WHERE id=:org"), {"org": org_id})
        for engine in engines.values():
            engine.dispose()


def test_app_and_ordinary_worker_cannot_execute_checkpoint_capability_functions():
    engines = _engines()
    try:
        for role in ("app", "worker"):
            with engines[role].connect() as connection:
                for function in (
                    "agency_os_private.claim_audit_checkpoint_event(text, integer, bytea)",
                    "agency_os_private.renew_audit_checkpoint_event(bytea, bigint, integer)",
                    "agency_os_private.read_audit_checkpoint_material(bytea, bigint)",
                    "agency_os_private.complete_audit_checkpoint_event(bytea, bigint)",
                    "agency_os_private.fail_audit_checkpoint_event(bytea, bigint, text, integer)",
                ):
                    assert connection.execute(text(
                        "SELECT has_function_privilege(current_user, :fn, 'EXECUTE')"
                    ), {"fn": function}).scalar_one() is False
    finally:
        for engine in engines.values():
            engine.dispose()
