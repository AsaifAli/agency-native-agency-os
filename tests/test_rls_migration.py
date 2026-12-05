import importlib.util
from pathlib import Path

from app.db import Base
import app.models  # noqa: F401
import app.domain_models  # noqa: F401
import app.operations_models  # noqa: F401
import app.security_models  # noqa: F401
import app.telephony.models  # noqa: F401
import app.outreach.models  # noqa: F401
import app.workforce_models  # noqa: F401
import app.private_ops_models  # noqa: F401

PATH = Path(__file__).parents[1] / "migrations/versions/t0a1b2c3d4e5_postgresql_tenant_row_level_security.py"
SPEC = importlib.util.spec_from_file_location("tenant_rls_migration", PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


def test_rls_migration_covers_every_model_table_with_org_id():
    expected = {t.name: "workspace_id" in {c.name for c in t.columns}
        for t in Base.metadata.sorted_tables if "org_id" in {c.name for c in t.columns}}
    # workspace_grants is introduced by the follow-up authorization migration;
    # the original migration remains an immutable historical baseline.
    expected.pop("workspace_grants")
    expected.pop("artifacts", None)  # introduced by the additive artifact metadata migration
    expected.pop("agent_versions", None)  # introduced with its own scoped RLS policy
    # Outcome tables were introduced by a later additive migration; keep the
    # original tenant-RLS revision immutable.
    expected.pop("project_outcomes", None)
    expected.pop("outcome_measurements", None)
    expected.pop("qa_issues", None)
    expected.pop("support_cases", None)
    expected.pop("support_case_messages", None)
    expected.pop("lead_attribution_touchpoints", None)
    expected.pop("lead_qualification_assessments", None)
    expected.pop("lead_qualification_evidence", None)
    expected.pop("orchestration_plan_delegations", None)
    expected.pop("knowledge_items", None)
    expected.pop("business_drafts", None)
    expected.pop("learning_candidates", None)
    expected.pop("orchestration_plan_drafts", None)
    expected.pop("payment_receipts", None)
    expected.pop("learning_outcomes", None)
    expected.pop("skill_evolution_proposals", None)
    # Provider usage observations use a dedicated additive RLS migration.
    expected.pop("red_team_assessments", None)
    expected.pop("red_team_scenario_attempts", None)
    expected.pop("red_team_findings", None)
    expected.pop("red_team_finding_remediations", None)
    expected.pop("red_team_finding_verifications", None)
    expected.pop("red_team_finding_risk_acceptances", None)
    expected.pop("red_team_release_decisions", None)
    expected.pop("red_team_evidence_objects", None)  # dedicated evidence-index RLS migration
    expected.pop("red_team_evidence_orphan_candidates", None)  # dedicated orphan-candidate RLS migration
    expected.pop("red_team_evidence_inventory_scans", None)  # dedicated inventory-scan RLS migration
    expected.pop("red_team_report_artifacts", None)  # dedicated signed-report RLS migration
    expected.pop("red_team_evidence_orphan_reviews", None)  # dedicated founder-review RLS migration
    expected.pop("provider_usage_observations", None)
    # Child provider threads use their own additive FORCE-RLS migration.
    expected.pop("provider_child_executions", None)
    # Provider spend accounting has its own additive FORCE-RLS migration.
    expected.pop("provider_spend_policies", None)
    expected.pop("provider_spend_accounts", None)
    expected.pop("provider_spend_reservations", None)
    expected.pop("provider_spend_ledger_entries", None)
    # Operational alerts use their own additive workspace RLS migration.
    expected.pop("operational_alerts", None)
    # Session credentials are protected by a dedicated execution-bound insert policy
    # and a SECURITY DEFINER authentication function, not the general tenant policy.
    expected.pop("machine_session_credentials", None)
    # Orchestration plan links receive tenant scope in a later additive
    # migration; keep the original tenant-RLS revision immutable.
    expected.pop("orchestration_plan_delegations", None)
    # Requirement traceability was added by the later p3 migration, which has
    # its own FORCE-RLS policies; it is not part of the historical baseline.
    expected.pop("project_requirements", None)
    expected.pop("project_requirement_revisions", None)
    expected.pop("requirement_task_links", None)
    expected.pop("requirement_qa_issue_links", None)
    expected.pop("requirement_evaluation_links", None)
    expected.pop("client_runtime_authorizations", None)  # dedicated client-runtime RLS migration
    # Council tables use their own additive FORCE-RLS migration.
    expected.pop("council_sessions", None)
    expected.pop("council_participants", None)
    assert MIGRATION.ORG_TABLES == expected


def test_rls_migration_has_security_definer_membership_and_dedicated_roles():
    source = PATH.read_text()
    assert "SECURITY DEFINER" in source
    assert "agency_os_migrator" in source
    assert "agency_os_app" in source and "agency_os_worker" in source
    assert "REVOKE ALL ON FUNCTION" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "browser_session_isolation" in source
    assert "agency_os.browser_session_token_hash" in source


def test_machine_rls_context_is_workspace_scoped():
    source = PATH.read_text()
    assert "agency_os.machine_org_id" in source
    assert "agency_os.machine_workspace_id" in source
    assert "agency_os.machine_identity_lookup_id" in source
    assert "id = nullif(current_setting('agency_os.machine_workspace_id', true), '')" in source


def test_fresh_database_role_bootstrap_transfers_database_and_schema_ownership_safely():
    source = (PATH.parents[2] / "docker/postgres/01-roles.sh").read_text()
    assert "ALTER DATABASE agency_os OWNER TO agency_os_migrator" in source
    assert "ALTER SCHEMA public OWNER TO agency_os_migrator" in source
    assert "GRANT USAGE, CREATE ON SCHEMA public TO agency_os_migrator" in source
    # REASSIGN OWNED also processes shared/system-owned objects and breaks
    # initialization on a fresh PostgreSQL cluster; keep bootstrap narrowly scoped.
    assert "REASSIGN OWNED BY agency_os TO agency_os_migrator" not in source



def test_worker_followup_migration_removes_bypass_and_scopes_attempts():
    worker_migration = PATH.with_name(
        "u1b2c3d4e5f6_worker_nobypassrls_scope.py"
    ).read_text()
    role_bootstrap = (PATH.parents[2] / "docker/postgres/01-roles.sh").read_text()

    assert "worker_workspace_scopes" in worker_migration
    assert "SECURITY DEFINER" in worker_migration
    assert "execution_attempt_tenant_isolation" in worker_migration
    assert "session_user" in worker_migration and "agency_os_worker" in worker_migration
    assert "prune_expired_browser_sessions" in worker_migration
    assert "REVOKE ALL ON TABLE public.users" in worker_migration
    assert "REVOKE ALL ON TABLES FROM agency_os_worker" in worker_migration
    assert "REVOKE ALL ON SEQUENCES FROM agency_os_worker" in worker_migration
    assert "agency_os_worker" in role_bootstrap
    assert "ALTER ROLE agency_os_worker" in role_bootstrap
    assert "NOINHERIT NOBYPASSRLS;" in role_bootstrap
    assert "ALTER ROLE agency_os_migrator" in role_bootstrap
    assert "NOINHERIT BYPASSRLS;" in role_bootstrap


def test_requirement_traceability_migration_enforces_tenant_and_workspace_rls():
    path = PATH.with_name("p3a1b2c3d4e5_project_requirement_traceability.py")
    source = path.read_text()
    from app.db import REQUIRED_RLS_TABLES

    requirement_tables = {
        "project_requirements", "project_requirement_revisions",
        "learning_outcomes", "skill_evolution_proposals",
        "requirement_task_links", "requirement_qa_issue_links",
        "requirement_evaluation_links",
    }
    assert requirement_tables <= REQUIRED_RLS_TABLES
    for table in requirement_tables:
        assert f'"{table}"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_org_access" in source
    assert "agency_os.machine_org_id" in source
    assert "agency_os.machine_workspace_id" in source


def test_startup_rls_inventory_matches_all_migration_tables():
    from app.db import REQUIRED_RLS_TABLES

    expected = set(MIGRATION.ORG_TABLES) | {
        "organizations", "browser_sessions", "execution_attempts",
        "council_sessions", "council_participants",
        "project_outcomes", "outcome_measurements",
        "orchestration_plan_delegations", "knowledge_items", "business_drafts",
        "machine_session_credentials", "learning_candidates", "learning_outcomes", "skill_evolution_proposals", "artifacts", "agent_versions",
        "provider_usage_observations", "provider_child_executions",
        "provider_spend_policies", "provider_spend_accounts",
        "provider_spend_reservations", "provider_spend_ledger_entries", "operational_alerts", "qa_issues", "support_cases", "support_case_messages",
        "lead_attribution_touchpoints", "lead_qualification_assessments", "lead_qualification_evidence",
        "red_team_assessments", "red_team_scenario_attempts", "red_team_findings",
        "red_team_finding_remediations", "red_team_finding_verifications",
        "red_team_finding_risk_acceptances", "red_team_release_decisions",
        "red_team_evidence_objects",
        "red_team_evidence_orphan_candidates", "red_team_evidence_inventory_scans",
        "red_team_report_artifacts", "red_team_evidence_orphan_reviews",
        "project_requirements", "project_requirement_revisions",
        "requirement_task_links", "requirement_qa_issue_links",
        "requirement_evaluation_links",
    }
    assert REQUIRED_RLS_TABLES == expected | {"workspace_grants", "client_runtime_authorizations"}


def test_workspace_authorization_migration_uses_exact_grants_and_audited_functions():
    path = PATH.with_name("v2c4e6a8b0d2_human_workspace_authorization.py")
    source = path.read_text()
    assert "user_has_workspace_access" in source
    assert "workspace_grants" in source
    assert "revoked_at IS NULL" in source
    assert "grant_workspace_access" in source and "revoke_workspace_access" in source
    assert "workspace.access_granted" in source and "workspace.access_revoked" in source
    assert "agency_os.machine_workspace_id" in source
    assert "workspace_id IS NULL" in source
    assert "workspace_id IS NOT NULL" in source
    assert "agency_os_migrator" in source
    assert "REVOKE ALL ON FUNCTION" in source


def test_workspace_authorization_migration_covers_every_workspace_owned_table():
    path = PATH.with_name("v2c4e6a8b0d2_human_workspace_authorization.py")
    spec = importlib.util.spec_from_file_location("workspace_rls_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    expected = {
        table.name
        for table in Base.metadata.sorted_tables
        if {"org_id", "workspace_id"} <= {column.name for column in table.columns}
        and table.name != "workspace_grants"
    }
    expected.difference_update({
        "project_outcomes", "outcome_measurements",
        "orchestration_plan_delegations", "knowledge_items", "business_drafts",
        "machine_session_credentials", "learning_candidates", "artifacts", "agent_versions",
        "provider_usage_observations",
        "provider_spend_policies", "provider_spend_accounts",
        "provider_spend_reservations", "provider_spend_ledger_entries", "operational_alerts", "qa_issues", "support_cases", "support_case_messages",
        "lead_attribution_touchpoints", "lead_qualification_assessments", "lead_qualification_evidence",
        "red_team_assessments", "red_team_scenario_attempts", "red_team_findings",
        "red_team_finding_remediations", "red_team_finding_verifications",
        "red_team_finding_risk_acceptances", "red_team_release_decisions",
        "red_team_evidence_objects",
        "red_team_evidence_orphan_candidates", "red_team_evidence_inventory_scans",
        "red_team_report_artifacts", "red_team_evidence_orphan_reviews",
        "project_requirements", "project_requirement_revisions",
        "requirement_task_links", "requirement_qa_issue_links",
        "requirement_evaluation_links", "provider_child_executions",
    })
    expected.discard("client_runtime_authorizations")  # dedicated client-runtime RLS migration
    assert set(migration.WORKSPACE_TABLES) == expected


def test_only_explicit_org_level_tables_allow_null_workspace_rows():
    path = PATH.with_name("v2c4e6a8b0d2_human_workspace_authorization.py")
    spec = importlib.util.spec_from_file_location("workspace_rls_nullable_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    nullable = {
        table.name
        for table in Base.metadata.sorted_tables
        if "workspace_id" in table.c
        and table.c.workspace_id.nullable
        and table.name in migration.WORKSPACE_TABLES
    }
    assert nullable == set(migration.ORG_LEVEL_NULLABLE_WORKSPACE_TABLES)


def test_workspace_grant_migration_preserves_machine_scope_and_audits_backfill():
    path = PATH.with_name("v2c4e6a8b0d2_human_workspace_authorization.py")
    source = path.read_text()
    assert "JOIN public.memberships AS m ON m.org_id = w.org_id" in source
    assert "JOIN public.users AS u ON u.id = m.user_id" in source
    assert "WHERE u.active IS TRUE" in source
    assert "ON CONFLICT (org_id, workspace_id, user_id)" in source
    assert "GRANT EXECUTE ON FUNCTION" in source
    assert "TO agency_os_app, agency_os_worker" in source
    assert "agency_os.machine_identity_lookup_id" in source
    assert "workspace_id IS NULL" in source



def test_project_outcome_tables_are_added_to_current_rls_inventory():
    migration_path = PATH.with_name("ab2c3d4e5f6a_project_outcomes.py")
    source = migration_path.read_text()
    from app.db import REQUIRED_RLS_TABLES

    assert {"project_outcomes", "outcome_measurements"} <= REQUIRED_RLS_TABLES
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "outcome_measurements_append_only" in source
    assert "REVOKE UPDATE, DELETE" in source

def test_worker_global_workspace_enumerator_is_revoked_and_replaced_by_single_scope_claim():
    cutover = PATH.with_name(
        "a7c2e9f4b1d6_worker_rls_capability_cutover.py"
    ).read_text()
    maintenance = PATH.with_name(
        "e1f4a6b8c0d2_worker_workspace_maintenance_capabilities.py"
    ).read_text()
    return_type_fix = PATH.with_name(
        "f3b7d9e1a5c2_worker_maintenance_claim_return_type_fix.py"
    ).read_text()

    # The legacy SECURITY DEFINER inventory function may remain for historical
    # compatibility, but neither PUBLIC nor the worker role may execute it.
    assert "p.proname = 'worker_workspace_scopes'" in cutover
    assert "REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC, agency_os_worker" in cutover

    # Maintenance discovery is an atomic one-workspace claim with a short lease.
    assert "claim_worker_maintenance_scope" in maintenance
    assert "LIMIT 1" in maintenance
    assert "FOR UPDATE OF w SKIP LOCKED" in maintenance
    assert "p_lease_seconds NOT BETWEEN 15 AND 300" in maintenance
    assert "establish_worker_workspace_context" in maintenance
    assert "release_worker_maintenance_scope" in maintenance
    assert "GRANT EXECUTE ON FUNCTION agency_os_private.{signature} TO agency_os_worker" in maintenance

    # CREATE OR REPLACE must preserve the function ACL established by the
    # maintenance migration; this follow-up only corrects result casts.
    assert "CREATE OR REPLACE FUNCTION agency_os_private.claim_worker_maintenance_scope" in return_type_fix
    assert "GRANT EXECUTE" not in return_type_fix


def test_public_schema_cannot_be_used_for_object_injection_by_runtime_roles():
    migration = (PATH.parent / "d6f8a0b2c4e6_public_schema_runtime_lockdown.py").read_text()
    bootstrap = (PATH.parents[2] / "docker/postgres/01-roles.sh").read_text()

    assert "REVOKE CREATE ON SCHEMA public " in migration
    assert "FROM PUBLIC, agency_os_app, agency_os_worker" in migration
    assert "GRANT USAGE ON SCHEMA public TO agency_os_app, agency_os_worker" in migration
    assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC, agency_os_app, agency_os_worker" in bootstrap


def test_worker_machine_identity_rls_is_execution_scoped_not_disabled():
    migration = PATH.with_name("e8a1c3d5f7b9_worker_execution_machine_identity_scope.py").read_text()
    assert "worker_has_execution_context" in migration
    assert "machine_identities.subject_id" in migration
    assert "e.agent_id" in migration
    assert "revoked_at IS NULL" in migration
    assert "expires_at > clock_timestamp()" in migration
    assert "e.machine_session_id" in migration
    assert "agency_os.machine_identity_lookup_id" in migration
    assert "CREATE POLICY tenant_isolation ON public.machine_identities" in migration


def test_private_operations_migration_enforces_workspace_rls_and_denies_worker_role():
    path = PATH.with_name("a7b2c9d4e1f6_private_operations_knowledge.py")
    source = path.read_text()
    assert '"knowledge_items"' in source and '"business_drafts"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "TO agency_os_app" in source
    assert "REVOKE ALL ON public." in source and "FROM agency_os_worker" in source


def test_learning_candidate_migration_is_workspace_rls_protected_and_worker_denied():
    path = PATH.with_name("a1b2c3d4e5f6_workspace_learning_candidates.py")
    source = path.read_text()
    assert 'revision = "b1c2d3e4f5a6"' in source
    assert 'down_revision = "b7d4c9a2e6f1"' in source
    assert '"learning_candidates"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "REVOKE ALL ON public.learning_candidates FROM agency_os_worker" in source


def test_ci_runs_human_rls_tests_with_a_dedicated_least_privilege_app_login():
    root = PATH.parents[2]
    test_roles = (root / "docker/postgres/test-init.sql").read_text()
    workflow = (root / ".github/workflows/ci.yml").read_text()

    # The test login inherits only the app role's grants; it remains a distinct
    # NOBYPASSRLS login so verify_postgres_role checks the actual session role.
    assert "GRANT agency_os_app TO agency_os_test_app WITH INHERIT TRUE" in test_roles
    assert "ALTER ROLE agency_os_test_app INHERIT" in test_roles
    assert "NOBYPASSRLS" in test_roles

    assert "AGENCY_OS_TEST_RLS_DATABASE_URL:" in workflow
    assert "agency_os_test_app:local-only-test-app-password" in workflow
    assert "AGENCY_OS_TEST_MIGRATOR_DATABASE_URL:" in workflow


def test_agent_session_credential_migration_is_execution_bound_and_private():
    source = (PATH.parent / "r4b8d2f6a103_mcp_session_credentials.py").read_text().lower()

    assert "machine_session_credentials" in source
    assert "enable row level security" in source
    assert "force row level security" in source
    assert "worker_has_execution_context" in source
    assert "worker_mcp_credential_insert" in source
    assert "authenticate_mcp_session_credential" in source
    assert "is_mcp_session_credential_active" in source
    assert "load_mcp_provider_credential" in source
    assert "attach_mcp_provider_credential" in source
    assert "revoke_mcp_session_credential" in source
    assert "mark_mcp_provider_credential_archived" in source
    assert "revoke all on public.machine_session_credentials" in source
    assert "agency_os_app" in source
    assert "agency_os_worker" in source



def test_mcp_session_credential_migration_is_execution_bound_and_hash_only():
    source = (PATH.parent / "r4b8d2f6a103_mcp_session_credentials.py").read_text()
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "worker_mcp_credential_insert" in source
    assert "worker_has_execution_context" in source
    assert "e.machine_session_id" in source
    assert "e.agent_id" in source
    assert "REVOKE ALL ON public.machine_session_credentials" in source
    assert "GRANT INSERT ON public.machine_session_credentials TO agency_os_worker" in source
    assert "SECURITY DEFINER" in source
    assert "authenticate_mcp_session_credential" in source
    assert "is_mcp_session_credential_active" in source
    assert "GRANT EXECUTE" in source
    assert "agency_os_migrator" in source


def test_mcp_session_credentials_are_in_the_runtime_rls_inventory():
    from app.db import REQUIRED_RLS_TABLES
    assert "machine_session_credentials" in REQUIRED_RLS_TABLES


def test_mcp_vault_capacity_migration_is_bounded_and_fails_closed_on_ambiguous_create():
    source = (PATH.parent / "a8c4e6f2b913_mcp_vault_capacity.py").read_text()

    assert "reserve_mcp_vault_credential_slot" in source
    assert "pg_advisory_xact_lock(hashtextextended(p_vault_id, 0))" in source
    assert "least(coalesce(p_max_active_credentials, 16), 20)" in source
    assert "'not_created', 'active', 'delete_pending'" in source
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source
    assert "'MCP_VAULT_CREATE_AMBIGUOUS', 'MCP_ORPHANED_CREDENTIAL'" in source


def test_security_definer_access_predicates_bind_actor_to_transaction_identity():
    source = (Path(__file__).parents[1] / "migrations/versions/d4e5f6a7b8c9_bind_rls_access_predicates.py").read_text()
    assert source.count("actor_user_id = nullif(current_setting('agency_os.user_id', true), '')") >= 2
    assert source.count("SECURITY DEFINER") >= 2
    assert source.count("OWNER TO agency_os_migrator") >= 2


def test_every_security_definer_migration_function_is_private_and_pins_search_path():
    import re

    migration_dir = Path(__file__).parents[1] / "migrations" / "versions"
    checked = 0
    for path in migration_dir.glob("*.py"):
        source = path.read_text()
        for match in re.finditer(r"CREATE(?: OR REPLACE)? FUNCTION\s+([\w.]+)\s*\(", source, re.IGNORECASE):
            tail = source[match.start():]
            end = tail.find("$function$")
            if end < 0:
                continue
            definition = tail[:end + len("$function$")]
            if not re.search(r"\bSECURITY\s+DEFINER\b", definition, re.IGNORECASE):
                continue
            checked += 1
            assert match.group(1).startswith(("agency_os_private.", "agency_os_checkpoint.")), path.name
            assert re.search(r"SET\s+search_path\s*=\s*pg_catalog(?:\s*,|\s*$)", definition, re.IGNORECASE), path.name
    assert checked >= 30


def test_machine_identity_and_session_rls_are_bound_to_the_authenticated_identity():
    source = (Path(__file__).parents[1] / "migrations/versions/e5f6a7b8c9d0_machine_identity_session_rls.py").read_text()
    assert "id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')" in source
    assert "machine_identity_id = nullif(" in source
    assert "current_setting('agency_os.machine_identity_lookup_id', true)" in source
    assert "worker_has_execution_context" in source
    assert "user_has_workspace_access" in source


def test_artifact_metadata_migration_enforces_workspace_rls_and_has_no_upload_surface():
    path = PATH.with_name("f0a1b2c3d4e5_artifact_metadata.py")
    source = path.read_text()
    assert 'revision = "f0a1b2c3d4e5"' in source
    assert 'down_revision = "e5f6a7b8c9d0"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "agency_os.machine_workspace_id" in source
    assert "artifact_tenant_isolation" in source
    assert "ck_artifacts_available_requires_clean_scan" in source
    assert "TO agency_os_app, agency_os_worker" not in source
    assert "UploadFile" not in source and "presigned" not in source.lower()


def test_qa_issue_additive_migration_enforces_workspace_rls_and_lifecycle_guard():
    path = PATH.with_name("d1e3f5a7b9c2_qa_issue_lifecycle.py")
    source = path.read_text()
    from app.db import REQUIRED_RLS_TABLES

    assert "qa_issues" in REQUIRED_RLS_TABLES
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "enforce_qa_issue_transition" in source
    assert "passing task-linked post-fix evaluation" in source
    assert "REVOKE ALL ON TABLE public.qa_issues FROM agency_os_worker" in source


def test_support_case_additive_migration_enforces_workspace_rls_and_restricted_writes():
    path = PATH.with_name("f2a8c6d9e410_support_case_lifecycle.py")
    source = path.read_text()
    from app.db import REQUIRED_RLS_TABLES

    assert {"support_cases", "support_case_messages"} <= REQUIRED_RLS_TABLES
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "FROM agency_os_worker" in source
    assert 'for table in ("support_cases", "support_case_messages")' in source
    assert "REVOKE UPDATE, DELETE ON TABLE public.support_case_messages FROM agency_os_app" in source
    assert "enforce_support_case_transition" in source


def test_revenue_qualification_and_attribution_migration_is_workspace_scoped_and_append_only():
    path = PATH.with_name("z7a1c9e3f5b2_revenue_qualification_attribution.py")
    source = path.read_text()
    from app.db import REQUIRED_RLS_TABLES

    assert {"lead_attribution_touchpoints", "lead_qualification_assessments", "lead_qualification_evidence"} <= REQUIRED_RLS_TABLES
    assert "tables = (\"lead_attribution_touchpoints\", \"lead_qualification_assessments\", \"lead_qualification_evidence\")" in source
    assert "for table in tables:" in source
    assert source.count("ENABLE ROW LEVEL SECURITY") == 1
    assert source.count("FORCE ROW LEVEL SECURITY") == 1
    assert source.count("user_has_workspace_access") == 2
    assert "lead_attribution_append_only" in source
    assert "lead_qualification_decision_guard" in source
    assert "lead_qualification_evidence_append_only" in source
    assert "founder_authorities" in source
    assert "uq_lead_research_scope_lead_id" in source
    assert "fk_lead_qualification_evidence_research_scope" in source


def test_artifact_machine_rls_excludes_worker_and_explicitly_revokes_worker_table_access():
    path = PATH.with_name("f4c0e2a6b8d1_artifact_worker_access_guard.py")
    source = path.read_text()
    original = PATH.with_name("f0a1b2c3d4e5_artifact_metadata.py").read_text()
    assert "agency_os_private.user_has_workspace_access" in original
    assert "agency_os_private.user_has_workspace_access" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "REVOKE ALL ON TABLE public.artifacts FROM PUBLIC, agency_os_worker" in source
    assert "FORCE ROW LEVEL SECURITY" in source


def test_onboarding_workspace_integrity_migration_preflights_and_adds_composite_foreign_keys():
    source = (PATH.parent / "a6b8c0d2e4f6_onboarding_workspace_integrity.py").read_text()
    assert 'down_revision = "f4c0e2a6b8d1"' in source
    assert "uq_client_onboardings_scope_id" in source
    assert "fk_onboardings_client_scope" in source
    assert "fk_onboardings_contract_client_scope" in source
    assert "fk_contract_records_client_scope" in source
    assert "uq_contract_records_scope_client" in source
    assert "fk_onboardings_project_scope" in source
    assert "fk_onboardings_approval_scope" in source
    assert "uq_onboarding_checklist_scope_id" in source
    assert "fk_onboarding_checklist_parent_scope" in source
    assert "RAISE EXCEPTION" in source


def test_support_invoice_client_integrity_migration_preflights_and_adds_composite_fks():
    source = (PATH.parent / "a7c9e1b3d5f7_support_invoice_client_integrity.py").read_text()
    assert 'down_revision = "a6b8c0d2e4f6"' in source
    assert "uq_projects_scope_client" in source
    assert "fk_support_cases_contract_client_scope" in source
    assert "fk_support_cases_project_client_scope" in source
    assert "fk_invoice_records_contract_client_scope" in source
    assert "fk_invoice_records_project_client_scope" in source
    assert "fk_onboardings_project_client_scope" in source
    assert "RAISE EXCEPTION" in source


def test_support_case_escalation_migration_restricts_and_guards_escalation_writes():
    source = (PATH.parent / "f3b9d1e7a205_support_case_escalation.py").read_text()
    assert 'down_revision = "f2a8c6d9e410"' in source
    assert "escalation_level" in source
    assert "escalation_reason" in source
    assert "escalated_at" in source
    assert "escalated_by_user_id" in source
    assert "GRANT UPDATE (" in source and "escalated_by_user_id" in source
    assert "enforce_support_case_escalation" in source
    assert "support_case_escalation_guard" in source
    assert "REVOKE ALL ON FUNCTION" in source
    assert "agency_os_worker" in source


def test_support_and_invoice_bind_contract_and_project_to_the_same_client():
    support = Base.metadata.tables["support_cases"]
    invoices = Base.metadata.tables["invoice_records"]
    projects = Base.metadata.tables["projects"]
    support_fks = {fk.name for fk in support.foreign_key_constraints}
    invoice_fks = {fk.name for fk in invoices.foreign_key_constraints}
    project_uniques = {c.name for c in projects.constraints if c.__class__.__name__ == "UniqueConstraint"}
    assert "fk_support_cases_contract_client_scope" in support_fks
    assert "fk_support_cases_project_client_scope" in support_fks
    assert "fk_invoice_records_contract_client_scope" in invoice_fks
    assert "fk_invoice_records_project_client_scope" in invoice_fks
    onboarding = Base.metadata.tables["client_onboardings"]
    assert "fk_onboardings_project_client_scope" in {fk.name for fk in onboarding.foreign_key_constraints}
    assert "uq_projects_scope_client" in project_uniques


def test_lead_qualification_evidence_is_relational_and_same_lead_scoped():
    from app.db import REQUIRED_RLS_TABLES
    research = Base.metadata.tables["lead_research_records"]
    assessment = Base.metadata.tables["lead_qualification_assessments"]
    evidence = Base.metadata.tables["lead_qualification_evidence"]
    research_constraints = {c.name for c in research.constraints}
    assessment_constraints = {c.name for c in assessment.constraints}
    evidence_constraints = {c.name for c in evidence.constraints}
    assert "uq_lead_research_scope_lead_id" in research_constraints
    assert "fk_lead_research_lead_scope" in research_constraints
    assert "uq_lead_qualification_scope_lead_id" in assessment_constraints
    assert "fk_lead_qualification_evidence_assessment_scope" in evidence_constraints
    assert "fk_lead_qualification_evidence_research_scope" in evidence_constraints
    assert "uq_lead_qualification_evidence_position" in evidence_constraints
    assert "lead_qualification_evidence" in REQUIRED_RLS_TABLES
    source = (PATH.parent / "z7a1c9e3f5b2_revenue_qualification_attribution.py").read_text()
    assert "lead_qualification_evidence" in source
    assert "lead_research_records_append_only" in source
    assert "lead_qualification_evidence_append_only" in source
    assert "Unsafe downgrade refused" in source



def test_forward_migration_restores_exact_agent_session_scope_and_worker_version_read():
    path = PATH.with_name(
        "s1a2b3c4d5e6_restore_agent_session_scope_and_version_read.py"
    )
    source = path.read_text()
    assert 'down_revision = "r3d7e9a1c5f2"' in source
    assert "machine_identity_id = nullif(" in source
    assert "current_setting('agency_os.machine_identity_lookup_id', true)" in source
    assert "worker_has_workspace_context" in source
    assert "worker_has_execution_context" in source
    assert "GRANT SELECT ON TABLE public.agent_versions TO agency_os_worker" in source
    assert "GRANT INSERT" not in source
    assert "GRANT UPDATE" not in source
    assert "GRANT DELETE" not in source

def test_forward_migration_restores_only_required_worker_runtime_reads():
    path = PATH.with_name(
        "s4e6f8a0b2c4_restore_worker_runtime_read_grants.py"
    )
    source = path.read_text()

    assert 'down_revision = "s1a2b3c4d5e6"' in source
    assert "GRANT SELECT ON TABLE public.operational_alerts " in source
    assert "TO agency_os_worker" in source
    assert "GRANT SELECT, INSERT ON TABLE public.provider_usage_observations " in source
    assert "TO agency_os_worker" in source
    assert "GRANT UPDATE" not in source
    assert "GRANT DELETE" not in source
    assert "REVOKE SELECT, INSERT ON TABLE public.provider_usage_observations" in source

def test_machine_identity_policy_separates_worker_branch_with_case():
    path = PATH.with_name(
        "s6f8a0b2c4d6_machine_identity_rls_case_guard.py"
    )
    source = path.read_text()

    assert 'down_revision = "s5e7a9c1d3f6"' in source
    assert "CASE" in source
    assert "WHEN session_user = 'agency_os_worker' THEN" in source
    assert "worker_has_execution_context" in source
    assert "machine_identity_lookup_id" in source
    assert "CREATE POLICY tenant_isolation ON public.machine_identities" in source

def test_founder_authority_records_have_no_direct_runtime_table_grants():
    path = PATH.with_name(
        "s7a9c1d3f5b7_revoke_direct_founder_authority_access.py"
    )
    source = path.read_text()

    assert 'down_revision = "s6f8a0b2c4d6"' in source
    assert "REVOKE ALL PRIVILEGES ON TABLE public.founder_authorities " in source
    assert "FROM PUBLIC, agency_os_app, agency_os_worker" in source
    assert "GRANT " not in source



def test_founder_authority_migration_replaces_direct_policy_reads_with_definer_function():
    path = PATH.with_name(
        "s8b0d2f4a6c8_founder_authority_definer_lookup.py"
    )
    source = path.read_text()

    assert 'down_revision = "s7a9c1d3f5b7"' in source
    assert "CREATE OR REPLACE FUNCTION agency_os_private.user_has_founder_authority" in source
    assert "SECURITY DEFINER" in source
    assert "SET search_path = pg_catalog, public" in source
    assert "ALTER FUNCTION agency_os_private.user_has_founder_authority(text, text)" in source
    assert "REVOKE ALL ON FUNCTION " in source
    assert "agency_os_private.user_has_founder_authority(text, text) FROM PUBLIC" in source
    assert "GRANT EXECUTE ON FUNCTION " in source
    assert "agency_os_private.user_has_founder_authority(text, text) TO agency_os_app" in source
    assert "DROP POLICY IF EXISTS workspace_update ON public.workspaces" in source
    assert "DROP POLICY IF EXISTS workspace_delete ON public.workspaces" in source
    function_start = source.index(
        "CREATE OR REPLACE FUNCTION agency_os_private.user_has_founder_authority"
    )
    function_open = source.index("$function$", function_start)
    function_end = source.index(
        "$function$", function_open + len("$function$")
    ) + len("$function$")
    definer_function = source[function_start:function_end]
    policy_definitions = source[function_end:]
    assert "public.founder_authorities" in definer_function
    assert "public.founder_authorities" not in policy_definitions
    assert "agency_os_private.user_has_founder_authority" in policy_definitions
    assert "DROP POLICY IF EXISTS workspace_update ON public.workspaces" in source
    assert "DROP POLICY IF EXISTS workspace_delete ON public.workspaces" in source
    assert "CREATE POLICY workspace_update ON public.workspaces" in source
    assert "CREATE POLICY workspace_delete ON public.workspaces" in source
    assert "agency_os_private.user_has_founder_authority" in source
    assert "Unsafe downgrade refused" in source


def test_application_founder_authorization_uses_definer_lookup_not_table_model():
    source = (Path(__file__).parents[1] / "app" / "auth.py").read_text()
    function_body = source.split("def has_founder_authority", 1)[1].split(
        "def require_founder_authority", 1
    )[0]

    postgresql_path = function_body.split(
        'if db.get_bind().dialect.name != "postgresql":', 1
    )[1]
    assert "FounderAuthority" not in postgresql_path
    assert "agency_os_private.user_has_founder_authority" in postgresql_path
    assert 'if db.get_bind().dialect.name != "postgresql":' in function_body



def test_red_team_finding_lifecycle_migration_is_append_only_and_actor_bound():
    from app.db import REQUIRED_RLS_TABLES

    path = PATH.with_name("e9b1d3f5a7c2_red_team_finding_lifecycle.py")
    source = path.read_text()
    assert {
        "red_team_finding_remediations",
        "red_team_finding_verifications",
    } <= REQUIRED_RLS_TABLES
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "submitted_by_user_id" in source
    assert "verified_by_user_id" in source
    assert "GRANT SELECT, INSERT ON TABLE public.{table} TO agency_os_app" in source
    assert "REVOKE ALL ON TABLE public.{table} FROM PUBLIC, agency_os_worker" in source


def test_red_team_release_governance_migration_is_tenant_scoped_and_append_only():
    from app.db import REQUIRED_RLS_TABLES

    path = PATH.with_name("f4a6c8d0e2b3_red_team_release_governance.py")
    source = path.read_text()
    assert {
        "red_team_finding_risk_acceptances", "red_team_release_decisions",
    } <= REQUIRED_RLS_TABLES
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "accepted_by_user_id" in source
    assert "decided_by_user_id" in source
    assert "REVOKE UPDATE, DELETE, TRUNCATE" in source
    assert "GRANT SELECT, INSERT ON TABLE public.{table} TO agency_os_app" in source
    assert "Unsafe downgrade refused" in source


def test_red_team_report_artifact_migration_is_workspace_scoped_and_append_only():
    from app.db import REQUIRED_RLS_TABLES

    path = PATH.with_name("u5a7c9e1b3d5_red_team_report_artifacts.py")
    source = path.read_text()
    assert "red_team_report_artifacts" in REQUIRED_RLS_TABLES
    assert 'down_revision = "u4v6x8z0a2c4"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "created_by_user_id" in source
    assert "GRANT SELECT, INSERT" in source
    assert "REVOKE UPDATE, DELETE, TRUNCATE" in source
    assert "red_team_report_artifacts_append_only" in source
    assert "Unsafe downgrade refused" in source


def test_red_team_orphan_review_migration_is_workspace_scoped_and_append_only():
    from app.db import REQUIRED_RLS_TABLES

    path = PATH.with_name("u6b8d0f2a4c6_red_team_orphan_reviews.py")
    source = path.read_text()
    assert "red_team_evidence_orphan_reviews" in REQUIRED_RLS_TABLES
    assert 'down_revision = "u5a7c9e1b3d5"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_workspace_access" in source
    assert "reviewed_by_user_id" in source
    assert "GRANT SELECT, INSERT" in source
    assert "REVOKE UPDATE, DELETE, TRUNCATE" in source
    assert "red_team_evidence_orphan_reviews_append_only" in source
    assert "Unsafe downgrade refused" in source
