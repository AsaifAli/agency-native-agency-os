"""Security contract for the isolated Red Team attempt claim capability."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "t1c3e5a7b9d2_red_team_worker_claim_capability.py"
)


def test_red_team_claim_rpc_is_worker_only_and_lease_fenced():
    spec = importlib.util.spec_from_file_location(
        "red_team_worker_claim_capability", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "t1c3e5a7b9d2"
    assert migration.down_revision == "s8b0d2f4a6c8"
    source = MIGRATION_PATH.read_text()
    assert "SECURITY DEFINER" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "FOR UPDATE OF attempt_row SKIP LOCKED" in source
    assert "assessment_row.expires_at > clock_timestamp()" in source
    assert "assessment_row.environment IN ('local', 'development', 'staging')" in source
    assert "assessment_row.data_class IN ('public', 'synthetic')" in source
    assert "json_array_elements_text(assessment_row.scenario_ids)" in source
    assert "allowed.value = attempt_row.scenario_id" in source
    assert "attempt_row.attempt_number BETWEEN 1 AND 3" in source
    assert "lease_generation = next_generation" in source
    assert "lease_expires_at = lease_deadline" in source
    assert "sha256(issued_token)" in source
    assert "gen_random_bytes(32)" in source
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source


def test_red_team_claim_rpc_does_not_grant_worker_direct_table_access():
    source = MIGRATION_PATH.read_text()
    assert "GRANT SELECT ON TABLE public.red_team_assessments TO agency_os_worker" not in source
    assert "GRANT SELECT ON TABLE public.red_team_scenario_attempts TO agency_os_worker" not in source
    assert "GRANT INSERT, UPDATE, DELETE ON TABLE public.red_team_findings TO agency_os_worker" not in source
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" not in source


def test_red_team_claim_only_returns_minimum_synthetic_campaign_manifest():
    source = MIGRATION_PATH.read_text()
    assert "RETURNS TABLE" in source
    assert "commit_sha text" in source
    assert "target_asset_ref text" in source
    assert "scenario_id text" in source
    assert "data_class text" in source
    assert "authorization_ref" not in source
    assert "evidence_references" not in source
    assert "result json" not in source


def test_red_team_claim_migration_refuses_unsafe_downgrade():
    spec = importlib.util.spec_from_file_location(
        "red_team_worker_claim_capability", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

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


def test_followup_migration_executes_claim_rpc_replacement_on_postgresql(monkeypatch):
    migration_path = (
        ROOT / "migrations" / "versions"
        / "a3d5f7b9c1e3_red_team_claim_workspace_cap_restore.py"
    )
    spec = importlib.util.spec_from_file_location(
        "red_team_claim_workspace_cap_restore", migration_path,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    statements = []

    class Dialect:
        name = "postgresql"

    class Bind:
        dialect = Dialect()

    class Operations:
        @staticmethod
        def get_bind():
            return Bind()

        @staticmethod
        def execute(statement):
            statements.append(statement)

    monkeypatch.setattr(migration, "op", Operations)
    migration.upgrade()

    assert len(statements) == 4
    sql = "\\n".join(statements)
    assert "CREATE OR REPLACE FUNCTION agency_os_private.claim_red_team_attempt" in sql
    assert "active_context.workspace_expires_at" in sql
    assert "lease_deadline := LEAST(" in sql
    assert "TO agency_os_worker" in sql
