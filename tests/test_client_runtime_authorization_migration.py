from pathlib import Path
import importlib.util

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db import Base
import app.models  # noqa: F401
import app.domain_models  # noqa: F401
import app.security_models  # noqa: F401

MIGRATION_PATH = Path(__file__).parents[1] / "migrations/versions/w1c3e5a7b9d2_client_runtime_authorizations.py"
SPEC = importlib.util.spec_from_file_location("client_runtime_authorizations_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


def test_client_runtime_authorization_is_a_workspace_and_client_scoped_model():
    table = Base.metadata.tables["client_runtime_authorizations"]
    assert {"org_id", "workspace_id", "client_id", "machine_identity_id",
            "runtime", "data_class", "purpose", "evidence_reference",
            "approval_id", "granted_by_user_id", "expires_at", "revoked_at"} <= set(table.columns.keys())
    assert any(c.name == "uq_client_runtime_auth_scope_id" for c in table.constraints)
    assert any(c.name == "fk_client_runtime_auth_client_scope" for c in table.constraints)
    assert any(c.name == "fk_client_runtime_auth_identity_scope" for c in table.constraints)


def test_client_runtime_authorization_migration_has_single_canonical_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert MIGRATION.revision == "w1c3e5a7b9d2"
    assert MIGRATION.down_revision == "td20261205e5"
    assert script.get_heads() == ["w4f6a8b0c1d3"]


def test_client_runtime_authorization_migration_enforces_tenant_rls_and_append_only_downgrade():
    source = MIGRATION_PATH.read_text()
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "CREATE POLICY tenant_isolation" in source
    assert "user_has_org_access" in source
    assert "GRANT SELECT, INSERT, UPDATE ON public.client_runtime_authorizations TO agency_os_app" in source
    assert "GRANT SELECT ON public.client_runtime_authorizations TO agency_os_worker" in source
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" not in source
    assert "GRANT DELETE ON public.client_runtime_authorizations" not in source
    assert "Unsafe downgrade refused" in source


def test_session_and_execution_models_bind_the_same_client_authorization():
    sessions = Base.metadata.tables["agent_sessions"]
    executions = Base.metadata.tables["executions"]
    for table in (sessions, executions):
        assert {"client_id", "client_runtime_authorization_id"} <= set(table.columns.keys())
        assert any(c.name and c.name.endswith("_client_authorization_scope") for c in table.constraints)
        assert any(c.name and c.name.endswith("_client_scope") for c in table.constraints)
    authorization = Base.metadata.tables["client_runtime_authorizations"]
    assert any(c.name == "uq_client_runtime_auth_client_binding" for c in authorization.constraints)


def test_client_bound_session_and_execution_migrations_extend_the_single_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    session_revision = script.get_revision("w2d4f6a8b0c1")
    execution_revision = script.get_revision("w3e5f7a9b1c2")
    assert session_revision.down_revision == "w1c3e5a7b9d2"
    assert execution_revision.down_revision == "w2d4f6a8b0c1"
    assert script.get_heads() == ["w4f6a8b0c1d3"]
