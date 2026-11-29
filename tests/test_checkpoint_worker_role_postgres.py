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
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(session_user, 'public.outbox_events', 'SELECT') AS outbox_select,
                    has_table_privilege(session_user, 'public.outbox_events', 'INSERT') AS outbox_insert,
                    has_table_privilege(session_user, 'public.audit_events', 'SELECT') AS audit_select,
                    has_table_privilege(session_user, 'agency_os_private.audit_event_chain', 'SELECT') AS chain_select,
                    has_table_privilege(session_user, 'agency_os_private.audit_event_chain_heads', 'SELECT') AS heads_select,
                    has_function_privilege(
                        session_user,
                        'agency_os_private.enqueue_audit_checkpoint_request()',
                        'EXECUTE'
                    ) AS producer_execute
            """)).mappings().one()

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
