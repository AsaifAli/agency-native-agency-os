"""Regression tests for the Red Team workspace-cap claim migration."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "migrations" / "versions"
    / "a3d5f7b9c1e3_red_team_claim_workspace_cap_restore.py"
)


def test_workspace_cap_claim_replacement_is_reachable_on_postgresql():
    source = MIGRATION.read_text(encoding="utf-8")
    module = ast.parse(source)
    upgrade = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )
    top_level_calls = [
        node.value
        for node in upgrade.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
    ]
    assert any(
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "op"
        and call.func.attr == "execute"
        for call in top_level_calls
    ), "PostgreSQL upgrade SQL must not be nested beneath the early-return branch"


def test_workspace_cap_claim_lease_is_bounded_by_assessment_and_workspace_expiry():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "cap.expires_at AS workspace_expires_at" in source
    assert "active_context.workspace_expires_at" in source
    assert "selected_assessment.expires_at" in source
    assert "lease_deadline := LEAST(" in source
