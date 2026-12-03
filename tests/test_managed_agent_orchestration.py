import pytest

from app.managed_agent_orchestration import validate_multiagent_config


def reference(index):
    return {
        "agent_id": f"00000000-0000-4000-8000-{index:012d}",
        "version_id": f"10000000-0000-4000-8000-{index:012d}",
    }


def test_multiagent_config_pins_separate_subagent_and_workflow_rosters():
    value = validate_multiagent_config({
        "subagents": [reference(1)],
        "workflows": [reference(2)],
        "advisor_model": "claude-opus-5-5",
    })
    assert value["subagents"] == [reference(1)]
    assert value["workflows"] == [reference(2)]
    assert value["advisor_model"] == "claude-opus-5-5"


def test_multiagent_config_rejects_duplicate_reference_across_groups():
    with pytest.raises(ValueError, match="references must be unique"):
        validate_multiagent_config({
            "subagents": [reference(1)],
            "workflows": [reference(1)],
        })


def test_multiagent_config_rejects_combined_roster_over_twenty():
    with pytest.raises(ValueError, match="combined specialist roster"):
        validate_multiagent_config({
            "subagents": [reference(i) for i in range(1, 11)],
            "workflows": [reference(i) for i in range(11, 22)],
        })


def test_multiagent_config_rejects_unknown_fields_and_unpinned_agents():
    with pytest.raises(ValueError, match="only subagents"):
        validate_multiagent_config({"subagents": [], "inline_agents": True})
    with pytest.raises(ValueError, match="pin an OS Agent"):
        validate_multiagent_config({"subagents": [{"agent_id": reference(1)["agent_id"]}]})


def test_multiagent_config_requires_a_specialist_or_advisor():
    with pytest.raises(ValueError, match="at least one"):
        validate_multiagent_config({"subagents": [], "workflows": []})
