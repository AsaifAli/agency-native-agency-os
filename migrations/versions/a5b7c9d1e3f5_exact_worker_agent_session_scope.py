"""Bind worker agent-session access to the exact execution session.

Execution workers may create a session only for the machine identity assigned
to their live execution, and may read only the session referenced by that
execution. Workspace maintenance can inspect only expired sessions for
retention. Human and verified machine-identity access remain unchanged.
"""
from alembic import op


revision = "a5b7c9d1e3f5"
down_revision = "a4e6f8a0b2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    using = """
        CASE
            WHEN session_user = 'agency_os_worker' THEN
                (
                    EXISTS (
                        SELECT 1
                        FROM public.executions AS e
                        WHERE e.org_id = agent_sessions.org_id
                          AND e.workspace_id = agent_sessions.workspace_id
                          AND e.machine_session_id = agent_sessions.id
                          AND agency_os_private.worker_has_execution_context(
                                e.org_id, e.workspace_id, e.id
                          )
                    )
                    OR (
                        agency_os_private.worker_has_workspace_context(
                            agent_sessions.org_id, agent_sessions.workspace_id
                        )
                        AND agent_sessions.expires_at <= clock_timestamp()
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

    with_check = """
        CASE
            WHEN session_user = 'agency_os_worker' THEN
                (
                    EXISTS (
                        SELECT 1
                        FROM public.executions AS e
                        JOIN public.machine_identities AS mi
                          ON mi.org_id = e.org_id
                         AND mi.workspace_id = e.workspace_id
                         AND mi.subject_type = 'agent'
                         AND mi.subject_id = e.agent_id
                         AND mi.revoked_at IS NULL
                         AND mi.expires_at > clock_timestamp()
                        WHERE e.org_id = agent_sessions.org_id
                          AND e.workspace_id = agent_sessions.workspace_id
                          AND mi.id = agent_sessions.machine_identity_id
                          AND agency_os_private.worker_has_execution_context(
                                e.org_id, e.workspace_id, e.id
                          )
                    )
                    OR (
                        agency_os_private.worker_has_workspace_context(
                            agent_sessions.org_id, agent_sessions.workspace_id
                        )
                        AND agent_sessions.expires_at <= clock_timestamp()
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
        f"USING ({using}) WITH CHECK ({with_check})"
    )

    # This restrictive insert guard prevents a workspace maintenance lease or
    # another execution in the same workspace from creating a machine session.
    op.execute("DROP POLICY IF EXISTS worker_agent_session_insert_guard ON public.agent_sessions")
    op.execute("""
        CREATE POLICY worker_agent_session_insert_guard
        ON public.agent_sessions
        AS RESTRICTIVE
        FOR INSERT
        TO agency_os_worker
        WITH CHECK (
            EXISTS (
                SELECT 1
                FROM public.executions AS e
                JOIN public.machine_identities AS mi
                  ON mi.org_id = e.org_id
                 AND mi.workspace_id = e.workspace_id
                 AND mi.subject_type = 'agent'
                 AND mi.subject_id = e.agent_id
                 AND mi.revoked_at IS NULL
                 AND mi.expires_at > clock_timestamp()
                WHERE e.org_id = agent_sessions.org_id
                  AND e.workspace_id = agent_sessions.workspace_id
                  AND mi.id = agent_sessions.machine_identity_id
                  AND agency_os_private.worker_has_execution_context(
                        e.org_id, e.workspace_id, e.id
                  )
            )
        )
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring workspace-wide worker session "
        "visibility would expose sessions outside the active execution."
    )
