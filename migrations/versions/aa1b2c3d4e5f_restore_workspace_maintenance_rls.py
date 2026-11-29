"""Restore separately verified workspace-maintenance RLS access.

Execution capabilities remain restricted to one execution. The independent
workspace maintenance capability may inspect only rows belonging to its exact
organization/workspace, using the SECURITY DEFINER verifier installed by
e1f4a6b8c0d2. It cannot authorize org-level outbox rows or machine identities.
"""
from alembic import op


revision = "ab1c2d3e4f56"
down_revision = "z9d4f6a8b0c2"
branch_labels = None
depends_on = None


WORKSPACE_TABLES = (
    "agent_sessions", "agents", "approvals", "audit_events", "call_sessions",
    "call_transcripts", "client_onboardings", "clients",
    "communication_blocks", "communication_consents", "contact_activities",
    "contacts", "contract_records", "delegations", "evaluation_runs",
    "executions", "invoice_records", "lead_research_drafts", "lead_research_records",
    "leads", "machine_identities", "milestones",
    "onboarding_checklist_items", "opportunities", "orchestration_plan_drafts",
    "orchestration_plans", "outbound_message_events", "outbound_messages",
    "outbound_senders", "outbox_events", "outreach_drafts", "payment_receipts",
    "project_costs", "projects", "proposals", "retainer_service_periods",
    "scope_change_requests", "service_offerings", "service_playbooks", "tasks",
    "time_entries", "tool_invocations", "workforce_capabilities",
    "workforce_members", "workforce_positions", "workforce_units",
)


def worker_workspace_predicate(table: str) -> str:
    if table == "machine_identities":
        # Worker identity metadata remains unavailable through ordinary RLS.
        return "FALSE"
    non_null = "workspace_id IS NOT NULL AND " if table == "outbox_events" else ""
    if table == "executions":
        # Execution leases can see only their own execution row. The separate
        # maintenance capability can inspect all executions in its exact workspace.
        return (
            f"(session_user = 'agency_os_worker' AND {non_null}("
            "agency_os_private.worker_has_execution_context(org_id, workspace_id, id) "
            "OR agency_os_private.worker_has_workspace_context(org_id, workspace_id)))"
        )
    if table in ("tasks", "agents"):
        # A runtime lease may read only the task and agent attached to its
        # execution. Maintenance retains workspace-wide access through its
        # separately verified capability. The executions RLS policy itself
        # limits this correlated lookup to the active execution.
        resource_column = "task_id" if table == "tasks" else "agent_id"
        return (
            "(session_user = 'agency_os_worker' AND ("
            "EXISTS (SELECT 1 FROM public.executions AS e "
            f"WHERE e.org_id = {table}.org_id "
            f"AND e.workspace_id = {table}.workspace_id "
            f"AND e.{resource_column} = {table}.id "
            "AND agency_os_private.worker_has_execution_context("
            "e.org_id, e.workspace_id, e.id)) "
            "OR agency_os_private.worker_has_workspace_context("
            f"{table}.org_id, {table}.workspace_id)))"
        )
    return (
        f"(session_user = 'agency_os_worker' AND {non_null}("
        "agency_os_private.worker_has_execution_context(org_id, workspace_id, NULL) "
        "OR agency_os_private.worker_has_workspace_context(org_id, workspace_id)))"
    )


def workspace_select_predicate() -> str:
    user_id = "nullif(current_setting('agency_os.user_id', true), '')"
    machine_org_id = "nullif(current_setting('agency_os.machine_org_id', true), '')"
    machine_workspace_id = "nullif(current_setting('agency_os.machine_workspace_id', true), '')"
    return (
        "(agency_os_private.user_has_workspace_access(org_id, id, "
        f"{user_id}) "
        "OR (session_user <> 'agency_os_worker' "
        f"AND org_id = {machine_org_id} AND id = {machine_workspace_id}) "
        "OR (session_user = 'agency_os_worker' AND ("
        "agency_os_private.worker_has_execution_context(org_id, id, NULL) "
        "OR agency_os_private.worker_has_workspace_context(org_id, id))))"
    )


