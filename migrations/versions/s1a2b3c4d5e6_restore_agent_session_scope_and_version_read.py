"""Restore exact machine-session RLS and worker AgentVersion read access.

The workspace-grant restoration accidentally replaced the machine identity
predicate on agent_sessions with workspace-only access and omitted the
maintenance capability branch. This forward migration restores identity-level
session visibility and the worker's bounded maintenance path. It also restores
the SELECT-only grant required by the worker execution runtime.
"""
from alembic import op

revision = "s1a2b3c4d5e6"
down_revision = "r3d7e9a1c5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # CASE makes the worker branch exclusive to the worker database login.
    # This avoids evaluating capability predicates in human/API requests and
    # keeps machine identity access bound to the authenticated identity ID.
    predicate = """
        CASE
            WHEN session_user = 'agency_os_worker' THEN
                (
                    agency_os_private.worker_has_execution_context(
                        org_id, workspace_id, NULL
                    )
                    OR agency_os_private.worker_has_workspace_context(
                        org_id, workspace_id
                    )
                )
            ELSE
                (
                    agency_os_private.user_has_workspace_access(
                        org_id, workspace_id,
                        nullif(current_setting('agency_os.user_id', true), '')
                    )
                    OR (
                        org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                        AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                        AND machine_identity_id = nullif(
                            current_setting('agency_os.machine_identity_lookup_id', true), ''
                        )
                    )
                )
        END
    """
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.agent_sessions")
    op.execute(
        "CREATE POLICY tenant_isolation ON public.agent_sessions "
        f"USING ({predicate}) WITH CHECK ({predicate})"
    )

    # Agent versions are immutable configuration snapshots. The worker may
    # read only the exact version attached to its leased execution through the
    # existing FORCE-RLS policy; it receives no write privilege.
    op.execute(
        "GRANT SELECT ON TABLE public.agent_versions TO agency_os_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring workspace-wide machine session "
        "visibility or removing worker runtime access would break isolation."
    )
