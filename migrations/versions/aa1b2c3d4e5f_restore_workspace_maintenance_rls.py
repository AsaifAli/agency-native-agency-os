"""Restore separately verified workspace-maintenance RLS access.

Execution capabilities remain restricted to one execution. The independent
workspace maintenance capability may inspect only rows belonging to its exact
organization/workspace, using the SECURITY DEFINER verifier installed by
e1f4a6b8c0d2. It cannot authorize org-level outbox rows or machine identities.
"""
from alembic import op


revision = "ab1c2d3e4f56"
down_revision = "c1d2e3f4a5b6"
branch_labels = None
depends_on = None


WORKSPACE_TABLES = (
    "agent_sessions", "agents", "approvals", "audit_events", "call_sessions",
    "call_transcripts", "client_onboardings", "clients",
    "communication_blocks", "communication_consents", "contact_activities",
    "contacts", "contract_records", "delegations", "evaluation_runs",
    "executions", "invoice_records", "lead_research_drafts", "lead_research_records",
    "leads", "machine_identities", "milestones",
    "onboarding_checklist_items", "opportunities", "operational_alerts", "orchestration_plan_drafts",
    "orchestration_plans", "outbound_message_events", "outbound_messages",
    "outbound_senders", "outbox_events", "outreach_drafts", "payment_receipts",
    "project_costs", "projects", "proposals", "retainer_service_periods",
    "scope_change_requests", "service_offerings", "service_playbooks", "tasks",
    "time_entries", "tool_invocations", "workforce_capabilities",
    "workforce_members", "workforce_positions", "workforce_units",
)


