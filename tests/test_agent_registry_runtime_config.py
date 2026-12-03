import pytest

from app.agent_registry_service import validate_runtime_config


def test_managed_agents_accepts_explicit_native_research_flag():
    assert validate_runtime_config(
        "claude_managed_agents",
        {"timeout_seconds": 300, "native_research": True},
    ) == {"timeout_seconds": 300, "native_research": True}


@pytest.mark.parametrize("value", ["true", 1, None, [], {}])
def test_managed_agents_rejects_non_boolean_native_research(value):
    with pytest.raises(ValueError, match="native_research"):
        validate_runtime_config("claude_managed_agents", {"native_research": value})


def test_non_claude_runtime_cannot_enable_native_research():
    with pytest.raises(ValueError, match="native_research"):
        validate_runtime_config("mock", {"native_research": True})


def test_managed_agents_still_rejects_unknown_runtime_config_keys():
    with pytest.raises(ValueError, match="unsupported keys"):
        validate_runtime_config("claude_managed_agents", {"native_research": True, "shell": True})



def test_agent_version_api_schema_accepts_native_research_option():
    from app.agent_registry_schemas import AgentVersionCreate

    payload = AgentVersionCreate(
        name="Market Research",
        department="Market Research Intelligence",
        runtime="claude_managed_agents",
        data_class="public",
        runtime_config={"native_research": True},
        change_reason="Enable approved public research tools",
    )
    assert payload.runtime_config == {"native_research": True}


@pytest.mark.parametrize("value", ["true", 1, None, [], {}])
def test_agent_version_api_schema_rejects_non_boolean_native_research(value):
    from app.agent_registry_schemas import AgentVersionCreate

    with pytest.raises(ValueError, match="native_research"):
        AgentVersionCreate(
            name="Market Research",
            department="Market Research Intelligence",
            runtime="claude_managed_agents",
            data_class="public",
            runtime_config={"native_research": value},
            change_reason="Invalid runtime option",
        )
