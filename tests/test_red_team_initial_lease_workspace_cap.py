"""Security contract for initial Red Team attempt lease bounds."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "v4c6e8a0b2d3_red_team_initial_lease_workspace_cap.py"
)


def test_initial_claim_lease_is_bounded_by_workspace_and_assessment_expiry():
    source = MIGRATION_PATH.read_text()
    assert "cap.expires_at AS workspace_expires_at" in source
    assert "active_context.workspace_expires_at" in source
    assert "selected_assessment.expires_at" in source
    assert "lease_deadline := LEAST(" in source
    assert "IF lease_deadline <= clock_timestamp() THEN" in source


def test_initial_claim_preserves_worker_and_workspace_fencing():
    source = MIGRATION_PATH.read_text()
    assert "session_user <> 'agency_os_worker'" in source
    assert "ctx.backend_pid = pg_backend_pid()" in source
    assert "ctx.transaction_id = txid_current()" in source
    assert "ctx.worker_id = p_worker_id" in source
    assert "attempt_row.org_id = active_context.org_id" in source
    assert "attempt_row.workspace_id = active_context.workspace_id" in source
    assert "attempt_row.lease_generation = next_generation" not in source
    assert "sha256(issued_token)" in source


def test_initial_lease_workspace_cap_migration_is_worker_only_and_no_downgrade():
    spec = importlib.util.spec_from_file_location(
        "red_team_initial_lease_workspace_cap", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "v4c6e8a0b2d3"
    assert migration.down_revision == "v3c5e7a9b1d2"
    source = MIGRATION_PATH.read_text()
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source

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


@pytest.mark.parametrize(
    "migration_filename,module_name,revision,down_revision",
    [
        (
            "a3d5f7b9c1e3_red_team_claim_workspace_cap_restore.py",
            "red_team_claim_workspace_cap_restore",
            "a3d5f7b9c1e3",
            "a2c4e6f8b0d2",
        ),
        (
            "a4e6f8a0b2d4_red_team_claim_workspace_cap_execute.py",
            "red_team_claim_workspace_cap_execute",
            "a4e6f8a0b2d4",
            "a3d5f7b9c1e3",
        ),
    ],
)
def test_workspace_cap_migrations_execute_postgres_function_replacement(
    migration_filename, module_name, revision, down_revision,
):
    migration_path = ROOT / "migrations" / "versions" / migration_filename
    spec = importlib.util.spec_from_file_location(module_name, migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == revision
    assert migration.down_revision == down_revision

    class Dialect:
        name = "postgresql"

    class Bind:
        dialect = Dialect()

    class Operations:
        def __init__(self):
            self.executed = []

        @staticmethod
        def get_bind():
            return Bind()

        def execute(self, statement):
            self.executed.append(statement)

    operations = Operations()
    migration.op = operations
    migration.upgrade()

    sql = "\\n".join(operations.executed)
    assert "CREATE OR REPLACE FUNCTION agency_os_private.claim_red_team_attempt" in sql
    assert "lease_deadline := LEAST(" in sql
    assert "active_context.workspace_expires_at" in sql
    assert "OWNER TO agency_os_migrator" in sql
    assert "REVOKE ALL ON FUNCTION" in sql
    assert "GRANT EXECUTE ON FUNCTION" in sql
    assert "TO agency_os_worker" in sql
