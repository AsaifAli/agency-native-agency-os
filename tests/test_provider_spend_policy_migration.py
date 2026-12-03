"""Static contract checks for the founder-controlled provider spend migration."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path(
    "migrations/versions/e2f4a6c8d0b1_founder_provider_spend_dispatch_policy.py"
)


def test_provider_spend_policy_migration_is_the_single_head_after_terminal_rls():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("e2f4a6c8d0b1")
    assert revision.down_revision == "f1a3c5e7b9d1"
    assert script.get_heads() == ["k3l5m7n9p1r3"]


def test_provider_spend_policy_migration_defaults_dispatch_on_and_versions_rows():
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'sa.Column("dispatch_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true"))' in source
    assert 'sa.Column("version", sa.Integer(), nullable=False, server_default="1")' in source
    assert '"version >= 1"' in source


def test_provider_spend_policy_migration_separates_read_and_founder_write_rls():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "FOR SELECT USING" in source
    assert "FOR INSERT WITH CHECK" in source
    assert "FOR UPDATE USING" in source
    assert "user_has_founder_authority" in source
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE public.provider_spend_policies TO agency_os_app" in source
    assert "GRANT SELECT ON TABLE public.provider_spend_policies TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app, agency_os_worker" in source
