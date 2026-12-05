from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db import Base, REQUIRED_RLS_TABLES
import app.models  # noqa: F401


def test_council_records_are_tenant_scoped_and_reference_os_executions():
    sessions = Base.metadata.tables["council_sessions"]
    participants = Base.metadata.tables["council_participants"]
    assert {"org_id", "workspace_id", "source_task_id", "client_id",
            "chairman_client_runtime_authorization_id", "chairman_agent_id",
            "question_sha256", "decision_question", "source_references"} <= set(sessions.columns.keys())
    assert {"council_session_id", "wave", "agent_id", "agent_version_id",
            "task_id", "execution_id", "client_id", "client_runtime_authorization_id", "anonymous_label", "lens",
            "result_sha256"} <= set(participants.columns.keys())
    assert any(c.name == "fk_council_participant_execution_scope" for c in participants.constraints)
    assert any(c.name == "fk_council_participant_agent_version_scope" for c in participants.constraints)
    assert any(c.name == "uq_council_participant_wave_agent" for c in participants.constraints)
    assert {"council_sessions", "council_participants"} <= REQUIRED_RLS_TABLES



def test_council_session_authorization_constraints_use_mapped_columns():
    sessions = Base.metadata.tables["council_sessions"]
    check = next(
        constraint for constraint in sessions.constraints
        if constraint.name == "ck_council_client_authorization_pair"
    )
    assert "chairman_client_runtime_authorization_id" in str(check.sqltext)
    assert "AND client_runtime_authorization_id IS NULL" not in str(check.sqltext)
    authorization_fk = next(
        constraint for constraint in sessions.constraints
        if constraint.name == "fk_council_session_chairman_authorization_scope"
    )
    assert [column.name for column in authorization_fk.columns] == [
        "org_id", "workspace_id", "chairman_client_runtime_authorization_id", "client_id"
    ]

def test_council_migration_is_the_single_canonical_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = script.get_revision("w4f6a8b0c1d3")
    assert migration.down_revision == "w3e5f7a9b1c2"
    assert script.get_heads() == ["td20261206g7"]


def test_council_tables_have_forced_rls_and_no_delete_grants():
    source = open("migrations/versions/w4f6a8b0c1d3_council_sessions.py").read()
    assert source.count("ENABLE ROW LEVEL SECURITY") == 1
    assert source.count("FORCE ROW LEVEL SECURITY") == 1
    assert "CREATE POLICY tenant_isolation" in source
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE public.council_sessions, public.council_participants" in source
    assert "GRANT SELECT, UPDATE ON TABLE public.council_sessions, public.council_participants" in source
    assert "GRANT DELETE" not in source
    assert "Unsafe downgrade refused" in source
    participant_check = source[source.index('name="ck_council_participant_client_authorization_pair"') - 220:source.index('name="ck_council_participant_client_authorization_pair"')]
    assert "chairman_client_runtime_authorization_id" not in participant_check
    assert "client_runtime_authorization_id IS NULL" in participant_check
    assert 'name="ck_council_participant_client_authorization_pair"' in source
    assert '(client_id IS NULL AND client_runtime_authorization_id IS NULL) OR' in source
    assert 'sa.CheckConstraint("(client_id IS NULL AND chairman_client_runtime_authorization_id IS NULL) OR (' in source
    assert '"(client_id IS NULL AND client_runtime_authorization_id IS NULL) OR "' in source


def test_council_session_supports_cancelling_state():
    sessions = Base.metadata.tables["council_sessions"]
    status_check = next(c for c in sessions.constraints if c.name == "ck_council_session_status")
    assert "cancelling" in str(status_check.sqltext)

def test_council_workspace_rls_cutover_requires_exact_workspace_grants():
    source = open("migrations/versions/x1c4e6a8b0d2_council_workspace_rls.py").read()
    assert 'agency_os_private.user_has_workspace_access(' in source
    assert "org_id, workspace_id," in source
    assert "agency_os.machine_org_id" in source
    assert "agency_os.machine_workspace_id" in source
    assert "DROP POLICY IF EXISTS tenant_isolation" in source
    assert "Unsafe downgrade refused" in source

def test_execution_client_authorization_check_uses_the_mapped_column():
    executions = Base.metadata.tables["executions"]
    check = next(
        constraint for constraint in executions.constraints
        if constraint.name == "ck_execution_client_authorization_binding"
    )
    expression = str(check.sqltext)
    assert "client_runtime_authorization_id" in expression
    assert "chairman_client_runtime_authorization_id" not in expression

