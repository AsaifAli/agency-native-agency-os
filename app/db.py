import re

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings



def _make_engine(database_url: str):
    sqlite = database_url.startswith("sqlite")
    args = (
        {"check_same_thread": False, "timeout": settings.db_connect_timeout_seconds}
        if sqlite else {
            "connect_timeout": settings.db_connect_timeout_seconds,
            "options": f"-c statement_timeout={settings.db_statement_timeout_ms} -c lock_timeout={settings.db_lock_timeout_ms}",
        }
    )
    return create_engine(database_url, pool_pre_ping=True,
        pool_timeout=settings.db_pool_timeout_seconds, connect_args=args)


engine = _make_engine(settings.database_url)
worker_engine = _make_engine(settings.database_url)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
WorkerSessionLocal = sessionmaker(bind=worker_engine, autoflush=False, autocommit=False)

# Trusted administrative commands use this URL only when explicitly supplied.
import os
_admin_url = os.environ.get("MIGRATION_DATABASE_URL")
admin_engine = _make_engine(_admin_url) if _admin_url else engine
AdminSessionLocal = sessionmaker(bind=admin_engine, autoflush=False, autocommit=False)

_RLS_KEYS = ("user_id", "machine_org_id", "machine_workspace_id", "machine_identity_lookup_id", "browser_session_token_hash")


def _apply_rls_context(session: Session, transaction, connection) -> None:
    workspace_capability = session.info.get("agency_os_worker_workspace_capability")
    if workspace_capability is not None:
        if connection.dialect.name != "postgresql":
            raise RuntimeError("Worker workspace capabilities require PostgreSQL")
        accepted = connection.execute(
            text("""
                SELECT agency_os_private.establish_worker_workspace_context(
                    :token, :org_id, :workspace_id, :worker_id
                )
            """),
            {
                "token": workspace_capability.token,
                "org_id": workspace_capability.org_id,
                "workspace_id": workspace_capability.workspace_id,
                "worker_id": workspace_capability.worker_id,
            },
        ).scalar_one()
        if accepted is not True:
            raise PermissionError("Worker maintenance capability is expired, revoked, or invalid")
        return

    capability = session.info.get("agency_os_worker_capability")
    if capability is not None:
        if connection.dialect.name != "postgresql":
            raise RuntimeError("Worker execution capabilities require PostgreSQL")
        accepted = connection.execute(
            text("""
                SELECT agency_os_private.establish_worker_execution_context(
                    :token, :execution_id, :attempt_id, :worker_id,
                    :lease_generation
                )
            """),
            {
                "token": capability.token,
                "execution_id": capability.execution_id,
                "attempt_id": capability.attempt_id,
                "worker_id": capability.worker_id,
                "lease_generation": capability.lease_generation,
            },
        ).scalar_one()
        if accepted is not True:
            raise PermissionError("Worker execution capability is expired, revoked, or invalid")
        return

    context = session.info.get("agency_os_rls_context")
    if not context or connection.dialect.name != "postgresql":
        return
    for key in _RLS_KEYS:
        connection.execute(text("SELECT set_config(:name, :value, true)"),
            {"name": f"agency_os.{key}", "value": context[key]})


event.listen(Session, "after_begin", _apply_rls_context)


def set_rls_context(db: Session, *, user_id: str | None = None,
    machine_org_id: str | None = None, machine_workspace_id: str | None = None,
    machine_identity_lookup_id: str | None = None,
    browser_session_token_hash: str | None = None) -> None:
    """Set transaction-local tenant identity and reapply it after commits."""
    context = {
        "user_id": user_id or "", "machine_org_id": machine_org_id or "",
        "machine_workspace_id": machine_workspace_id or "",
        "machine_identity_lookup_id": machine_identity_lookup_id or "",
        "browser_session_token_hash": browser_session_token_hash or "",
    }
    db.info["agency_os_rls_context"] = context
    if db.get_bind().dialect.name == "postgresql":
        for key, value in context.items():
            db.execute(text("SELECT set_config(:name, :value, true)"),
                {"name": f"agency_os.{key}", "value": value})


