"""PostgreSQL privilege proof for the isolated audit checkpoint login."""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.audit_checkpoint_database import verify_checkpoint_worker_database_role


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
                       pg_has_role(session_user, 'agency_os_migrator', 'MEMBER') AS migrator_member,
                       pg_has_role(session_user, 'agency_os_checkpoint_worker', 'MEMBER') AS checkpoint_member
                  FROM pg_roles
                 WHERE rolname = session_user
            """)).mappings().one()

            assert row["session_user"] == "agency_os_checkpoint_worker_local"
            assert row["current_user"] == "agency_os_checkpoint_worker_local"
            assert row["rolcanlogin"] is True
            assert row["rolsuper"] is False
            assert row["rolcreatedb"] is False
            assert row["rolcreaterole"] is False
            assert row["rolinherit"] is True
            assert row["checkpoint_member"] is True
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
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'agency_os_checkpoint', 'USAGE')"
            )).scalar_one() is True

            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'agency_os_checkpoint', 'CREATE')"
            )).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'public', 'CREATE')"
            )).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user, 'agency_os_private', 'CREATE')"
            )).scalar_one() is False

            checkpoint_object_privileges = connection.execute(text("""
                SELECT COALESCE(bool_or(
                    pg_catalog.has_table_privilege(
                        session_user, relation.oid, requested.privilege_name
                    )
                ), false)
                  FROM pg_catalog.pg_class AS relation
                  JOIN pg_catalog.pg_namespace AS schema
                    ON schema.oid = relation.relnamespace
                  CROSS JOIN (
                      VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                             ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
                  ) AS requested(privilege_name)
                 WHERE schema.nspname = 'agency_os_checkpoint'
                   AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
            """)).scalar_one()
            assert checkpoint_object_privileges is False

            allowed_functions = connection.execute(text("""
                SELECT procedure.proname
                  FROM pg_catalog.pg_proc AS procedure
                  JOIN pg_catalog.pg_namespace AS schema
                    ON schema.oid = procedure.pronamespace
                 WHERE schema.nspname = 'agency_os_checkpoint'
                   AND pg_catalog.has_function_privilege(
                       session_user, procedure.oid, 'EXECUTE'
                   )
            """)).scalars().all()
            assert set(allowed_functions) == {
                "claim_audit_checkpoint",
                "renew_audit_checkpoint",
                "read_audit_checkpoint_material",
                "complete_audit_checkpoint",
                "fail_audit_checkpoint",
                "verify_audit_checkpoint_snapshot",
                "read_audit_checkpoint_created_at",
            }
            function_security = connection.execute(text("""
                SELECT procedure.proname, procedure.prosecdef,
                       pg_catalog.pg_get_userbyid(procedure.proowner) AS owner,
                       procedure.proconfig
                  FROM pg_catalog.pg_proc AS procedure
                  JOIN pg_catalog.pg_namespace AS schema
                    ON schema.oid = procedure.pronamespace
                 WHERE schema.nspname = 'agency_os_checkpoint'
            """)).mappings().all()
            assert len(function_security) == 7
            verify_checkpoint_worker_database_role(engine)
            assert all(row["prosecdef"] for row in function_security)
            assert all(row["owner"] == "agency_os_migrator" for row in function_security)
            assert all(
                "search_path=pg_catalog, public, agency_os_private" in (row["proconfig"] or [])
                for row in function_security
            )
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
            table_privileges = connection.execute(text("""
                WITH protected_tables AS (
                    SELECT schema.nspname, relation.relname, relation.oid
                      FROM pg_catalog.pg_class relation
                      JOIN pg_catalog.pg_namespace schema
                        ON schema.oid = relation.relnamespace
                     WHERE (schema.nspname = 'public'
                            AND relation.relname IN ('outbox_events', 'audit_events'))
                        OR (schema.nspname = 'agency_os_private'
                            AND relation.relname IN (
                                'audit_event_chain', 'audit_event_chain_heads',
                                'audit_checkpoint_capabilities'
                            ))
                ),
                requested_privileges(privilege_name) AS (
                    VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                           ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
                )
                SELECT protected_tables.nspname,
                       protected_tables.relname,
                       requested_privileges.privilege_name,
                       pg_catalog.has_table_privilege(
                           session_user, protected_tables.oid,
                           requested_privileges.privilege_name
                       ) AS granted
                  FROM protected_tables
                  CROSS JOIN requested_privileges
            """)).mappings().all()

            assert len(table_privileges) == 5 * 7
            assert all(row["granted"] is False for row in table_privileges)

            sequence_privileges = connection.execute(text("""
                SELECT COALESCE(bool_or(
                    pg_catalog.has_sequence_privilege(
                        session_user, relation.oid, requested.privilege_name
                    )
                ), false) AS any_sequence_privilege
                  FROM pg_catalog.pg_class relation
                  JOIN pg_catalog.pg_namespace schema
                    ON schema.oid = relation.relnamespace
                  CROSS JOIN (
                      VALUES ('USAGE'), ('SELECT'), ('UPDATE')
                  ) AS requested(privilege_name)
                 WHERE relation.relkind = 'S'
                   AND schema.nspname IN ('public', 'agency_os_private', 'agency_os_checkpoint')
            """)).scalar_one()
            assert sequence_privileges is False

            producer_execute = connection.execute(text("""
                SELECT pg_catalog.has_function_privilege(
                    session_user,
                    procedure.oid,
                    'EXECUTE'
                )
                  FROM pg_catalog.pg_proc procedure
                  JOIN pg_catalog.pg_namespace schema
                    ON schema.oid = procedure.pronamespace
                 WHERE schema.nspname = 'agency_os_private'
                   AND procedure.proname = 'enqueue_audit_checkpoint_request'
                   AND procedure.pronargs = 0
            """)).scalar_one()
            assert producer_execute is False
    finally:
        engine.dispose()

@pytest.mark.parametrize(
    "statement",
    [
        "SELECT id FROM public.outbox_events LIMIT 1",
        "SELECT id FROM public.audit_events LIMIT 1",
        "SELECT event_id FROM agency_os_private.audit_event_chain LIMIT 1",
        "SELECT event_id FROM agency_os_private.audit_checkpoint_capabilities LIMIT 1",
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


def test_checkpoint_login_cannot_claim_under_another_authenticated_instance_identity():
    parsed = make_url(CHECKPOINT_URL)
    peer_url = parsed.set(username="agency_os_checkpoint_worker_peer")
    engine = create_engine(peer_url, pool_pre_ping=True)
    try:
        assert verify_checkpoint_worker_database_role(engine) == "agency_os_checkpoint_worker_peer"
        with engine.begin() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.claim_audit_checkpoint(
                          'agency_os_checkpoint_worker_local',
                          decode(repeat('00', 32), 'hex'),
                          30
                      )
                """))
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv("AGENCY_OS_TEST_DATABASE_URL"),
    reason="Requires the disposable PostgreSQL superuser fixture to test legacy login retirement",
)
def test_legacy_shared_checkpoint_role_cannot_claim_even_if_login_is_enabled():
    import secrets

    from sqlalchemy import create_engine, text

    admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    assert admin_url, "This proof requires the disposable CI PostgreSQL admin URL"
    parsed_admin = make_url(admin_url)
    assert parsed_admin.get_backend_name() == "postgresql"
    assert parsed_admin.database == "agency_os_worker_test", (
        "Safety check: legacy-role mutation is allowed only in the disposable CI database"
    )

    password = secrets.token_urlsafe(24)
    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    legacy_engine = None
    try:
        with admin_engine.begin() as connection:
            statement = connection.execute(
                text("SELECT format('ALTER ROLE agency_os_checkpoint_worker LOGIN PASSWORD %L', CAST(:password AS text))"),
                {"password": password},
            ).scalar_one()
            connection.exec_driver_sql(statement)

        legacy_url = parsed_admin.set(
            username="agency_os_checkpoint_worker",
            password=password,
        )
        legacy_engine = create_engine(legacy_url, pool_pre_ping=True)
        with legacy_engine.begin() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.claim_audit_checkpoint(
                          'agency_os_checkpoint_worker',
                          decode(repeat('00', 32), 'hex'),
                          30
                      )
                """))
    finally:
        if legacy_engine is not None:
            legacy_engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER ROLE agency_os_checkpoint_worker NOLOGIN PASSWORD NULL"
            )
        admin_engine.dispose()
