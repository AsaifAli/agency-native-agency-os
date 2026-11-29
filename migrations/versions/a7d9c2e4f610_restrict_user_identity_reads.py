"""Restrict API identity reads to exact, narrow security-definer lookups.

Revision ID: a7d9c2e4f610
Revises: aa1b2c3d4e5f
"""
from alembic import op

revision = "a7d9c2e4f610"
down_revision = "aa1b2c3d4e5f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.lookup_user_by_email(
            p_email text
        ) RETURNS TABLE (
            id varchar(36), email varchar(320), display_name varchar(200),
            active boolean, oidc_issuer varchar(500), oidc_subject varchar(255)
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT u.id, u.email, u.display_name, u.active,
                   u.oidc_issuer, u.oidc_subject
              FROM public.users AS u
             WHERE u.email = pg_catalog.lower(pg_catalog.btrim(p_email))
             LIMIT 1
        $function$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.lookup_active_user_by_id(
            p_user_id text
        ) RETURNS TABLE (
            id varchar(36), email varchar(320), display_name varchar(200),
            active boolean, oidc_issuer varchar(500), oidc_subject varchar(255)
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT u.id, u.email, u.display_name, u.active,
                   u.oidc_issuer, u.oidc_subject
              FROM public.users AS u
             WHERE u.id = p_user_id
               AND u.active IS TRUE
             LIMIT 1
        $function$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.lookup_user_by_oidc_subject(
            p_issuer text, p_subject text
        ) RETURNS TABLE (
            id varchar(36), email varchar(320), display_name varchar(200),
            active boolean, oidc_issuer varchar(500), oidc_subject varchar(255)
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT u.id, u.email, u.display_name, u.active,
                   u.oidc_issuer, u.oidc_subject
              FROM public.users AS u
             WHERE u.oidc_issuer = p_issuer
               AND u.oidc_subject = p_subject
             LIMIT 1
        $function$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.lock_user_by_email(
            p_email text
        ) RETURNS TABLE (
            id varchar(36), email varchar(320), display_name varchar(200),
            active boolean, oidc_issuer varchar(500), oidc_subject varchar(255)
        )
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RETURN QUERY
            SELECT u.id, u.email, u.display_name, u.active,
                   u.oidc_issuer, u.oidc_subject
              FROM public.users AS u
             WHERE u.email = pg_catalog.lower(pg_catalog.btrim(p_email))
             FOR UPDATE OF u;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.bind_user_oidc_identity(
            p_user_id text, p_issuer text, p_subject text
        ) RETURNS boolean
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF p_user_id IS NULL OR pg_catalog.length(p_user_id) NOT BETWEEN 1 AND 36
               OR p_issuer IS NULL OR pg_catalog.length(p_issuer) NOT BETWEEN 1 AND 500
               OR p_subject IS NULL OR pg_catalog.length(p_subject) NOT BETWEEN 1 AND 255 THEN
                RETURN false;
            END IF;

            UPDATE public.users AS u
               SET oidc_issuer = p_issuer,
                   oidc_subject = p_subject
             WHERE u.id = p_user_id
               AND u.active IS TRUE
               AND u.oidc_issuer IS NULL
               AND u.oidc_subject IS NULL;
            RETURN FOUND;
        END
        $function$
    """)

    for signature in (
        "agency_os_private.lookup_user_by_email(text)",
        "agency_os_private.lookup_active_user_by_id(text)",
        "agency_os_private.lookup_user_by_oidc_subject(text, text)",
        "agency_os_private.lock_user_by_email(text)",
        "agency_os_private.bind_user_oidc_identity(text, text, text)",
    ):
        op.execute(f"ALTER FUNCTION {signature} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, agency_os_worker, agency_os_app")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO agency_os_app")

    op.execute("GRANT USAGE ON SCHEMA agency_os_private TO agency_os_app")
    op.execute("REVOKE ALL ON TABLE public.users FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("REVOKE UPDATE (oidc_issuer, oidc_subject) ON TABLE public.users FROM agency_os_app")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring table-wide user identity reads "
        "would weaken the shared identity boundary"
    )
