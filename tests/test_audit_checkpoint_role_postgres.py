"""PostgreSQL proof for the isolated audit-checkpoint database identity.

These tests use a separate login URL. Never substitute the application,
ordinary worker, or migrator connection: the point is to prove the real
checkpoint login's effective privileges.
"""
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


CHECKPOINT_URL = os.getenv("AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not CHECKPOINT_URL,
    reason=(
        "Set AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL to prove the dedicated "
        "PostgreSQL checkpoint login boundary"
    ),
)

PROTECTED_TABLES = (
    "public.organizations",
    "public.workspaces",
    "public.leads",
    "public.executions",
    "public.artifacts",
    "public.outbox_events",
    "public.audit_events",
    "agency_os_private.audit_event_chain",
    "agency_os_private.audit_event_chain_heads",
)


def _engine():
    parsed = make_url(CHECKPOINT_URL)
    assert parsed.get_backend_name() == "postgresql"
    assert parsed.database == "agency_os_worker_test", (
        "Safety check: checkpoint-role tests may only use agency_os_worker_test"
    )
    return create_engine(CHECKPOINT_URL, pool_pre_ping=True)


def test_checkpoint_login_is_non_inheriting_and_has_no_role_memberships():
    engine = _engine()
    try:
        with engine.connect() as connection:
            identity = connection.execute(text("""
                SELECT role.rolname, role.rolcanlogin, role.rolsuper,
                       role.rolcreatedb, role.rolcreaterole,
                       role.rolreplication, role.rolbypassrls, role.rolinherit,
                       current_user, session_user,
                       pg_catalog.pg_has_role(session_user, 'agency_os_checkpoint_worker', 'MEMBER') AS checkpoint_member,
                       (SELECT count(*)
                          FROM pg_catalog.pg_auth_members membership
                         WHERE membership.member = role.oid) AS memberships
                FROM pg_catalog.pg_roles role
                WHERE role.rolname = current_user
            """)).mappings().one()

            assert identity["rolname"] == "agency_os_checkpoint_worker_local"
            assert identity["current_user"] == "agency_os_checkpoint_worker_local"
            assert identity["session_user"] == "agency_os_checkpoint_worker_local"
            assert identity["rolcanlogin"] is True
            assert identity["rolsuper"] is False
            assert identity["rolcreatedb"] is False
            assert identity["rolcreaterole"] is False
            assert identity["rolreplication"] is False
            assert identity["rolbypassrls"] is False
            assert identity["rolinherit"] is True
            assert identity["checkpoint_member"] is True
            assert identity["memberships"] == 1
    finally:
        engine.dispose()


def test_checkpoint_login_has_no_public_or_private_schema_usage():
    engine = _engine()
    try:
        with engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    pg_catalog.has_schema_privilege(
                        current_user, 'public', 'USAGE'
                    ) AS public_usage,
                    pg_catalog.has_schema_privilege(
                        current_user, 'agency_os_private', 'USAGE'
                    ) AS private_usage
            """)).mappings().one()

            assert privileges["public_usage"] is False
            assert privileges["private_usage"] is False
    finally:
        engine.dispose()


def test_checkpoint_login_has_no_direct_table_privileges():
    engine = _engine()
    try:
        with engine.connect() as connection:
            for table_name in PROTECTED_TABLES:
                schema_name, relation_name = table_name.split(".", 1)
                table_oid = connection.execute(text("""
                    SELECT relation.oid
                    FROM pg_catalog.pg_class AS relation
                    JOIN pg_catalog.pg_namespace AS schema
                      ON schema.oid = relation.relnamespace
                    WHERE schema.nspname = :schema_name
                      AND relation.relname = :relation_name
                """), {
                    "schema_name": schema_name,
                    "relation_name": relation_name,
                }).scalar_one_or_none()
                assert table_oid is not None, f"Required protected table is missing: {table_name}"

                privileges = connection.execute(text("""
                    SELECT
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'SELECT') AS can_select,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'INSERT') AS can_insert,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'UPDATE') AS can_update,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'DELETE') AS can_delete,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'TRUNCATE') AS can_truncate,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'REFERENCES') AS can_reference,
                        pg_catalog.has_table_privilege(current_user, :table_oid, 'TRIGGER') AS can_trigger
                """), {"table_oid": table_oid}).mappings().one()

                assert not any(privileges.values()), (
                    f"Checkpoint login has unexpected direct privilege on {table_name}: "
                    f"{dict(privileges)}"
                )
    finally:
        engine.dispose()


@pytest.mark.parametrize("table_name", PROTECTED_TABLES)
def test_checkpoint_login_cannot_select_protected_tables(table_name):
    engine = _engine()
    try:
        with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text(f"SELECT 1 FROM {table_name} LIMIT 1"))
    finally:
        engine.dispose()


def test_checkpoint_login_cannot_execute_the_request_producer_trigger_function():
    engine = _engine()
    try:
        with engine.connect() as connection:
            function_oid = connection.execute(text("""
                SELECT procedure.oid
                FROM pg_catalog.pg_proc AS procedure
                JOIN pg_catalog.pg_namespace AS schema
                  ON schema.oid = procedure.pronamespace
                WHERE schema.nspname = 'agency_os_private'
                  AND procedure.proname = 'enqueue_audit_checkpoint_request'
                  AND procedure.pronargs = 0
            """)).scalar_one()
            allowed = connection.execute(text("""
                SELECT pg_catalog.has_function_privilege(
                    current_user, :function_oid, 'EXECUTE'
                )
            """), {"function_oid": function_oid}).scalar_one()
            assert allowed is False
    finally:
        engine.dispose()
