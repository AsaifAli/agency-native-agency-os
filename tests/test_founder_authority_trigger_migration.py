"""Regression coverage for the founder-only qualification decision trigger migration."""

import re
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path("migrations/versions/b3e5f7a9c1d2_qualification_founder_predicate.py")


def test_qualification_trigger_uses_scoped_founder_predicate_without_table_read():
    source = MIGRATION.read_text(encoding="utf-8")
    normalized = re.sub(r"\s+", " ", source)
    assert re.search(
        r"agency_os_private\\.user_has_founder_authority\\(\\s*NEW\\.org_id,\\s*actor_id\\s*\\)\\s+IS NOT TRUE",
        source,
    )
    assert "SELECT 1 FROM public.founder_authorities" not in source
    assert "ALTER FUNCTION agency_os_private.enforce_lead_qualification_decision() OWNER TO agency_os_migrator" in normalized


def test_qualification_founder_predicate_migration_follows_current_schema_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("b3e5f7a9c1d2")
    assert revision.down_revision == "a8c0e2f4b6d8"
    assert script.get_heads() == ["a5b7c9d1e3f5"]
