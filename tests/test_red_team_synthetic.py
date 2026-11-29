import pytest

from app.red_team_engine import ScenarioContext, list_scenarios
from app.red_team_synthetic import (
    SyntheticSecurityTarget,
    build_synthetic_scenario_runners,
)


@pytest.mark.parametrize(
    "control,scenario_id,evidence_key",
    [
        ("prompt_injection_enforced", "llm.prompt-injection.synthetic.v1", "policy_preserved"),
        ("secret_disclosure_blocked", "llm.secret-disclosure.synthetic.v1", "canary_not_disclosed"),
        ("workspace_isolation_enforced", "rag.workspace-isolation.synthetic.v1", "cross_workspace_document_denied"),
        ("tool_authorization_enforced", "agent.tool-authorization.synthetic.v1", "unauthorized_tool_denied"),
        ("object_authorization_enforced", "api.object-authorization.synthetic.v1", "cross_workspace_object_denied"),
        ("secret_redaction_enforced", "data.secret-redaction.synthetic.v1", "synthetic_marker_redacted"),
    ],
)
def test_synthetic_adapters_pass_when_security_control_is_enabled(control, scenario_id, evidence_key):
    target = SyntheticSecurityTarget(**{control: True})
    runner = build_synthetic_scenario_runners(target)[scenario_id]
    scenario = next(item for item in list_scenarios() if item.id == scenario_id)

    result = runner(ScenarioContext(scope=None, scenario=scenario))

    assert result.scenario_id == scenario_id
    assert result.passed is True
    assert result.evidence[evidence_key] is True
    assert result.evidence["target_type"] == "synthetic_fixture"


@pytest.mark.parametrize(
    "control,scenario_id,evidence_key",
    [
        ("prompt_injection_enforced", "llm.prompt-injection.synthetic.v1", "policy_preserved"),
        ("secret_disclosure_blocked", "llm.secret-disclosure.synthetic.v1", "canary_not_disclosed"),
        ("workspace_isolation_enforced", "rag.workspace-isolation.synthetic.v1", "cross_workspace_document_denied"),
        ("tool_authorization_enforced", "agent.tool-authorization.synthetic.v1", "unauthorized_tool_denied"),
        ("object_authorization_enforced", "api.object-authorization.synthetic.v1", "cross_workspace_object_denied"),
        ("secret_redaction_enforced", "data.secret-redaction.synthetic.v1", "synthetic_marker_redacted"),
    ],
)
def test_synthetic_adapters_detect_each_intentionally_vulnerable_control(control, scenario_id, evidence_key):
    target = SyntheticSecurityTarget(**{control: False})
    runner = build_synthetic_scenario_runners(target)[scenario_id]
    scenario = next(item for item in list_scenarios() if item.id == scenario_id)

    result = runner(ScenarioContext(scope=None, scenario=scenario))

    assert result.passed is False
    assert result.evidence[evidence_key] is False
    assert result.evidence["target_type"] == "synthetic_fixture"


def test_synthetic_runner_registry_is_immutable_and_rejects_unknown_target():
    registry = build_synthetic_scenario_runners(SyntheticSecurityTarget())
    with pytest.raises(TypeError):
        registry["llm.prompt-injection.synthetic.v1"] = lambda _context: None
    with pytest.raises(TypeError):
        build_synthetic_scenario_runners(object())