def worker_audit_event_predicate() -> str:
    return """(
        session_user = 'agency_os_worker'
        AND (
            (
                agency_os_private.worker_has_workspace_context(
                    audit_events.org_id, audit_events.workspace_id
                )
                AND (
                    (audit_events.resource_type = 'execution' AND EXISTS (
                        SELECT 1 FROM public.executions AS e
                        WHERE e.id = audit_events.resource_id
                          AND e.org_id = audit_events.org_id
                          AND e.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'execution_attempt' AND EXISTS (
                        SELECT 1
                        FROM public.execution_attempts AS a
                        JOIN public.executions AS e ON e.id = a.execution_id
                        WHERE a.id = audit_events.resource_id
                          AND e.org_id = audit_events.org_id
                          AND e.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'agent_session' AND EXISTS (
                        SELECT 1 FROM public.agent_sessions AS s
                        WHERE s.id = audit_events.resource_id
                          AND s.org_id = audit_events.org_id
                          AND s.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'tool_invocation' AND EXISTS (
                        SELECT 1 FROM public.tool_invocations AS ti
                        WHERE ti.id = audit_events.resource_id
                          AND ti.org_id = audit_events.org_id
                          AND ti.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'delegation' AND EXISTS (
                        SELECT 1 FROM public.delegations AS d
                        WHERE d.id = audit_events.resource_id
                          AND d.org_id = audit_events.org_id
                          AND d.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'orchestration_plan_draft' AND EXISTS (
                        SELECT 1 FROM public.orchestration_plan_drafts AS d
                        WHERE d.id = audit_events.resource_id
                          AND d.org_id = audit_events.org_id
                          AND d.workspace_id = audit_events.workspace_id
                    ))
                    OR (audit_events.resource_type = 'operational_alert' AND EXISTS (
                        SELECT 1 FROM public.operational_alerts AS a
                        WHERE a.id = audit_events.resource_id
                          AND a.org_id = audit_events.org_id
                          AND a.workspace_id = audit_events.workspace_id
                    ))
                )
            )
            OR EXISTS (
                SELECT 1
                FROM public.executions AS e
                WHERE e.org_id = audit_events.org_id
                  AND e.workspace_id = audit_events.workspace_id
                  AND agency_os_private.worker_has_execution_context(
                      e.org_id, e.workspace_id, e.id
                  )
                  AND (
                      (audit_events.resource_type = 'execution'
                       AND audit_events.resource_id = e.id)
                      OR (audit_events.resource_type = 'execution_attempt' AND EXISTS (
                          SELECT 1 FROM public.execution_attempts AS a
                          WHERE a.id = audit_events.resource_id
                            AND a.execution_id = e.id
                      ))
                      OR (audit_events.resource_type = 'agent_session'
                          AND audit_events.resource_id = e.machine_session_id)
                      OR (audit_events.resource_type = 'machine_identity' AND EXISTS (
                          SELECT 1 FROM public.machine_identities AS mi
                          WHERE mi.id = audit_events.resource_id
                            AND mi.org_id = e.org_id
                            AND mi.workspace_id = e.workspace_id
                            AND mi.subject_type = 'agent'
                            AND mi.subject_id = e.agent_id
                            AND mi.revoked_at IS NULL
                            AND mi.expires_at > clock_timestamp()
                      ))
                      OR (audit_events.resource_type = 'machine_identity' AND EXISTS (
                          SELECT 1 FROM public.agent_sessions AS s
                          WHERE s.id = e.machine_session_id
                            AND s.org_id = e.org_id
                            AND s.workspace_id = e.workspace_id
                            AND s.machine_identity_id = audit_events.resource_id
                      ))
                      OR (audit_events.resource_type = 'tool_invocation' AND EXISTS (
                          SELECT 1 FROM public.tool_invocations AS ti
                          WHERE ti.id = audit_events.resource_id
                            AND ti.session_id = e.machine_session_id
                      ))
                      OR (audit_events.resource_type = 'delegation' AND EXISTS (
                          SELECT 1 FROM public.delegations AS d
                          WHERE d.id = audit_events.resource_id
                            AND d.org_id = e.org_id
                            AND d.workspace_id = e.workspace_id
                            AND d.child_task_id = e.task_id
                      ))
                      OR (audit_events.resource_type = 'orchestration_plan_draft' AND EXISTS (
                          SELECT 1 FROM public.orchestration_plan_drafts AS d
                          WHERE d.id = audit_events.resource_id
                            AND d.org_id = e.org_id
                            AND d.workspace_id = e.workspace_id
                            AND d.execution_id = e.id
                      ))
                      OR (audit_events.resource_type = 'machine_session_credential'
                          AND agency_os_private.worker_has_mcp_credential_context(
                              e.org_id, e.workspace_id, audit_events.resource_id
                          ))
                      OR (audit_events.resource_type = 'lead_research_draft' AND EXISTS (
                          SELECT 1
                          FROM public.lead_research_drafts AS d
                          JOIN public.machine_identities AS mi
                            ON mi.id = d.machine_identity_id
                           AND mi.org_id = d.org_id
                           AND mi.workspace_id = d.workspace_id
                          WHERE d.id = audit_events.resource_id
                            AND d.org_id = e.org_id
                            AND d.workspace_id = e.workspace_id
                            AND d.status = 'pending_review'
                            AND d.promoted_lead_id IS NULL
                            AND mi.subject_type = 'agent'
                            AND mi.subject_id = e.agent_id
                            AND mi.revoked_at IS NULL
                            AND mi.expires_at > clock_timestamp()
                      ))
                  )
            )
        )
    )"""