def execution_attempt_predicate() -> str:
    user_id = "nullif(current_setting('agency_os.user_id', true), '')"
    machine_org_id = "nullif(current_setting('agency_os.machine_org_id', true), '')"
    machine_workspace_id = "nullif(current_setting('agency_os.machine_workspace_id', true), '')"
    return f"""EXISTS (
        SELECT 1 FROM public.executions AS e
        WHERE e.id = execution_attempts.execution_id
          AND (
            agency_os_private.user_has_workspace_access(e.org_id, e.workspace_id, {user_id})
            OR (session_user <> 'agency_os_worker'
                AND e.org_id = {machine_org_id}
                AND e.workspace_id = {machine_workspace_id})
            OR (session_user = 'agency_os_worker' AND (
                agency_os_private.worker_has_execution_context(e.org_id, e.workspace_id, e.id)
                OR agency_os_private.worker_has_workspace_context(e.org_id, e.workspace_id)
            ))
          )
    )"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the workspace capability only alongside the existing execution
    # capability. The workspace verifier binds backend PID, transaction ID,
    # organization, workspace, worker ID, expiry and revocation state.
    for table in WORKSPACE_TABLES:
        op.execute(f'DROP POLICY IF EXISTS tenant_isolation ON public."{table}"')
        predicate = " OR ".join((
            "agency_os_private.user_has_workspace_access("
            "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))",
            (
                "(session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))"
            ),
            worker_workspace_predicate(table),
        ))
        if table in ("audit_events", "outbox_events"):
            human = (
                "(workspace_id IS NULL AND agency_os_private.user_has_org_access("
                "org_id, nullif(current_setting('agency_os.user_id', true), ''))) "
                "OR (workspace_id IS NOT NULL AND agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), '')))"
            )
            machine = (
                "(session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND (workspace_id IS NULL OR workspace_id = "
                "nullif(current_setting('agency_os.machine_workspace_id', true), '')))"
                if table == "outbox_events" else
                "(session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))"
            )
            predicate = " OR ".join((human, machine, worker_workspace_predicate(table)))
        elif table == "machine_identities":
            # Preserve the API's explicit identity lookup exception, without
            # granting workers general identity-table access.
            predicate = (
                "agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), '')) "
                "OR (session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND (workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '') "
                "OR id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')))"
            )
        op.execute(
            f'CREATE POLICY tenant_isolation ON public."{table}" '
            f'USING ({predicate}) WITH CHECK ({predicate})'
        )

    op.execute("DROP POLICY IF EXISTS execution_attempt_tenant_isolation ON public.execution_attempts")
    attempts = execution_attempt_predicate()
    op.execute(
        "CREATE POLICY execution_attempt_tenant_isolation "
        f"ON public.execution_attempts USING ({attempts}) WITH CHECK ({attempts})"
    )

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.workspaces")
    op.execute("DROP POLICY IF EXISTS workspace_select ON public.workspaces")
    op.execute(
        "CREATE POLICY workspace_select ON public.workspaces "
        f"FOR SELECT USING ({workspace_select_predicate()})"
    )

    # Organization metadata is visible to maintenance only when its exact
    # workspace capability resolves at least one workspace in that org.
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.organizations")
    org_predicate = """(
        agency_os_private.user_has_org_access(
            id, nullif(current_setting('agency_os.user_id', true), '')
        )
        OR (
            session_user <> 'agency_os_worker'
            AND id = nullif(current_setting('agency_os.machine_org_id', true), '')
        )
        OR (
            session_user = 'agency_os_worker'
            AND EXISTS (
                SELECT 1 FROM public.workspaces AS w
                WHERE w.org_id = organizations.id
                  AND (
                    agency_os_private.worker_has_execution_context(w.org_id, w.id, NULL)
                    OR agency_os_private.worker_has_workspace_context(w.org_id, w.id)
                  )
            )
        )
    )"""
    op.execute(
        "CREATE POLICY tenant_isolation ON public.organizations "
        f"USING ({org_predicate}) WITH CHECK ({org_predicate})"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: it would remove the verified workspace "
        "maintenance authorization required by the worker runtime"
    )
