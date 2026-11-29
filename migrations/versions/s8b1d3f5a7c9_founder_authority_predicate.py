"""Expose founder authority only through a scoped SECURITY DEFINER predicate.

The application role must not read founder_authorities directly. This function
returns only whether the authenticated transaction user has an active grant
and remains an active organization member.
"""
from alembic import op

revision = "s8b1d3f5a7c9"
down_revision = "s7a9c1d3f5b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.user_has_founder_authority(
            target_org_id text, actor_user_id text
        ) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT actor_user_id IS NOT NULL
               AND actor_user_id = nullif(current_setting('agency_os.user_id', true), '')
               AND session_user <> 'agency_os_worker'
               AND EXISTS (
                    SELECT 1
                    FROM public.users AS u
                    JOIN public.memberships AS m
                      ON m.user_id = u.id
                     AND m.org_id = target_org_id
                    JOIN public.founder_authorities AS fa
                      ON fa.user_id = u.id
                     AND fa.org_id = target_org_id
                     AND fa.active IS TRUE
                    WHERE u.id = actor_user_id
                      AND u.active IS TRUE
               )
        $function$
    """)
    op.execute(
        "ALTER FUNCTION agency_os_private.user_has_founder_authority(text, text) "
        "OWNER TO agency_os_migrator"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION "
        "agency_os_private.user_has_founder_authority(text, text) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION "
        "agency_os_private.user_has_founder_authority(text, text) TO agency_os_app"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the founder authority predicate "
        "would leave the application unable to verify explicit founder grants."
    )
