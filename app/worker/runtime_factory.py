from app.integrations.managed_agents import ManagedAgentsRuntime
from app.integrations.mock_runtime import MockRuntime
from app.integrations.sandbox_runtime import SandboxRuntime
from app.integrations.runtime import AgentRuntime, RuntimeNotConfiguredError
from app.integrations.runtime_registry import is_runtime_available


def get_runtime(runtime_name: str) -> AgentRuntime:
    """Return a runtime explicitly enabled for this environment."""
    if not is_runtime_available(runtime_name):
        raise RuntimeNotConfiguredError(
            f"Runtime '{runtime_name}' is not enabled in this environment."
        )
    if runtime_name == "sandbox":
        return SandboxRuntime()
    if runtime_name == "mock":
        return MockRuntime()
    if runtime_name == "claude_managed_agents":
        return ManagedAgentsRuntime()
    raise RuntimeNotConfiguredError(
        f"Runtime '{runtime_name}' has no worker adapter."
    )
