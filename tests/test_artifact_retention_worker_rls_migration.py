"""Worker artifact retention is constrained to its live workspace capability."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path("migrations/versions/td20261206g7_artifact_retention_worker_scope.py")


def test_artifact_retention_worker_migration_extends_the_single_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("td20261206g7")
    assert revision.down_revision == "td20261206f6"
    assert script.get_heads() == ["td20261206g7"]


def test_artifact_retention_grants_only_workspace_scoped_select_and_content_update():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "FOR SELECT TO agency_os_worker" in source
    assert "FOR UPDATE TO agency_os_worker" in source
    assert "worker_has_workspace_context(org_id, workspace_id)" in source
    assert "GRANT SELECT ON TABLE public.artifacts TO agency_os_worker" in source
    assert "content_inspection_status" in source
    assert "extracted_text_sha256" in source
    assert "GRANT DELETE" not in source
    assert "GRANT UPDATE ON TABLE public.artifacts TO agency_os_worker" not in source
