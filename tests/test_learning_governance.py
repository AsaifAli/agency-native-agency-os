"""Regression tests for learning governance and Council budget contracts."""
from types import SimpleNamespace

from app.private_ops_routes import _skill_evolution_out


def test_skill_evolution_serialization_does_not_expose_instruction_body():
    proposal = SimpleNamespace(
        id="proposal-1", candidate_id="candidate-1", agent_id="agent-1",
        base_version_id="version-1", resulting_version_id=None,
        status="pending_review", rationale="Measured improvement",
        created_at=None, reviewed_at=None, proposed_instructions="private prompt",
    )
    result = _skill_evolution_out(proposal)
    assert result["status"] == "pending_review"
    assert "proposed_instructions" not in result


def test_council_budget_contract_has_bounded_default():
    from app.council_routes import CouncilStart
    field = CouncilStart.model_fields["provider_budget_limit_minor"]
    assert field.default == 1500
    constraints = {type(item).__name__: item for item in field.metadata}
    assert constraints["Ge"].ge == 1
    assert constraints["Le"].le == 1000000
