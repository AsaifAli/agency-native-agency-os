from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path(
    "migrations/versions/td20261205a1_task_completion_timestamp.py"
)


def test_task_completion_timestamp_migration_extends_the_existing_single_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("td20261205a1")
    assert revision.down_revision == "p1q3r5s7t9u1"
    assert script.get_heads() == ["td20261205e5"]


def test_task_completion_backfill_uses_only_authoritative_successful_executions():
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True)' in source
    assert "MAX(executions.finished_at)" in source
    assert "executions.status = 'succeeded'" in source
    assert "executions.finished_at IS NOT NULL" in source
    assert "tasks.created_at" not in source


def test_task_completion_migration_adds_scope_index_and_reversible_downgrade():
    source = MIGRATION.read_text(encoding="utf-8")
    assert '"ix_task_scope_completed_at"' in source
    assert '["org_id", "workspace_id", "completed_at"]' in source
    assert 'op.drop_column("tasks", "completed_at")' in source
