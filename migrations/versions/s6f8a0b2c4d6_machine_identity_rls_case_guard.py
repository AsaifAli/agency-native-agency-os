"""Separate worker and API machine-identity RLS branches.

The OR-based machine identity policy caused PostgreSQL to plan the worker
execution subquery while API requests were inserting agent sessions. The
worker branch can reach execution/session RLS and recurse. CASE makes the
database-login boundary explicit before evaluating either branch.
"""
from alembic import op

revision = "s6f8a0b2c4d6"
down_revision = "s5e7a9c1d3f6"
branch_labels = None
depends_on = None


POLICY = """
CASE
    WHEN session_user = 'agency_os_worker' THEN
        (
            subject_type = 'agent'
            AND revoked_at IS NULL
            AND expires_at > clock_timestamp()
            AND EXISTS (
                SELECT 1
                FROM public.executions AS e
                WHERE e.org_id = machine_identities.org_id
                  AND e.workspace_id = machine_identities.workspace_id
                  AND e.agent_id = machine_identities.subject_id
                  AND agency_os_private.worker_has_execution_context(
                        e.org_id, e.workspace_id, e.id
                  )
            )
        )
    ELSE
        (
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
            OR (
                id = nullif(
                    current_setting('agency_os.machine_identity_lookup_id', true), ''
                )
                AND revoked_at IS NULL
                AND expires_at > clock_timestamp()
                AND (
                    nullif(current_setting('agency_os.machine_org_id', true), '') IS NULL
                    OR org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                )
                AND (
                    nullif(current_setting('agency_os.machine_workspace_id', true), '') IS NULL
                    OR workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                )
            )
        )
END
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.machine_identities")
    op.execute(
        "CREATE POLICY tenant_isolation ON public.machine_identities "
        f"USING ({POLICY}) WITH CHECK ({POLICY})"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: reverting to OR-based machine identity RLS "
        "reintroduces recursive policy planning."
    )
