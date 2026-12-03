"""The Red Team claim RPC must avoid PL/pgSQL output-variable ambiguity."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "a1b3c5d7e9f0_fix_red_team_claim_target_aliases.py"


def test_claim_rpc_followup_qualifies_update_target_columns():
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'revision = "a1b3c5d7e9f0"' in source
    assert 'down_revision = "z1a3c5e7f9b2"' in source
    assert "UPDATE public.red_team_scenario_attempts AS attempt_row" in source
    assert "attempt_row.org_id = active_context.org_id" in source
    assert "attempt_row.workspace_id = active_context.workspace_id" in source
    assert "UPDATE public.red_team_assessments AS assessment_row" in source
    assert "assessment_row.org_id = active_context.org_id" in source
    assert "assessment_row.workspace_id = active_context.workspace_id" in source
    assert "AND org_id = active_context.org_id" not in source
    assert "AND workspace_id = active_context.workspace_id" not in source
    assert "GRANT EXECUTE ON FUNCTION" in source
    assert "TO agency_os_worker" in source
