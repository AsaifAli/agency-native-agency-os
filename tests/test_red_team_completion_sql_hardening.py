"""Regression contract for completion SQL type and scope checks."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "a8c0e2f4b6d8_red_team_completion_sql_hardening.py"
)


def test_completion_rejects_missing_outcome_and_non_string_finding_fields():
    source = MIGRATION_PATH.read_text()
    assert "outcome_value IS NULL" in source
    for field in (
        "finding_key", "title", "description", "severity",
        "confidence", "remediation_guidance",
    ):
        assert f"jsonb_typeof(item->'{field}') <> 'string'" in source


def test_completion_uses_json_column_types_and_jsonb_scope_comparison():
    source = MIGRATION_PATH.read_text()
    assert "result = p_result::json" in source
    assert "evidence_references = p_evidence_references::json" in source
    assert "active_assessment.scenario_ids::jsonb @>" in source
    assert "active_assessment_placeholder" not in source


def test_completion_hardening_migration_is_chained_and_irreversible():
    spec = importlib.util.spec_from_file_location(
        "red_team_completion_sql_hardening", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.revision == "a8c0e2f4b6d8"
    assert migration.down_revision == "y7f9b1d3e5a6"

    class Dialect:
        name = "postgresql"

    class Bind:
        dialect = Dialect()

    class Operations:
        @staticmethod
        def get_bind():
            return Bind()

    migration.op = Operations
    with pytest.raises(RuntimeError, match="Unsafe downgrade refused"):
        migration.downgrade()
