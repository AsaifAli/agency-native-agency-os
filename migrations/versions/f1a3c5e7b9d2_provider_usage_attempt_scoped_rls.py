"""Scope provider usage ledger access to execution and attempt capabilities.

Execution workers may read observations for their own execution and append only
for their exact attempt. Workspace maintenance retains read access for usage
reconciliation, but may append only reconciled Managed Agents session evidence
for eligible abandoned/failed attempts.
"""
from alembic import op


revision: str = "f1a3c5e7b9d2"
down_revision = "e7c9a1b3d5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.worker_has_attempt_context(
            target_org_id text,
            target_workspace_id text,
            target_execution_id text,
            target_attempt_id text
        )
        RETURNS boolean
        LANGUAGE sql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
            SELECT session_user = 'agency_os_worker'
               AND agency_os_private.worker_has_execution_context(
                    target_org_id, target_workspace_id, target_execution_id
               )
               AND EXISTS (
                    SELECT 1
                    FROM agency_os_private.worker_transaction_context AS ctx
                    WHERE ctx.backend_pid = pg_backend_pid()
                      AND ctx.transaction_id = txid_current()
                      AND ctx.execution_id = target_execution_id
                      AND ctx.attempt_id = target_attempt_id
               )
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.worker_has_attempt_context(text, text, text, text)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.worker_has_attempt_context(text, text, text, text)
        FROM PUBLIC
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.worker_has_attempt_context(text, text, text, text)
        TO agency_os_app, agency_os_worker
    """)

    op.execute("""
        ALTER POLICY tenant_isolation
        ON public.provider_usage_observations
        USING (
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
                    agency_os_private.worker_has_execution_context(
                        org_id, workspace_id, execution_id
                    )
                    OR agency_os_private.worker_has_workspace_context(
                        org_id, workspace_id
                    )
                )
            )
        )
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
                              AND e.status::text IN ('retry_wait', 'failed')
                              AND a.status::text IN ('abandoned', 'failed')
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
        "Refusing to restore workspace-wide execution-worker usage access; "
        "the prior policy allowed one execution lease to access another execution's evidence."
    )
