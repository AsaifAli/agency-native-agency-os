"""Security contract for atomic Red Team attempt completion."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "y7f9b1d3e5a6_red_team_attempt_completion.py"
)


def test_completion_is_fenced_by_worker_role_workspace_and_attempt_generation():
    source = MIGRATION_PATH.read_text()
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "ctx.backend_pid = pg_backend_pid()" in source
    assert "ctx.transaction_id = txid_current()" in source
    assert "cap.worker_id = ctx.worker_id" in source
    assert "capability.token_hash = sha256(p_token)" in source
    assert "attempt_row.lease_generation = active_capability.lease_generation" in source
    assert "attempt_row.lease_expires_at > clock_timestamp()" in source


def test_completion_validates_bounded_evidence_and_finding_scope():
    source = MIGRATION_PATH.read_text()
    assert "jsonb_array_length(p_evidence_references) > 20" in source
    assert "jsonb_array_length(p_findings) > 20" in source
    assert "finding evidence is outside attempt evidence" in source
    assert "INSERT INTO public.red_team_findings" in source
    assert "p_result::text" in source


def test_completion_persists_and_invalidates_in_one_database_function():
    source = MIGRATION_PATH.read_text()
    assert "SET status = outcome_value" in source
    assert "result = p_result" in source
    assert "evidence_references = p_evidence_references" in source
    assert "SET invalidated_at = clock_timestamp()" in source
    assert "red_team_worker_completion_events" in source
    assert "INSERT INTO agency_os_private.red_team_worker_completion_events" in source
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source


def test_completion_migration_is_chained_and_downgrade_is_refused():
    spec = importlib.util.spec_from_file_location(
        "red_team_attempt_completion", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "y7f9b1d3e5a6"
    assert migration.down_revision == "x6e8a0b2d4f5"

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


def test_initial_completion_sql_has_no_placeholder_and_uses_json_column_casts():
    source = MIGRATION_PATH.read_text()
    assert "active_assessment_placeholder" not in source
    assert "active_assessment.scenario_ids::jsonb @>" in source
    assert "result = p_result::json" in source
    assert "evidence_references = p_evidence_references::json" in source
    assert "(item->'evidence_references')::json" in source



def test_finding_evidence_references_are_validated_as_json_strings_before_membership():
    source = MIGRATION_PATH.read_text()
    assert "finding_evidence_item jsonb" in source
    assert "jsonb_typeof(finding_evidence_item) <> 'string'" in source
    assert "finding_evidence_item #>> '{}'" in source
    assert "(finding_evidence_item #>> '{}') !~" in source
    assert "jsonb_array_elements_text(finding_refs)" not in source


def test_completion_migration_evidence_guard_is_complete_and_file_has_no_duplicate_tail():
    source = MIGRATION_PATH.read_text()
    assert (
        "OR (finding_evidence_item #>> '{}') !~ "
        "'^[A-Za-z0-9:/._-]+$' THEN"
    ) in source
    assert source.count("def downgrade()") == 1
    assert source.rstrip().endswith(")")


def test_completion_function_does_not_reference_unbound_assessment_placeholder():
    source = MIGRATION_PATH.read_text()
    assert "active_assessment_placeholder" not in source
    assert "assessment_row.status = 'running'" in source