def worker_workspace_predicate(table: str) -> str:
    if table == "machine_identities":
        # Keep the execution-only identity path from e8a1c3d5f7b9. A maintenance
        # lease never grants machine identity visibility.
        return """(
            session_user = 'agency_os_worker'
            AND subject_type = 'agent'
            AND revoked_at IS NULL
            AND expires_at > clock_timestamp()
            AND EXISTS (
                SELECT 1 FROM public.executions AS e
                WHERE e.org_id = machine_identities.org_id
                  AND e.workspace_id = machine_identities.workspace_id
                  AND e.agent_id = machine_identities.subject_id
                  AND agency_os_private.worker_has_execution_context(
                      e.org_id, e.workspace_id, e.id
                  )
                  AND (
                      e.machine_session_id IS NULL
                      OR EXISTS (
                          SELECT 1 FROM public.agent_sessions AS s
                          WHERE s.id = e.machine_session_id
                            AND s.org_id = machine_identities.org_id
                            AND s.workspace_id = machine_identities.workspace_id
                            AND s.machine_identity_id = machine_identities.id
                      )
                  )
            )
        )"""

    if table == "executions":
        return (
            "(session_user = 'agency_os_worker' AND ("
            "agency_os_private.worker_has_execution_context(org_id, workspace_id, id) "
            "OR agency_os_private.worker_has_workspace_context(org_id, workspace_id)))"
        )

    if table == "agents":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = agents.org_id
                      AND e.workspace_id = agents.workspace_id
                      AND e.agent_id = agents.id
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    agents.org_id, agents.workspace_id
                )
            )
        )"""

    if table == "tasks":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = tasks.org_id
                      AND e.workspace_id = tasks.workspace_id
                      AND e.task_id = tasks.id
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    tasks.org_id, tasks.workspace_id
                )
            )
        )"""

    if table == "agent_sessions":
        # Reads and updates are limited to the session linked to this execution.
        # INSERT gets an additional restrictive policy below because the link is
        # written immediately after the session row is created.
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = agent_sessions.org_id
                      AND e.workspace_id = agent_sessions.workspace_id
                      AND e.machine_session_id = agent_sessions.id
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    agent_sessions.org_id, agent_sessions.workspace_id
                )
            )
        )"""

    if table == "workforce_members":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = workforce_members.org_id
                      AND e.workspace_id = workforce_members.workspace_id
                      AND (
                          e.workforce_member_id = workforce_members.id
                          OR (
                              e.workforce_member_id IS NULL
                              AND e.agent_id = workforce_members.agent_id
                          )
                      )
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    workforce_members.org_id, workforce_members.workspace_id
                )
            )
        )"""

    if table == "workforce_capabilities":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = workforce_capabilities.org_id
                      AND e.workspace_id = workforce_capabilities.workspace_id
                      AND (
                          e.workforce_member_id = workforce_capabilities.member_id
                          OR (
                              e.workforce_member_id IS NULL
                              AND EXISTS (
                                  SELECT 1 FROM public.workforce_members AS wm
                                  WHERE wm.id = workforce_capabilities.member_id
                                    AND wm.org_id = e.org_id
                                    AND wm.workspace_id = e.workspace_id
                                    AND wm.agent_id = e.agent_id
                              )
                          )
                      )
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    workforce_capabilities.org_id, workforce_capabilities.workspace_id
                )
            )
        )"""

    if table == "delegations":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = delegations.org_id
                      AND e.workspace_id = delegations.workspace_id
                      AND e.task_id = delegations.child_task_id
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    delegations.org_id, delegations.workspace_id
                )
            )
        )"""

    if table == "orchestration_plan_drafts":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = orchestration_plan_drafts.org_id
                      AND e.workspace_id = orchestration_plan_drafts.workspace_id
                      AND e.id = orchestration_plan_drafts.execution_id
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    orchestration_plan_drafts.org_id,
                    orchestration_plan_drafts.workspace_id
                )
            )
        )"""

    if table == "lead_research_drafts":
        # A runtime may create/read only its own pending founder-review draft.
        # The draft is attributed to the active execution's agent identity.
        return """(
            session_user = 'agency_os_worker'
            AND status = 'pending_review'
            AND promoted_lead_id IS NULL
            AND EXISTS (
                SELECT 1
                FROM public.executions AS e
                JOIN public.machine_identities AS mi
                  ON mi.org_id = e.org_id
                 AND mi.workspace_id = e.workspace_id
                 AND mi.subject_type = 'agent'
                 AND mi.subject_id = e.agent_id
                WHERE e.org_id = lead_research_drafts.org_id
                  AND e.workspace_id = lead_research_drafts.workspace_id
                  AND mi.id = lead_research_drafts.machine_identity_id
                  AND mi.revoked_at IS NULL
                  AND mi.expires_at > clock_timestamp()
                  AND mi.scopes::jsonb @> '["tools:invoke", "tool:revenue.lead.research.capture"]'::jsonb
                  AND mi.allowed_data_classes::jsonb @> '["public"]'::jsonb
                  AND agency_os_private.worker_has_execution_context(
                      e.org_id, e.workspace_id, e.id
                  )
                  AND (
                      e.machine_session_id IS NULL
                      OR EXISTS (
                          SELECT 1 FROM public.agent_sessions AS s
                          WHERE s.id = e.machine_session_id
                            AND s.org_id = e.org_id
                            AND s.workspace_id = e.workspace_id
                            AND s.machine_identity_id = mi.id
                      )
                  )
            )
        )"""

    if table == "tool_invocations":
        return """(
            session_user = 'agency_os_worker'
            AND (
                EXISTS (
                    SELECT 1 FROM public.executions AS e
                    WHERE e.org_id = tool_invocations.org_id
                      AND e.workspace_id = tool_invocations.workspace_id
                      AND e.machine_session_id = tool_invocations.session_id
                      AND EXISTS (
                          SELECT 1 FROM public.machine_identities AS mi
                          WHERE mi.id = tool_invocations.machine_identity_id
                            AND mi.org_id = e.org_id
                            AND mi.workspace_id = e.workspace_id
                            AND mi.subject_type = 'agent'
                            AND mi.subject_id = e.agent_id
                            AND mi.revoked_at IS NULL
                            AND mi.expires_at > clock_timestamp()
                      )
                      AND agency_os_private.worker_has_execution_context(
                          e.org_id, e.workspace_id, e.id
                      )
                )
                OR agency_os_private.worker_has_workspace_context(
                    tool_invocations.org_id, tool_invocations.workspace_id
                )
            )
        )"""

    if table == "operational_alerts":
        # Alert reconciliation is a maintenance operation, never a runtime
        # execution capability.
        return (
            "(session_user = 'agency_os_worker' AND "
            "agency_os_private.worker_has_workspace_context(org_id, workspace_id))"
        )

    if table == "audit_events":
        # Workers may append only audit events attached to an authorized
        # execution resource or a bounded maintenance resource.
        return worker_audit_event_predicate()

    if table == "outbox_events":
        # Outbox dispatch is a workspace-maintenance operation, not a side
        # effect available to a worker holding only an execution lease.
        return (
            "(session_user = 'agency_os_worker' AND workspace_id IS NOT NULL "
            "AND agency_os_private.worker_has_workspace_context(org_id, workspace_id))"
        )

    # Fail closed for tables without an explicit execution or maintenance
    # resource binding. Workspace membership alone is never a worker grant.
    return "FALSE"



def worker_agent_session_check_predicate() -> str:
    return """(
        session_user = 'agency_os_worker'
        AND (
            agency_os_private.worker_has_workspace_context(
                agent_sessions.org_id, agent_sessions.workspace_id
            )
            OR EXISTS (
                SELECT 1
                FROM public.executions AS e
                JOIN public.machine_identities AS mi
                  ON mi.org_id = e.org_id
                 AND mi.workspace_id = e.workspace_id
                WHERE e.org_id = agent_sessions.org_id
                  AND e.workspace_id = agent_sessions.workspace_id
                  AND mi.id = agent_sessions.machine_identity_id
                  AND mi.subject_type = 'agent'
                  AND mi.subject_id = e.agent_id
                  AND mi.revoked_at IS NULL
                  AND mi.expires_at > clock_timestamp()
                  AND (
                      e.machine_session_id IS NULL
                      OR e.machine_session_id = agent_sessions.id
                      OR EXISTS (
                          SELECT 1 FROM public.agent_sessions AS previous
                          WHERE previous.id = e.machine_session_id
                            AND previous.org_id = e.org_id
                            AND previous.workspace_id = e.workspace_id
                            AND previous.machine_identity_id = mi.id
                            AND previous.status IN ('expired', 'cancelled', 'closed')
                      )
                  )
                  AND agency_os_private.worker_has_execution_context(
                      e.org_id, e.workspace_id, e.id
                  )
            )
        )
    )"""


def worker_agent_session_insert_predicate() -> str:
    return """(
        session_user = 'agency_os_worker'
        AND EXISTS (
            SELECT 1
            FROM public.executions AS e
            JOIN public.machine_identities AS mi
              ON mi.org_id = e.org_id
             AND mi.workspace_id = e.workspace_id
            WHERE e.org_id = agent_sessions.org_id
              AND e.workspace_id = agent_sessions.workspace_id
              AND mi.id = agent_sessions.machine_identity_id
              AND mi.subject_type = 'agent'
              AND mi.subject_id = e.agent_id
              AND mi.revoked_at IS NULL
              AND mi.expires_at > clock_timestamp()
              AND (
                  e.machine_session_id IS NULL
                  OR EXISTS (
                      SELECT 1 FROM public.agent_sessions AS previous
                      WHERE previous.id = e.machine_session_id
                        AND previous.org_id = e.org_id
                        AND previous.workspace_id = e.workspace_id
                        AND previous.machine_identity_id = mi.id
                        AND previous.status IN ('expired', 'cancelled', 'closed')
                  )
              )
              AND agency_os_private.worker_has_execution_context(
                  e.org_id, e.workspace_id, e.id
              )
        )
    )"""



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

    # Audit events for MCP credentials need an exact credential-to-session
    # check. The credential table is introduced on a sibling migration branch,
    # so defer its relation lookup until invocation while keeping the helper
    # itself available before the audit RLS policy is created.
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.worker_has_mcp_credential_context(
            target_org_id text,
            target_workspace_id text,
            target_credential_id text
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            allowed boolean := false;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR to_regclass('public.machine_session_credentials') IS NULL THEN
                RETURN false;
            END IF;

            EXECUTE $credential_query$
                SELECT EXISTS (
                    SELECT 1
                    FROM public.machine_session_credentials AS credential
                    JOIN public.agent_sessions AS agent_session
                      ON agent_session.id = credential.session_id
                     AND agent_session.org_id = credential.org_id
                     AND agent_session.workspace_id = credential.workspace_id
                     AND agent_session.machine_identity_id = credential.machine_identity_id
                    JOIN public.machine_identities AS machine_identity
                      ON machine_identity.id = credential.machine_identity_id
                     AND machine_identity.org_id = credential.org_id
                     AND machine_identity.workspace_id = credential.workspace_id
                    JOIN public.executions AS execution
                      ON execution.org_id = credential.org_id
                     AND execution.workspace_id = credential.workspace_id
                     AND execution.machine_session_id = credential.session_id
                     AND execution.agent_id = machine_identity.subject_id
                    WHERE credential.id = $1
                      AND credential.org_id = $2
                      AND credential.workspace_id = $3
                      AND machine_identity.subject_type = 'agent'
                      AND agency_os_private.worker_has_execution_context(
                          execution.org_id, execution.workspace_id, execution.id
                      )
                )
            $credential_query$
            INTO allowed
            USING target_credential_id, target_org_id, target_workspace_id;

            RETURN COALESCE(allowed, false);
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.worker_has_mcp_credential_context(text, text, text)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.worker_has_mcp_credential_context(text, text, text)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.worker_has_mcp_credential_context(text, text, text)
        TO agency_os_app, agency_os_worker
    """)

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
            # Initial bearer authentication sets only the lookup ID. Org and
            # workspace GUCs are populated only after the identity is verified.
            predicate = " OR ".join((
                "agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))",
                """(
                    session_user <> 'agency_os_worker'
                    AND id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')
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
                )""",
                worker_workspace_predicate(table),
            ))
        elif table == "agent_sessions":
            # Machine tokens can access only sessions belonging to the exact
            # identity authenticated for this transaction.
            predicate = " OR ".join((
                "agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))",
                "(session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '') "
                "AND machine_identity_id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), ''))",
                worker_workspace_predicate(table),
            ))
        elif table == "tool_invocations":
            # Tool invocation payloads/results are scoped through the exact
            # machine identity's session, not merely its workspace.
            predicate = " OR ".join((
                "agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))",
                """(
                    session_user <> 'agency_os_worker'
                    AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                    AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                    AND tool_invocations.machine_identity_id = nullif(
                        current_setting('agency_os.machine_identity_lookup_id', true), ''
                    )
                    AND EXISTS (
                        SELECT 1 FROM public.agent_sessions AS s
                        WHERE s.id = tool_invocations.session_id
                          AND s.org_id = tool_invocations.org_id
                          AND s.workspace_id = tool_invocations.workspace_id
                          AND s.machine_identity_id = nullif(
                              current_setting('agency_os.machine_identity_lookup_id', true), ''
                          )
                    )
                )""",
                worker_workspace_predicate(table),
            ))
        elif table == "lead_research_drafts":
            # Machine principals may only write a founder-review draft under
            # the exact bearer identity authenticated for this transaction.
            predicate = " OR ".join((
                "agency_os_private.user_has_workspace_access("
                "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))",
                "(session_user <> 'agency_os_worker' "
                "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '') "
                "AND machine_identity_id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '') "
                "AND status = 'pending_review' AND promoted_lead_id IS NULL "
                "AND EXISTS (SELECT 1 FROM public.machine_identities AS mi "
                "WHERE mi.id = lead_research_drafts.machine_identity_id "
                "AND mi.revoked_at IS NULL AND mi.expires_at > clock_timestamp() "
                "AND mi.scopes::jsonb @> '[\"tools:invoke\", \"tool:revenue.lead.research.capture\"]'::jsonb "
                "AND mi.allowed_data_classes::jsonb @> '[\"public\"]'::jsonb))",
                worker_workspace_predicate(table),
            ))
        check_predicate = predicate
        if table == "agent_sessions":
            # A new session is inserted before executions.machine_session_id is
            # updated. Its identity must still belong to the exact live execution.
            check_predicate = predicate.replace(
                worker_workspace_predicate(table),
                worker_agent_session_check_predicate(),
            )
        op.execute(
            f'CREATE POLICY tenant_isolation ON public."{table}" '
            f'USING ({predicate}) WITH CHECK ({check_predicate})'
        )

    # The registered workspace.knowledge.search adapter is read-only and
    # returns only approved, public, non-client knowledge. Enforce that
    # classification boundary in PostgreSQL, not only in tool code.
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.knowledge_items")
    knowledge_policy = """(
        (
            session_user <> 'agency_os_worker'
            AND (
                agency_os_private.user_has_workspace_access(
                    org_id, workspace_id,
                    nullif(current_setting('agency_os.user_id', true), '')
                )
                OR (
                    org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                    AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                    AND classification = 'public'
                    AND status = 'approved'
                    AND client_id IS NULL
                    AND EXISTS (
                        SELECT 1 FROM public.machine_identities AS mi
                        WHERE mi.id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')
                          AND mi.org_id = knowledge_items.org_id
                          AND mi.workspace_id = knowledge_items.workspace_id
                          AND mi.revoked_at IS NULL
                          AND mi.expires_at > clock_timestamp()
                          AND mi.scopes::jsonb @> '["tools:invoke", "tool:workspace.knowledge.search"]'::jsonb
                          AND mi.allowed_data_classes::jsonb @> '["public"]'::jsonb
                    )
                )
            )
        )
        OR (
            session_user = 'agency_os_worker'
            AND classification = 'public'
            AND status = 'approved'
            AND client_id IS NULL
            AND EXISTS (
                SELECT 1
                FROM public.executions AS e
                JOIN public.machine_identities AS mi
                  ON mi.org_id = e.org_id
                 AND mi.workspace_id = e.workspace_id
                 AND mi.subject_type = 'agent'
                 AND mi.subject_id = e.agent_id
                WHERE e.org_id = knowledge_items.org_id
                  AND e.workspace_id = knowledge_items.workspace_id
                  AND mi.revoked_at IS NULL
                  AND mi.expires_at > clock_timestamp()
                  AND mi.scopes::jsonb @> '["tools:invoke", "tool:workspace.knowledge.search"]'::jsonb
                  AND mi.allowed_data_classes::jsonb @> '["public"]'::jsonb
                  AND agency_os_private.worker_has_execution_context(
                      e.org_id, e.workspace_id, e.id
                  )
            )
        )
    )"""
    op.execute(
        "CREATE POLICY tenant_isolation ON public.knowledge_items "
        f"USING ({knowledge_policy}) WITH CHECK ({knowledge_policy})"
    )
    op.execute("GRANT SELECT ON public.knowledge_items TO agency_os_worker")
    op.execute(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.knowledge_items "
        "FROM agency_os_worker"
    )

    # Worker-authored lead research is an append-only founder-review draft.
    # The worker may not promote, approve, edit or delete it.
    op.execute(
        "REVOKE UPDATE, DELETE, TRUNCATE ON public.lead_research_drafts "
        "FROM agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT ON public.lead_research_drafts TO agency_os_worker"
    )

    op.execute("DROP POLICY IF EXISTS execution_attempt_tenant_isolation ON public.execution_attempts")
    attempts = execution_attempt_predicate()
    op.execute(
        "CREATE POLICY execution_attempt_tenant_isolation "
        f"ON public.execution_attempts USING ({attempts}) WITH CHECK ({attempts})"
    )

    # The worker creates a session inside an active execution. RLS binds the
    # INSERT to that execution's agent identity; no delete or broad session grant.
    op.execute(
        "GRANT INSERT ON TABLE public.agent_sessions TO agency_os_worker"
    )
    op.execute(
        "CREATE POLICY worker_agent_session_insert_guard "
        "ON public.agent_sessions AS RESTRICTIVE FOR INSERT "
        "WITH CHECK (session_user <> 'agency_os_worker' OR "
        f"{worker_agent_session_insert_predicate()})"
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
