"""Regression contract for atomic Red Team runner-attestation persistence."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "d6f8a0b2c4e6_red_team_runner_attestation.py"
)


def test_attestation_completion_wrapper_delegates_to_existing_lease_fence():
    source = MIGRATION_PATH.read_text()
    assert "agency_os_private.complete_red_team_attempt(" in source
    assert "agency_os_private.complete_red_team_attempt_with_attestation(" in source
    assert "capability.token_hash = sha256(p_token)" in source
    assert "result::jsonb" in source
    assert "jsonb_build_object('runner_attestation', p_attestation)" in source
    assert "status IN ('passed', 'failed')" in source
    assert "FROM PUBLIC, agency_os_app" in source
    assert "TO agency_os_worker" in source
    assert "OWNER TO agency_os_migrator" in source


def test_attestation_migration_is_chained_and_irreversible():
    spec = importlib.util.spec_from_file_location(
        "red_team_runner_attestation_migration", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.revision == "e0f1a2b3c4d5"
    assert migration.down_revision == "d6f8a0b2c4e6"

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
