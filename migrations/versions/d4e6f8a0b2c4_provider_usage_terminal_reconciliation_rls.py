"""Permit reconciliation of usage after terminal OS executions only.

A retry_wait execution may resume its existing Managed Agents session, so its
idle usage snapshot is provisional. Successful and finally failed executions
cannot be resumed by the worker and may have their final provider usage
reconciled by the workspace-maintenance capability.
"""
from alembic import op


revision = "d4e6f8a0b2c4"
down_revision = "c2d4e6f8a0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        ALTER POLICY tenant_isolation
        ON public.provider_usage_observations
        WITH CHECK (
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
            OR (
                session_user <> 'agency_os_worker'
                AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
            )
            OR (
                session_user = 'agency_os_worker'
                AND (
                    (
                        agency_os_private.worker_has_attempt_context(
                            org_id, workspace_id, execution_id, attempt_id
                        )
                        AND source IN ('runtime_result', 'failure_result')
                    )
                    OR (
                        agency_os_private.worker_has_workspace_context(
                            org_id, workspace_id
                        )
                        AND source = 'provider_session_reconciliation'
                        AND provider = 'claude_managed_agents'
                        AND EXISTS (
                            SELECT 1
                            FROM public.executions AS e
                            JOIN public.execution_attempts AS a
                              ON a.execution_id = e.id
                            WHERE e.id = provider_usage_observations.execution_id
                              AND e.org_id = provider_usage_observations.org_id
                              AND e.workspace_id = provider_usage_observations.workspace_id
                              AND a.id = provider_usage_observations.attempt_id
                              AND e.runtime = 'claude_managed_agents'
                              AND a.runtime = 'claude_managed_agents'
                              AND e.status::text IN ('succeeded', 'failed')
                              AND a.status::text IN ('succeeded', 'abandoned', 'failed')
                              AND a.external_run_id IS NOT NULL
                              AND provider_usage_observations.provider_session_id = a.external_run_id
                        )
                    )
                )
            )
        )
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring retry_wait reconciliation could "
        "settle a provider session before its retry has resumed and finished."
    )
