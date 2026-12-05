from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path("migrations/versions/td20261205b2_provider_child_executions.py")


def test_child_execution_migration_extends_the_canonical_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("td20261205b2")
    assert revision.down_revision == "td20261205a1"
    assert script.get_heads() == ["w3e5f7a9b1c2"]


def test_child_execution_schema_is_workspace_scoped_and_idempotent():
    source = MIGRATION.read_text(encoding="utf-8")
    assert '"provider_child_executions"' in source
    assert '"fk_provider_child_execution_parent_scope"' in source
    assert '"fk_provider_child_execution_agent_version_scope"' in source
    assert '"uq_provider_child_execution_thread"' in source
    assert "provider_thread_id" in source
    assert "first_provider_event_id" in source
    assert "last_provider_event_id" in source
    assert "os_agent_id IS NULL AND os_agent_version_id IS NULL" in source


def test_child_execution_table_enforces_tenant_rls_and_has_no_provider_authority():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "user_has_org_access" in source
    assert "machine_workspace_id" in source
    assert "GRANT SELECT, INSERT, UPDATE" in source
    assert "GRANT ALL" not in source
