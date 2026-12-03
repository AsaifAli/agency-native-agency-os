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


@pytest.mark.parametrize("data_class", ["commercial", "confidential", "regulated"])
def test_agent_version_api_schema_rejects_native_research_for_ineligible_data_class(data_class):
    from app.agent_registry_schemas import AgentVersionCreate

    with pytest.raises(ValueError, match="public or synthetic"):
        AgentVersionCreate(
            name="Research Agent",
            department="Market Research Intelligence",
            runtime="claude_managed_agents",
            data_class=data_class,
            runtime_config={"native_research": True},
            change_reason="Reject ineligible data classification",
        )


def test_agent_version_snapshot_rejects_native_research_for_ineligible_data_class():
    from app.agent_registry_service import _snapshot
    from app.models import DataClass

    with pytest.raises(ValueError, match="public or synthetic"):
        _snapshot(
            name="Research Agent",
            department="Market Research Intelligence",
            instructions="Research public sources.",
            runtime="claude_managed_agents",
            data_class=DataClass.commercial,
            runtime_config={"native_research": True},
        )



def test_managed_agents_accepts_only_reviewed_pinned_skills():
    from app.skills_registry import get_skill

    skill = get_skill("claude-runtime-engineering")
    custom = {
        "type": "custom", "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
        "version": "skver_01AbCdEfGhIjKlMnOpQrStUv",
        "catalog_name": skill["name"], "content_sha256": skill["content_sha256"],
    }
    anthropic = {"type": "anthropic", "skill_id": "pdf", "version": "20251013"}
    assert validate_runtime_config("claude_managed_agents", {"skills": [custom, anthropic]})["skills"] == [custom, anthropic]


def test_managed_agents_rejects_unpinned_or_unreviewed_skills():
    with pytest.raises(ValueError, match="pinned"):
        validate_runtime_config("claude_managed_agents", {"skills": [{"type": "anthropic", "skill_id": "pdf"}]})
    with pytest.raises(ValueError, match="reviewed OS skill"):
        validate_runtime_config("claude_managed_agents", {"skills": [{
            "type": "custom", "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
            "version": "skver_01AbCdEfGhIjKlMnOpQrStUv",
            "catalog_name": "not-in-catalog", "content_sha256": "0" * 64,
        }]})


def test_managed_agents_rejects_skill_content_drift():
    from app.skills_registry import get_skill

    skill = get_skill("claude-runtime-engineering")
    with pytest.raises(ValueError, match="differs from its reviewed"):
        validate_runtime_config("claude_managed_agents", {"skills": [{
            "type": "custom", "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
            "version": "skver_01AbCdEfGhIjKlMnOpQrStUv",
            "catalog_name": skill["name"], "content_sha256": "0" * 64,
        }]})


def test_managed_agents_rejects_duplicate_or_excessive_skills():
    one = {"type": "anthropic", "skill_id": "pdf", "version": "20251013"}
    with pytest.raises(ValueError, match="unique"):
        validate_runtime_config("claude_managed_agents", {"skills": [one, one]})
    with pytest.raises(ValueError, match="at most 20"):
        validate_runtime_config("claude_managed_agents", {"skills": [one] * 21})


def test_custom_skills_require_public_or_synthetic_agent_data():
    from app.agent_registry_service import _snapshot
    from app.models import DataClass
    from app.skills_registry import get_skill

    skill = get_skill("claude-runtime-engineering")
    with pytest.raises(ValueError, match="public or synthetic"):
        _snapshot(
            name="Research Agent", department="Research", instructions="Use reviewed skills.",
            runtime="claude_managed_agents", data_class=DataClass.commercial,
            runtime_config={"skills": [{
                "type": "custom", "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
                "version": "skver_01AbCdEfGhIjKlMnOpQrStUv",
                "catalog_name": skill["name"], "content_sha256": skill["content_sha256"],
            }]},
        )



@pytest.mark.parametrize("provider_id", ["agent", "agent spaces", "agent/escape", "", None])
def test_managed_agents_rejects_invalid_per_agent_provider_id(provider_id):
    with pytest.raises(ValueError, match="provider_agent_id"):
        validate_runtime_config("claude_managed_agents", {"provider_agent_id": provider_id})


def test_managed_agents_accepts_per_agent_provider_id():
    assert validate_runtime_config("claude_managed_agents", {
        "provider_agent_id": "agent_specialist_01",
    }) == {"provider_agent_id": "agent_specialist_01"}



def test_multiagent_config_requires_pinned_os_agent_versions():
    from app.managed_agent_orchestration import validate_multiagent_config

    with pytest.raises(ValueError, match="pin an OS Agent"):
        validate_multiagent_config({"subagents": [{"agent_id": "not-a-uuid", "version_id": "also-not"}]})


def test_multiagent_config_validates_predefined_agents_and_advisor():
    from app.managed_agent_orchestration import validate_multiagent_config

    value = validate_multiagent_config({
        "subagents": [{
            "agent_id": "12345678-1234-1234-1234-123456789abc",
            "version_id": "abcdefab-cdef-abcd-efab-cdefabcdefab",
        }],
        "workflows": [],
        "advisor_model": "claude-opus-5-5",
    })
    assert value["subagents"][0]["agent_id"] == "12345678-1234-1234-1234-123456789abc"
    assert value["advisor_model"] == "claude-opus-5-5"


def test_multiagent_config_rejects_unbounded_or_empty_roster():
    from app.managed_agent_orchestration import validate_multiagent_config

    entry = {"agent_id": "12345678-1234-1234-1234-123456789abc", "version_id": "abcdefab-cdef-abcd-efab-cdefabcdefab"}
    with pytest.raises(ValueError, match="at most 20"):
        validate_multiagent_config({"subagents": [entry] * 21})
    with pytest.raises(ValueError, match="at least one"):
        validate_multiagent_config({"subagents": [], "workflows": []})
