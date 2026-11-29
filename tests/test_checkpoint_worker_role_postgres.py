"""PostgreSQL privilege proof for the isolated audit checkpoint login."""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


CHECKPOINT_URL = os.getenv("AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not CHECKPOINT_URL,
    reason="Set AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL for checkpoint-role PostgreSQL tests",
)


def test_checkpoint_login_is_nobypassrls_noinherit_and_not_a_member_of_runtime_roles():
    parsed = make_url(CHECKPOINT_URL)
    assert parsed.get_backend_name() == "postgresql"
    assert parsed.database == "agency_os_worker_test", (
        "Safety check: checkpoint-role tests may only use agency_os_worker_test"
    )

    engine = create_engine(CHECKPOINT_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            row = connection.execute(text("""
                SELECT session_user, current_user, rolcanlogin, rolsuper,
                       rolcreatedb, rolcreaterole, rolinherit, rolbypassrls,
                       pg_has_role(session_user, 'agency_os_app', 'MEMBER') AS app_member,
                       pg_has_role(session_user, 'agency_os_worker', 'MEMBER') AS worker_member,
                       pg_has_role(session_user, 'agency_os_migrator', 'MEMBER') AS migrator_member
                  FROM pg_roles
                 WHERE rolname = session_user
            """)).mappings().one()

            assert row["session_user"] == "agency_os_checkpoint_worker"
            assert row["current_user"] == "agency_os_checkpoint_worker"
            assert row["rolcanlogin"] is True
            assert row["rolsuper"] is False
            assert row["rolcreatedb"] is False
            assert row["rolcreaterole"] is False
            assert row["rolinherit"] is False
            assert row["rolbypassrls"] is False
            assert row["app_member"] is False
            assert row["worker_member"] is False
            assert row["migrator_member"] is False

            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'public', 'USAGE')"
            )).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'agency_os_private', 'USAGE')"
            )).scalar_one() is False
    finally:
        engine.dispose()


def test_checkpoint_login_cannot_read_generic_outbox_or_private_audit_chain():
    engine = create_engine(CHECKPOINT_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT id FROM public.outbox_events LIMIT 1"))
            connection.rollback()

            with pytest.raises(DBAPIError):
                connection.execute(text(
                    "SELECT event_id FROM agency_os_private.audit_event_chain LIMIT 1"
                ))
            connection.rollback()
    finally:
        engine.dispose()


def test_checkpoint_login_has_no_direct_privileges_on_audit_or_outbox_tables():
    engine = create_engine(CHECKPOINT_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            table_oids = connection.execute(text("""
                SELECT
                    (SELECT relation.oid FROM pg_catalog.pg_class relation
                     JOIN pg_catalog.pg_namespace schema ON schema.oid = relation.relnamespace
                     WHERE schema.nspname = 'public' AND relation.relname = 'outbox_events') AS outbox_oid,
                    (SELECT relation.oid FROM pg_catalog.pg_class relation
                     JOIN pg_catalog.pg_namespace schema ON schema.oid = relation.relnamespace
                     WHERE schema.nspname = 'public' AND relation.relname = 'audit_events') AS audit_oid,
                    (SELECT relation.oid FROM pg_catalog.pg_class relation
                     JOIN pg_catalog.pg_namespace schema ON schema.oid = relation.relnamespace
                     WHERE schema.nspname = 'agency_os_private' AND relation.relname = 'audit_event_chain') AS chain_oid,
                    (SELECT relation.oid FROM pg_catalog.pg_class relation
                     JOIN pg_catalog.pg_namespace schema ON schema.oid = relation.relnamespace
                     WHERE schema.nspname = 'agency_os_private' AND relation.relname = 'audit_event_chain_heads') AS heads_oid,
                    (SELECT procedure.oid FROM pg_catalog.pg_proc procedure
                     JOIN pg_catalog.pg_namespace schema ON schema.oid = procedure.pronamespace
                     WHERE schema.nspname = 'agency_os_private'
                       AND procedure.proname = 'enqueue_audit_checkpoint_request'
                       AND procedure.pronargs = 0) AS producer_oid
            """)).mappings().one()
            privileges = connection.execute(text("""
                SELECT
                    pg_catalog.has_table_privilege(session_user, :outbox_oid, 'SELECT') AS outbox_select,
                    pg_catalog.has_table_privilege(session_user, :outbox_oid, 'INSERT') AS outbox_insert,
                    pg_catalog.has_table_privilege(session_user, :audit_oid, 'SELECT') AS audit_select,
                    pg_catalog.has_table_privilege(session_user, :chain_oid, 'SELECT') AS chain_select,
                    pg_catalog.has_table_privilege(session_user, :heads_oid, 'SELECT') AS heads_select,
                    pg_catalog.has_function_privilege(session_user, :producer_oid, 'EXECUTE') AS producer_execute
            """), dict(table_oids)).mappings().one()

            assert all(value is False for value in privileges.values())
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT id FROM public.outbox_events LIMIT 1",
        "SELECT id FROM public.audit_events LIMIT 1",
        "SELECT event_id FROM agency_os_private.audit_event_chain LIMIT 1",
        "SELECT org_id FROM agency_os_private.audit_event_chain_heads LIMIT 1",
    ],
)
def test_checkpoint_login_cannot_read_audit_or_outbox_tables(statement):
    engine = create_engine(CHECKPOINT_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text(statement))
            connection.rollback()
    finally:
        engine.dispose()
