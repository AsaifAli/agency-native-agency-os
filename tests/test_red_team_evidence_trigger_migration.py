from pathlib import Path


def test_evidence_index_trigger_compares_jsonb_only_inside_update_branch():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/i0j2l4n6p8q0_red_team_evidence_trigger_jsonb_guard.py"
    )
    source = migration_path.read_text()

    assert "IF TG_OP = 'UPDATE' THEN" in source
    assert "OLD.evidence_references::jsonb IS NOT DISTINCT FROM NEW.evidence_references::jsonb" in source
    assert "AND OLD.status = NEW.status THEN" in source
    assert "ON CONFLICT (org_id, workspace_id, reference) DO NOTHING" in source
    assert "END IF;" in source
    assert "CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()" in source



def test_followup_trigger_avoids_postgres_repeat_count_limit_for_version_tokens():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/k3l5m7n9p1r3_red_team_evidence_regex_bound.py"
    )
    source = migration_path.read_text()

    assert "([A-Za-z0-9_-]+)" in source
    assert "length(parts[2]) NOT BETWEEN 1 AND 342" in source
    assert "[A-Za-z0-9_-]{1,342}" not in source
    assert "CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()" in source


def test_regex_bound_followup_preserves_terminal_transition_and_duplicate_guards():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/k3l5m7n9p1r3_red_team_evidence_regex_bound.py"
    )
    source = migration_path.read_text()
    assert "AND OLD.status = NEW.status THEN" in source
    assert "ON CONFLICT (org_id, workspace_id, reference) DO NOTHING" in source


def test_all_evidence_index_migrations_avoid_postgres_regex_repeat_limit():
    base = Path(__file__).parents[1] / "migrations/versions"
    for name in (
        "g8h0j2l4n6p8_red_team_evidence_index.py",
        "i0j2l4n6p8q0_red_team_evidence_trigger_jsonb_guard.py",
        "k3l5m7n9p1r3_red_team_evidence_regex_bound.py",
    ):
        source = (base / name).read_text()
        assert "[A-Za-z0-9_-]{1,342}" not in source



def test_scenario_id_repair_migration_adds_and_backfills_existing_evidence_rows():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/l4m6n8p0q2s4_red_team_evidence_scenario_column_repair.py"
    )
    source = migration_path.read_text()

    assert "ADD COLUMN IF NOT EXISTS scenario_id" in source
    assert "UPDATE public.red_team_evidence_objects AS evidence" in source
    assert "FROM public.red_team_scenario_attempts AS attempt" in source
    assert "SET scenario_id = attempt.scenario_id" in source
    assert "ALTER COLUMN scenario_id SET NOT NULL" in source
    assert "ck_red_team_evidence_scenario_id_length" in source



def test_scope_digest_repair_recomputes_legacy_scope_and_blocks_stale_clearance():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/m5n7p9q1r3t5_red_team_evidence_scope_digest_repair.py"
    )
    source = migration_path.read_text()
    assert "evidence.scope_sha256 IS DISTINCT FROM" in source
    assert "attempt.scenario_id" in source
    assert "encode(sha256(convert_to(concat_ws(" in source
    assert "EVIDENCE_SCOPE_REPAIRED_REVERIFY_REQUIRED" in source
    assert "THEN 'unverified'" in source
    assert "ADD COLUMN IF NOT EXISTS data_class varchar(16)" in source
    assert "ADD COLUMN IF NOT EXISTS scope_sha256 varchar(64)" in source
    assert "SET data_class = assessment.data_class" in source
    assert "ALTER COLUMN data_class SET NOT NULL" in source
    assert "ALTER COLUMN scope_sha256 SET NOT NULL" in source
    assert "Red Team evidence data_class backfill incomplete or unsupported" in source
    assert "Red Team evidence scope digest backfill incomplete" in source
    assert "last_verified_at = NULL" not in source
