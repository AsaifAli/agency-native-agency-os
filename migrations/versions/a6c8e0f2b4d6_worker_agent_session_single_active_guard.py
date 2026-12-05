"""Fence worker session creation against duplicate active sessions.

A live execution may have one linked active machine session. It may create a
replacement only after the prior linked session is marked expired. The check
runs in a narrowly granted SECURITY DEFINER predicate so worker roles do not
receive direct reads of execution or machine-identity tables.
"""
from alembic import op


revision = "a6c8e0f2b4d6"
down_revision = "a5b7c9d1e3f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.worker_execution_can_create_agent_session(
            p_org_id text,
            p_workspace_id text,
            p_machine_identity_id text
        )
        RETURNS boolean
        LANGUAGE sql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
            SELECT
                session_user = 'agency_os_worker'
                AND EXISTS (
                    SELECT 1
                    FROM public.executions AS execution_row
                    JOIN public.machine_identities AS identity_row
                      ON identity_row.org_id = execution_row.org_id
                     AND identity_row.workspace_id = execution_row.workspace_id
                     AND identity_row.subject_type = 'agent'
                     AND identity_row.subject_id = execution_row.agent_id
                     AND identity_row.id = p_machine_identity_id
                     AND identity_row.revoked_at IS NULL
                     AND identity_row.expires_at > clock_timestamp()
                    LEFT JOIN public.agent_sessions AS previous_session
                      ON previous_session.id = execution_row.machine_session_id
                     AND previous_session.org_id = execution_row.org_id
                     AND previous_session.workspace_id = execution_row.workspace_id
                     AND previous_session.machine_identity_id = identity_row.id
                    WHERE execution_row.org_id = p_org_id
                      AND execution_row.workspace_id = p_workspace_id
                      AND agency_os_private.worker_has_execution_context(
                            execution_row.org_id,
                            execution_row.workspace_id,
                            execution_row.id
                      )
                      AND (
                          execution_row.machine_session_id IS NULL
                          OR previous_session.status = 'expired'
                      )
                )
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.worker_execution_can_create_agent_session(
            text, text, text
        ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.worker_execution_can_create_agent_session(text, text, text)
        FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.worker_execution_can_create_agent_session(text, text, text)
        TO agency_os_worker
    """)

    op.execute("DROP POLICY IF EXISTS worker_agent_session_insert_guard ON public.agent_sessions")
    op.execute("""
        CREATE POLICY worker_agent_session_insert_guard
        ON public.agent_sessions
        AS RESTRICTIVE
        FOR INSERT
        TO agency_os_worker
        WITH CHECK (
            agency_os_private.worker_execution_can_create_agent_session(
                org_id, workspace_id, machine_identity_id
            )
        )
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the active-session insert fence "
        "would permit multiple live machine sessions for one execution."
    )
