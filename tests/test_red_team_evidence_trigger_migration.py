from pathlib import Path


def test_evidence_index_trigger_compares_jsonb_only_inside_update_branch():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations/versions/i0j2l4n6p8q0_red_team_evidence_trigger_jsonb_guard.py"
    )
    source = migration_path.read_text()

    assert "IF TG_OP = 'UPDATE' THEN" in source
    assert "OLD.evidence_references::jsonb IS NOT DISTINCT FROM NEW.evidence_references::jsonb" in source
    assert "END IF;" in source
    assert "CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()" in source