# Keep this inventory aligned with the tenant RLS migrations. A startup check
# that samples only a few tables can silently miss a newly added unprotected
# tenant table, so API and worker processes verify the complete set.
REQUIRED_RLS_TABLES = frozenset({
    "agent_sessions", "agent_versions", "agents", "approvals", "artifacts", "audit_events",
    "call_sessions", "call_transcripts", "client_onboardings", "client_runtime_authorizations", "clients",
    "communication_blocks", "communication_consents", "council_participants", "council_sessions", "contact_activities",
    "contacts", "contract_records", "delegations", "evaluation_runs",
    "executions", "founder_authorities", "invoice_records",
    "lead_research_drafts", "lead_research_records", "leads",
    "machine_identities", "machine_session_credentials", "memberships", "milestones",
    "onboarding_checklist_items", "opportunities", "orchestration_plan_drafts",
    "orchestration_plan_delegations", "orchestration_plans", "outbound_message_events", "outbound_messages",
    "outbound_senders", "outbox_events", "operational_alerts", "outreach_drafts", "outcome_measurements", "payment_receipts",
    "project_costs", "project_outcomes", "projects", "proposals",
    "project_requirements", "project_requirement_revisions", "requirement_task_links",
    "requirement_qa_issue_links", "requirement_evaluation_links", "provider_usage_observations", "provider_child_executions", "provider_spend_policies", "provider_spend_accounts", "provider_spend_reservations", "provider_spend_ledger_entries", "qa_issues",
    "data_deletion_requests", "red_team_assessments", "red_team_scenario_attempts", "red_team_findings",
    "red_team_finding_remediations", "red_team_finding_verifications",
    "red_team_finding_risk_acceptances", "red_team_release_decisions", "red_team_evidence_objects", "red_team_evidence_orphan_candidates", "red_team_evidence_inventory_scans", "red_team_report_artifacts", "red_team_evidence_orphan_reviews", "support_cases", "support_case_messages", "retainer_service_periods",
    "scope_change_requests", "service_offerings", "service_playbooks", "tasks",
    "time_entries", "tool_invocations", "workforce_capabilities",
    "workforce_members", "workforce_positions", "workforce_units", "workspaces",
    "workspace_grants",
    "organizations", "browser_sessions", "execution_attempts",
    "knowledge_items", "business_drafts", "learning_candidates", "learning_outcomes", "skill_evolution_proposals", "lead_attribution_touchpoints", "lead_qualification_assessments", "lead_qualification_evidence",
})


