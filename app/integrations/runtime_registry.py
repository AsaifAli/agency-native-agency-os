"""Single source of truth for runtimes enabled in this environment.

The mock runtime is limited to explicitly enabled development/test use.
Managed Agents requires an explicit feature flag plus complete provider
configuration; it is never enabled merely because an API key exists.
"""
from app.config import settings


def enabled_runtime_names(config=settings) -> frozenset[str]:
    enabled: set[str] = set()
    environment = str(config.app_env).strip().lower()

    if (
        environment in {"development", "test"}
        and config.mock_runtime_enabled is True
    ):
        enabled.add("mock")

    if (
        getattr(config, "sandbox_runtime_enabled", False) is True
        and bool(getattr(config, "sandbox_controller_url", ""))
        and getattr(config, "sandbox_broker_auth_configured", False) is True
        and (
            getattr(config, "process_role", "") != "worker"
            or len(getattr(config, "sandbox_hmac_secret", "") or "") >= 32
        )
    ):
        enabled.add("sandbox")

    if (
        config.claude_managed_agents_enabled is True
        and bool(config.anthropic_api_key)
        and bool(config.claude_managed_agent_id)
        and bool(config.claude_managed_environment_id)
    ):
        enabled.add("claude_managed_agents")

    return frozenset(enabled)


def is_runtime_available(runtime_name: str, config=settings) -> bool:
    return (
        isinstance(runtime_name, str)
        and runtime_name in enabled_runtime_names(config)
    )



def runtime_readiness(config=settings) -> dict:
    """Return safe configuration readiness without exposing credentials or calling providers."""
    checks = {
        "feature_enabled": config.claude_managed_agents_enabled is True,
        "api_key_present": bool(config.anthropic_api_key),
        "agent_id_present": bool(config.claude_managed_agent_id),
        "environment_id_present": bool(config.claude_managed_environment_id),
    }
    missing = [name for name, ready in checks.items() if not ready]
    return {
        "runtime": "claude_managed_agents",
        "enabled": not missing,
        "checks": checks,
        "missing_requirements": missing,
        "webhooks_configured": bool(
            config.claude_managed_webhooks_enabled
            and config.claude_managed_webhook_secret
            and config.claude_managed_webhook_org_id
            and config.claude_managed_webhook_workspace_id
            and config.claude_managed_webhook_provider_org_id
            and config.claude_managed_webhook_provider_workspace_id
        ),
        "mcp_configured": bool(
            config.claude_managed_mcp_enabled
            and config.claude_managed_mcp_public_base_url
            and config.claude_managed_mcp_vault_id
        ) if hasattr(config, "claude_managed_mcp_vault_id") else False,
        "provider_verified": False,
    }
