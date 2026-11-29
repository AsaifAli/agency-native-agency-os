from pathlib import Path
import importlib.util


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "aa1b2c3d4e5f_restore_workspace_maintenance_rls.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location(
        "worker_workspace_maintenance_rls", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_unbound_business_tables_fail_closed():
    migration = _migration()
    for table in ("clients", "proposals", "projects", "invoice_records"):
        assert migration.worker_workspace_predicate(table) == "FALSE"


def test_execution_bound_workforce_and_delegation_rows_remain_available():
    migration = _migration()

    capabilities = migration.worker_workspace_predicate("workforce_capabilities")
    assert "workforce_member_id IS NULL" in capabilities
    assert "public.workforce_members AS wm" in capabilities
    assert "wm.agent_id = e.agent_id" in capabilities

    delegations = migration.worker_workspace_predicate("delegations")
    assert "delegations.child_task_id" in delegations
    assert "e.task_id = delegations.child_task_id" in delegations

    drafts = migration.worker_workspace_predicate("orchestration_plan_drafts")
    assert "execution_id" in drafts
    assert "worker_has_execution_context" in drafts


def test_lead_research_drafts_are_bound_to_the_active_agent_identity():
    migration = _migration()
    predicate = migration.worker_workspace_predicate("lead_research_drafts")
    assert "lead_research_drafts.machine_identity_id" in predicate
    assert "mi.subject_id = e.agent_id" in predicate
    assert "mi.revoked_at IS NULL" in predicate
    assert "mi.expires_at > clock_timestamp()" in predicate
    assert "worker_has_execution_context" in predicate


def test_agent_session_insert_has_a_separate_execution_identity_check():
    migration = _migration()
    using = migration.worker_workspace_predicate("agent_sessions")
    check = migration.worker_agent_session_check_predicate()

    assert "e.machine_session_id = agent_sessions.id" in using
    assert "mi.id = agent_sessions.machine_identity_id" in check
    assert "mi.subject_id = e.agent_id" in check
    assert "worker_has_execution_context" in check
    assert "previous.status IN ('expired', 'cancelled', 'closed')" in check

    source = MIGRATION_PATH.read_text()
    assert "check_predicate = predicate.replace(" in source
    assert "GRANT INSERT ON TABLE public.agent_sessions TO agency_os_worker" in source
    assert "worker_agent_session_insert_guard" in source
    insert_check = migration.worker_agent_session_insert_predicate()
    assert "mi.id = agent_sessions.machine_identity_id" in insert_check
    assert "mi.subject_id = e.agent_id" in insert_check
    assert "worker_has_workspace_context" not in insert_check
    assert "previous.status IN ('expired', 'cancelled', 'closed')" in insert_check


def test_worker_audit_events_are_bound_to_execution_or_maintenance_resources():
    migration = _migration()
    predicate = migration.worker_workspace_predicate("audit_events")

    assert "worker_has_workspace_context" in predicate
    assert "worker_has_execution_context" in predicate
    assert "resource_type = 'execution'" in predicate
    assert "resource_type = 'execution_attempt'" in predicate
    assert "resource_type = 'machine_session_credential'" in predicate
    assert "worker_has_mcp_credential_context" in predicate
    assert "worker_has_execution_context(org_id, workspace_id, NULL)" not in predicate

    source = MIGRATION_PATH.read_text()
    assert "CREATE OR REPLACE FUNCTION agency_os_private.worker_has_mcp_credential_context" in source
    assert "LANGUAGE plpgsql VOLATILE SECURITY DEFINER" in source
    assert "OWNER TO agency_os_migrator" in source
    assert "execution.machine_session_id = credential.session_id" in source
    assert "execution.agent_id = machine_identity.subject_id" in source
    assert "audit_events.resource_type = 'machine_identity'" in source


def test_machine_identity_and_session_policies_use_the_authenticated_identity():
    source = MIGRATION_PATH.read_text()

    # Initial token authentication has only the identity lookup GUC; org and
    # workspace are intentionally optional until the row is verified.
    assert "id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')" in source
    assert "machine_org_id', true), '') IS NULL" in source
    assert "machine_workspace_id', true), '') IS NULL" in source

    # Machine principals cannot enumerate other identities, sessions, or tool
    # invocation payloads in the same workspace.
    assert "machine_identity_id = nullif(current_setting('agency_os.machine_identity_lookup_id', true), '')" in source
    assert "s.machine_identity_id = nullif(" in source


def test_tool_invocations_require_matching_execution_identity_and_session():
    migration = _migration()
    predicate = migration.worker_workspace_predicate("tool_invocations")
    assert "e.machine_session_id = tool_invocations.session_id" in predicate
    assert "mi.id = tool_invocations.machine_identity_id" in predicate
    assert "mi.subject_id = e.agent_id" in predicate
    source = MIGRATION_PATH.read_text()
    assert "tool_invocations.machine_identity_id = nullif(" in source
    assert "s.machine_identity_id = nullif(" in source


def test_execution_only_outbox_and_workspace_capabilities_stay_separate():
    migration = _migration()
    outbox = migration.worker_workspace_predicate("outbox_events")
    assert "workspace_id IS NOT NULL" in outbox
    assert "worker_has_workspace_context" in outbox
    assert "worker_has_execution_context" not in outbox

    execution = migration.worker_workspace_predicate("executions")
    assert "worker_has_execution_context(org_id, workspace_id, id)" in execution
    assert "worker_has_workspace_context" in execution


def test_machine_research_drafts_and_knowledge_are_identity_and_classification_bound():
    source = MIGRATION_PATH.read_text()
    assert (
        "machine_identity_id = nullif(current_setting("
        "'agency_os.machine_identity_lookup_id', true), '')"
    ) in source
    assert "classification = 'public'" in source
    assert "status = 'approved'" in source
    assert "client_id IS NULL" in source
    assert "tool:workspace.knowledge.search" in source
    assert "tool:revenue.lead.research.capture" in source
    assert "mi.allowed_data_classes::jsonb @>" in source


def test_workspace_rls_migration_runs_after_the_complete_schema_head():
    migration = _migration()
    assert migration.revision == "ab1c2d3e4f56"
    assert migration.down_revision == "c1d2e3f4a5b6"

    merge_path = (
        ROOT / "migrations" / "versions"
        / "ab2c3d4e5f67_merge_workspace_rls_and_application_heads.py"
    )
    merge_spec = importlib.util.spec_from_file_location(
        "workspace_rls_release_successor", merge_path
    )
    merge_module = importlib.util.module_from_spec(merge_spec)
    merge_spec.loader.exec_module(merge_module)
    assert merge_module.down_revision == "ab1c2d3e4f56"
