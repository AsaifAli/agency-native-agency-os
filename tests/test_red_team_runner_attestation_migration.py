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


def test_digest_pin_migration_extends_the_exact_signed_payload_schema():
    path = (
        ROOT / "migrations" / "versions"
        / "f2a4c6e8b0d1_red_team_runner_digest_pins.py"
    )
    source = path.read_text(encoding="utf-8")
    assert source.count("'runner_image_digest'") >= 2
    assert source.count("'toolchain_digest'") >= 2
    assert source.count("sha256:[0-9a-f]{64}") >= 2

    spec = importlib.util.spec_from_file_location(
        "red_team_runner_digest_pins_migration", path,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.revision == "f2a4c6e8b0d1"
    assert migration.down_revision == "v9e1c3a5b7d2"