def verify_postgres_role(
    database_engine, *, expected_bypassrls: bool, require_rls: bool,
    expected_role: str,
) -> None:
    """Fail closed unless the exact connection role and complete tenant RLS inventory are safe."""
    if not isinstance(expected_role, str) or not expected_role.strip():
        raise ValueError("expected_role must be a non-empty PostgreSQL role name")
    if database_engine.dialect.name != "postgresql":
        raise RuntimeError("Production database role verification requires PostgreSQL")
    with database_engine.connect() as connection:
        role = connection.execute(text("""
            SELECT session_user AS login_role, r.rolname AS role_name,
                r.rolsuper, r.rolbypassrls,
                r.rolcreatedb, r.rolcreaterole, r.rolreplication,
                EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relrowsecurity AND c.relowner=r.oid) owns_rls_tables
            FROM pg_roles r WHERE r.rolname=current_user
        """)).mappings().one_or_none()
        if (
            role is None
            or role["login_role"] != expected_role
            or role["role_name"] != expected_role
            or role["rolsuper"]
            or role["rolcreatedb"]
            or role["rolcreaterole"]
            or role["rolreplication"]
            or bool(role["rolbypassrls"]) != expected_bypassrls
            or role["owns_rls_tables"]
        ):
            if role is not None and (
                role["rolsuper"] or role["rolcreatedb"]
                or role["rolcreaterole"] or role["rolreplication"]
            ):
                raise RuntimeError(
                    f"PostgreSQL runtime role {expected_role} has privileged role attributes"
                )
            expected = "non-owner BYPASSRLS role" if expected_bypassrls else "non-owner NOBYPASSRLS role"
            raise RuntimeError(
                f"PostgreSQL connection must use the exact {expected_role} "
                f"({expected}) role"
            )

        # Role membership is transitive. A runtime login must not inherit
        # cluster-wide file/program access, broad data access, monitoring,
        # replication, or other elevated role attributes from another role.
        privileged_memberships = connection.execute(text("""
            WITH RECURSIVE role_memberships(role_oid) AS (
                SELECT oid FROM pg_roles WHERE rolname = current_user
                UNION
                SELECT membership.roleid
                FROM pg_auth_members AS membership
                JOIN role_memberships AS inherited
                  ON membership.member = inherited.role_oid
            )
            SELECT array_agg(granted_role.rolname::text ORDER BY granted_role.rolname)
            FROM role_memberships AS inherited
            JOIN pg_roles AS granted_role ON granted_role.oid = inherited.role_oid
            WHERE granted_role.rolname <> current_user
              AND (
                    granted_role.rolsuper
                 OR granted_role.rolcreatedb
                 OR granted_role.rolcreaterole
                 OR granted_role.rolreplication
                 OR granted_role.rolbypassrls
                 OR granted_role.rolname IN (
                    'pg_read_all_data',
                    'pg_write_all_data',
                    'pg_read_all_settings',
                    'pg_read_all_stats',
                    'pg_stat_scan_tables',
                    'pg_monitor',
                    'pg_read_server_files',
                    'pg_write_server_files',
                    'pg_execute_server_program',
                    'pg_signal_backend',
                    'pg_checkpoint',
                    'pg_use_reserved_connections',
                    'pg_create_subscription',
                    'pg_maintain'
                 )
              )
        """)).scalar_one_or_none()
        if privileged_memberships:
            raise RuntimeError(
                f"PostgreSQL runtime role {expected_role} has privileged role membership: "
                + ", ".join(privileged_memberships)
            )

        # Runtime identities need USAGE, never CREATE, in the application
        # schemas. The checkpoint schema is reserved for its isolated worker.
        # Check effective privileges so PUBLIC grants and inherited grants are
        # detected as well as direct role grants.
        schema_privileges = connection.execute(text("""
            SELECT
                pg_catalog.has_schema_privilege(
                    current_user, 'public', 'USAGE'
                ) AS public_usage,
                pg_catalog.has_schema_privilege(
                    current_user, 'public', 'CREATE'
                ) AS public_create,
                pg_catalog.has_schema_privilege(
                    current_user, 'agency_os_private', 'USAGE'
                ) AS private_usage,
                pg_catalog.has_schema_privilege(
                    current_user, 'agency_os_private', 'CREATE'
                ) AS private_create,
                pg_catalog.has_schema_privilege(
                    current_user, 'agency_os_checkpoint', 'USAGE'
                ) AS checkpoint_usage,
                pg_catalog.has_schema_privilege(
                    current_user, 'agency_os_checkpoint', 'CREATE'
                ) AS checkpoint_create,
                pg_catalog.has_database_privilege(
                    current_user, current_database(), 'CREATE'
                ) AS database_create
        """)).mappings().one()
        if (
            not schema_privileges["public_usage"]
            or schema_privileges["public_create"]
            or not schema_privileges["private_usage"]
            or schema_privileges["private_create"]
            or schema_privileges["checkpoint_usage"]
            or schema_privileges["checkpoint_create"]
            or schema_privileges["database_create"]
        ):
            raise RuntimeError(
                f"PostgreSQL runtime role {expected_role} schema privileges "
                "differ from the reviewed policy "
                "(requires public/private USAGE only; no schema or database CREATE; "
                "no checkpoint-schema access)"
            )

        if require_rls:
            private_table_access = connection.execute(text("""
                SELECT array_agg(
                    format('%I.%I', n.nspname, c.relname)
                    ORDER BY c.relname
                )
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'agency_os_private'
                  AND c.relkind IN ('r', 'p')
                  AND (
                        has_table_privilege(current_user, c.oid, 'SELECT')
                     OR has_table_privilege(current_user, c.oid, 'INSERT')
                     OR has_table_privilege(current_user, c.oid, 'UPDATE')
                     OR has_table_privilege(current_user, c.oid, 'DELETE')
                     OR has_table_privilege(current_user, c.oid, 'TRUNCATE')
                     OR has_table_privilege(current_user, c.oid, 'REFERENCES')
                     OR has_table_privilege(current_user, c.oid, 'TRIGGER')
                  )
            """)).scalar_one_or_none()
            if private_table_access:
                raise RuntimeError(
                    f"PostgreSQL runtime role {expected_role} has direct table "
                    "privileges in agency_os_private: "
                    + ", ".join(private_table_access)
                )

            required = sorted(REQUIRED_RLS_TABLES)
            truncate_tables = connection.execute(text("""
                SELECT array_agg(
                    format('%I.%I', n.nspname, c.relname)
                    ORDER BY n.nspname, c.relname
                )
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
                  AND c.relname = ANY(:required_tables)
                  AND has_table_privilege(current_user, c.oid, 'TRUNCATE')
            """), {"required_tables": required}).scalar_one_or_none()
            if truncate_tables:
                raise RuntimeError(
                    "PostgreSQL tenant RLS runtime role has forbidden TRUNCATE "
                    "privilege on tables: " + ", ".join(truncate_tables)
                )

            inventory = connection.execute(text("""
                SELECT
                    count(*) AS present_count,
                    count(*) FILTER (
                        WHERE c.relrowsecurity AND c.relforcerowsecurity
                    ) AS protected_count,
                    count(*) FILTER (
                        WHERE EXISTS (
                            SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                        )
                    ) AS policy_table_count
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
                  AND c.relname = ANY(:required_tables)
            """), {"required_tables": required}).mappings().one()
            expected_count = len(REQUIRED_RLS_TABLES)
            if (
                inventory["present_count"] != expected_count
                or inventory["protected_count"] != expected_count
                or inventory["policy_table_count"] != expected_count
            ):
                raise RuntimeError(
                    "PostgreSQL tenant RLS migration is missing or incomplete "
                    f"(expected {expected_count} protected tables with policies; "
                    f"found {inventory['present_count']} tables, "
                    f"{inventory['protected_count']} FORCE-RLS tables, "
                    f"{inventory['policy_table_count']} tables with policies)"
                )

            # pg_policies exposes the effective policy expressions and target
            # roles. A policy for an unrelated role does not govern this
            # connection; inherited role membership is evaluated by PostgreSQL.
            policies = connection.execute(text("""
                SELECT
                    p.tablename,
                    p.policyname,
                    p.permissive,
                    p.cmd,
                    p.qual,
                    p.with_check,
                    EXISTS (
                        SELECT 1
                        FROM unnest(p.roles) AS policy_roles(role_name)
                        WHERE policy_roles.role_name = 'public'::name
                           OR pg_has_role(
                                current_user,
                                policy_roles.role_name,
                                'USAGE'
                           )
                    ) AS applies_to_current_role
                FROM pg_policies AS p
                WHERE p.schemaname = 'public'
                  AND p.tablename = ANY(:required_tables)
            """), {"required_tables": required}).mappings().all()

            unbounded_policies = []
            for policy in policies:
                if (
                    not policy["applies_to_current_role"]
                    or str(policy["permissive"]).upper() != "PERMISSIVE"
                ):
                    continue

                command = str(policy["cmd"]).upper()
                if command in {"SELECT", "DELETE"}:
                    predicates = [("USING", policy["qual"])]
                elif command == "INSERT":
                    predicates = [("WITH CHECK", policy["with_check"])]
                elif command in {"UPDATE", "ALL"}:
                    effective_check = (
                        policy["with_check"]
                        if policy["with_check"] is not None
                        else policy["qual"]
                    )
                    predicates = [
                        ("USING", policy["qual"]),
                        ("WITH CHECK", effective_check),
                    ]
                else:
                    unbounded_policies.append(
                        f"{policy['tablename']}.{policy['policyname']} "
                        f"(unsupported command {command})"
                    )
                    continue

                for clause, predicate in predicates:
                    normalized = (
                        re.sub(r"[\s()]+", "", str(predicate)).lower()
                        if predicate is not None
                        else ""
                    )
                    if normalized in {"", "true", "true::boolean"}:
                        unbounded_policies.append(
                            f"{policy['tablename']}.{policy['policyname']} "
                            f"({clause} is unbounded)"
                        )

            if unbounded_policies:
                details = "; ".join(sorted(set(unbounded_policies))[:20])
                raise RuntimeError(
                    "PostgreSQL tenant RLS has unbounded permissive policies "
                    f"applicable to role {expected_role}: {details}"
                )


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def scoped_worker_capability_session_factory(capability, session_factory=WorkerSessionLocal):
    """Create transaction-scoped sessions authorized by one live execution lease."""
    required = (
        "token", "execution_id", "attempt_id", "worker_id", "lease_generation",
    )
    if any(not getattr(capability, name, None) for name in required):
        raise ValueError("A complete worker execution capability is required")

    def create_capability_session():
        db = session_factory()
        db.info["agency_os_worker_capability"] = capability
        return db

    return create_capability_session



def scoped_worker_workspace_session_factory(capability, session_factory=WorkerSessionLocal):
    """Create sessions authorized for one short-lived maintenance workspace lease."""
    required = ("token", "org_id", "workspace_id", "worker_id")
    if any(not getattr(capability, name, None) for name in required):
        raise ValueError("A complete worker workspace capability is required")

    def create_workspace_session():
        db = session_factory()
        db.info["agency_os_worker_workspace_capability"] = capability
        return db

    return create_workspace_session
