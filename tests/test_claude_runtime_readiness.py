"""Configuration readiness tests for the Claude Managed Agents adapter."""
from types import SimpleNamespace

from app.integrations.runtime_registry import runtime_readiness


def test_claude_readiness_reports_missing_fields_without_leaking_secret():
    config = SimpleNamespace(
        claude_managed_agents_enabled=True,
        anthropic_api_key=None,
        claude_managed_agent_id="",
        claude_managed_environment_id="",
        claude_managed_webhooks_enabled=False,
        claude_managed_webhook_secret=None,
        claude_managed_webhook_org_id="",
        claude_managed_webhook_workspace_id="",
        claude_managed_webhook_provider_org_id="",
        claude_managed_webhook_provider_workspace_id="",
        claude_managed_mcp_enabled=False,
        claude_managed_mcp_public_base_url="",
        claude_managed_mcp_vault_id="",
    )
    result = runtime_readiness(config)
    assert result["enabled"] is False
    assert set(result["missing_requirements"]) == {
        "api_key_present", "agent_id_present", "environment_id_present",
    }
    assert "anthropic_api_key" not in result
    assert result["provider_verified"] is False
