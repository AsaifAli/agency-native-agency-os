"""Verify a founder-signed approval without impersonating the approval actor.

The ordinary founder predicate intentionally accepts only the authenticated
actor. Approval consumption is different: it must verify the stored approver,
which may not be the caller consuming the approval. This narrowly scoped
predicate accepts an approval identifier, not an arbitrary user identifier,
and returns only whether that persisted approval has a valid founder signer.
"""
from alembic import op


revision = "c3d5e7a9b1f2"
down_revision = "ab2d4f6a8c0e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.approval_decider_is_active_founder(
            p_org_id text,
            p_approval_id text
        )
        RETURNS boolean
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT session_user <> 'agency_os_worker'
               AND EXISTS (
                    SELECT 1
                    FROM public.approvals AS approval
                    JOIN public.founder_authorities AS authority
                      ON authority.org_id = approval.org_id
                     AND authority.user_id = approval.decided_by
                     AND authority.active IS TRUE
                    JOIN public.users AS approver
                      ON approver.id = approval.decided_by
                     AND approver.active IS TRUE
                    JOIN public.memberships AS approver_membership
                      ON approver_membership.org_id = approval.org_id
                     AND approver_membership.user_id = approver.id
                    JOIN public.users AS actor
                      ON actor.id = nullif(
                          current_setting('agency_os.user_id', true), ''
                      )
                     AND actor.active IS TRUE
                    JOIN public.memberships AS actor_membership
                      ON actor_membership.org_id = approval.org_id
                     AND actor_membership.user_id = actor.id
                    WHERE approval.id = p_approval_id
                      AND approval.org_id = p_org_id
                      AND approval.status::text = 'approved'
                      AND approval.decided_by IS NOT NULL
               )
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.approval_decider_is_active_founder(text, text)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.approval_decider_is_active_founder(text, text)
        FROM PUBLIC, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.approval_decider_is_active_founder(text, text)
        TO agency_os_app
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: removing the approval signer verification "
        "predicate would reintroduce an invalid founder-authorization path."
    )
