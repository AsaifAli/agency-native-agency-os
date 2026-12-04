"""PostgreSQL checks for the shared user-directory privilege boundary."""
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.engine import make_url

APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (APP_URL and WORKER_URL),
    reason="Dedicated API and worker PostgreSQL URLs are required",
)


def test_api_cannot_select_users_directly_but_can_execute_narrow_lookup_functions():
    for url in (APP_URL, WORKER_URL):
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: identity privilege tests may only use agency_os_worker_test"
        )

    engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.users', 'SELECT'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_user_by_email(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_active_user_by_id(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_user_by_oidc_subject(text, text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lock_user_by_email(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.bind_user_oidc_identity(text, text, text)', 'EXECUTE'),
                    has_table_privilege(current_user, 'public.users', 'INSERT'),
                    has_table_privilege(current_user, 'public.users', 'UPDATE'),
                    has_table_privilege(current_user, 'public.users', 'DELETE'),
                    has_column_privilege(current_user, 'public.users', 'oidc_issuer', 'UPDATE'),
                    has_column_privilege(current_user, 'public.users', 'oidc_subject', 'UPDATE'),
                    has_column_privilege(current_user, 'public.users', 'email', 'UPDATE'),
                    has_column_privilege(current_user, 'public.users', 'display_name', 'UPDATE'),
                    has_column_privilege(current_user, 'public.users', 'active', 'UPDATE')
            """)).one()
            assert privileges == (False, True, True, True, True, True, False, False, False, False, False, False, False, False)
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT * FROM public.users LIMIT 1"))
            connection.rollback()
            assert connection.execute(text(
                "SELECT count(*) FROM agency_os_private.lookup_user_by_email(:email)"
            ), {"email": ""}).scalar_one() == 0
    finally:
        engine.dispose()


def test_worker_cannot_read_or_mutate_the_shared_user_directory_or_execute_identity_lookups():
    engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.users', 'SELECT'),
                    has_table_privilege(current_user, 'public.users', 'INSERT'),
                    has_table_privilege(current_user, 'public.users', 'UPDATE'),
                    has_table_privilege(current_user, 'public.users', 'DELETE'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_user_by_email(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_active_user_by_id(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lookup_user_by_oidc_subject(text, text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.lock_user_by_email(text)', 'EXECUTE'),
                    has_function_privilege(current_user, 'agency_os_private.bind_user_oidc_identity(text, text, text)', 'EXECUTE')
            """)).one()
            assert privileges == (False, False, False, False, False, False, False, False, False)
    finally:
        engine.dispose()



@pytest.mark.parametrize("database_url", [APP_URL, WORKER_URL], ids=["api", "worker"])
def test_runtime_roles_have_no_direct_table_privileges_in_private_schema(database_url):
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            accessible_tables = connection.execute(text("""
                SELECT array_agg(
                    format('%I.%I', n.nspname, c.relname)
                    ORDER BY c.relname
                )
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'agency_os_private'
                  AND c.relkind IN ('r', 'p')
                  AND (
                        has_table_privilege(current_user, c.oid, 'SELECT')
                     OR has_table_privilege(current_user, c.oid, 'INSERT')
                     OR has_table_privilege(current_user, c.oid, 'UPDATE')
                     OR has_table_privilege(current_user, c.oid, 'DELETE')
                     OR has_table_privilege(current_user, c.oid, 'TRUNCATE')
                     OR has_table_privilege(current_user, c.oid, 'REFERENCES')
                     OR has_table_privilege(current_user, c.oid, 'TRIGGER')
                  )
            """)).scalar_one_or_none()
            assert accessible_tables is None, (
                "Private-schema tables must be accessed only through explicitly "
                "granted, reviewed SECURITY DEFINER functions; found direct "
                f"privileges: {accessible_tables}"
            )
    finally:
        engine.dispose()



def test_api_can_link_oidc_subject_without_mutating_primary_identity_fields():
    admin_url = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
    if not admin_url:
        pytest.skip("Dedicated migrator PostgreSQL URL is required for identity write test")
    for url in (admin_url, APP_URL):
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: identity mutation tests may only use agency_os_worker_test"
        )

    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    user_id = str(uuid.uuid4())
    original_email = f"identity-boundary-{uuid.uuid4().hex}@example.test"
    try:
        with admin_engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO public.users (id, email, display_name, active)
                VALUES (:id, :email, 'Synthetic identity', true)
            """), {"id": user_id, "email": original_email})

        with app_engine.begin() as connection:
            result = connection.execute(text("""
                SELECT agency_os_private.bind_user_oidc_identity(
                    :id, 'https://auth.example.test', 'synthetic-subject'
                )
            """), {"id": user_id})
            assert result.scalar_one() is True

        for statement in (
            "UPDATE public.users SET email = 'attacker@example.test' WHERE id = :id",
            "UPDATE public.users SET oidc_issuer = 'https://evil.example.test' WHERE id = :id",
        ):
            with pytest.raises(DBAPIError):
                with app_engine.begin() as connection:
                    connection.execute(text(statement), {"id": user_id})

        with app_engine.connect() as connection:
            identity = connection.execute(text("""
                SELECT email, oidc_issuer, oidc_subject
                  FROM agency_os_private.lookup_active_user_by_id(:id)
            """), {"id": user_id}).one()
            assert identity == (original_email, "https://auth.example.test", "synthetic-subject")
            assert connection.execute(text("""
                SELECT id FROM agency_os_private.lookup_user_by_email(:email)
            """), {"email": original_email}).scalar_one() == user_id
            assert connection.execute(text("""
                SELECT id FROM agency_os_private.lookup_user_by_oidc_subject(:issuer, :subject)
            """), {"issuer": "https://auth.example.test", "subject": "synthetic-subject"}).scalar_one() == user_id
            assert connection.execute(text("""
                SELECT agency_os_private.bind_user_oidc_identity(
                    :id, 'https://replacement.example.test', 'replacement-subject'
                )
            """), {"id": user_id}).scalar_one() is False
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT * FROM public.users WHERE id = :id"), {"id": user_id})

        with admin_engine.connect() as connection:
            identity = connection.execute(text("""
                SELECT email, oidc_issuer, oidc_subject
                  FROM public.users WHERE id = :id
            """), {"id": user_id}).one()
            assert identity == (original_email, "https://auth.example.test", "synthetic-subject")
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text("DELETE FROM public.users WHERE id = :id"), {"id": user_id})
        admin_engine.dispose()
        app_engine.dispose()
