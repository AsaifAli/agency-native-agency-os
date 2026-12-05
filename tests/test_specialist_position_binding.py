"""Tests for exact specialist-to-workforce-position identity binding."""
from types import SimpleNamespace

from app.workforce_blueprints import resolve_specialist_positions


def test_specialist_position_binding_uses_exact_stable_key():
    specialists = [
        {"specialist_key": "ai_engineer", "title": "AI Engineer"},
        {"specialist_key": "privacy_engineer", "title": "Privacy Engineer"},
    ]
    positions = [
        SimpleNamespace(
            id="position-1", position_key="ai_engineer", title="AI Engineer",
            department_key="ai_engineering_development", status="planned",
            assigned_member_id=None, autonomy_ceiling=1,
        ),
        # Similar titles are not sufficient to create a binding.
        SimpleNamespace(
            id="position-2", position_key="privacy-role", title="Privacy Engineer",
            department_key="legal_risk_compliance", status="planned",
            assigned_member_id=None, autonomy_ceiling=1,
        ),
    ]

    result = resolve_specialist_positions(specialists, positions)

    assert result[0]["position"]["id"] == "position-1"
    assert result[1]["position"] is None


def test_specialist_binding_exposes_assignment_without_activating_member():
    specialists = [{"specialist_key": "backend_architect"}]
    positions = [
        SimpleNamespace(
            id="position-3", position_key="backend_architect",
            title="Backend Architect", department_key="ai_engineering_development",
            status="planned", assigned_member_id="member-1", autonomy_ceiling=1,
        ),
    ]

    result = resolve_specialist_positions(specialists, positions)

    assert result[0]["position"]["assigned_member_id"] == "member-1"
    assert result[0]["position"]["status"] == "planned"
