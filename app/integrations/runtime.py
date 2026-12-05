from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from app.models import DataClass


@dataclass
class ExecutionRequest:
    org_id: str
    workspace_id: str
    task_id: str
    agent_id: str
    data_class: DataClass
    runtime: str = "mock"
    execution_id: str | None = None
    # Absolute OS-owned deadline persisted on the execution and shared across retries.
    deadline_at: datetime | None = None
    client_authorized: bool = False
    agent_name: str = ""
    agent_department: str = ""
    agent_instructions: str = ""
    runtime_config: dict = field(default_factory=dict)
    provider_multiagent: dict | None = None
    provider_agent_roster: dict = field(default_factory=dict)
    provider_outcome: dict | None = None
    persist_provider_event: Callable[[dict], None] | None = None
    task_title: str = ""
    task_description: str = ""
    external_run_id: str | None = None
    attempt_number: int = 1
    persist_external_run_id: Callable[[str], None] | None = None
    # Called immediately before creating a new billable Claude provider session.
    # The worker implementation persists an OS-owned reservation in its own
    # short transaction; the adapter never owns accounting state.
    reserve_provider_session: Callable[[], None] | None = None
    # Called only when the provider definitively rejects session creation.
    release_provider_session: Callable[[int], None] | None = None
    persist_resume_event: Callable[[str, str], None] | None = None
    persist_control_event: Callable[[str, str], None] | None = None
    execute_custom_tool: Callable[[str, dict, str], dict] | None = None
    prepare_mcp_session: Callable[[], dict] | None = None
    get_mcp_provider_credential: Callable[[], dict | None] | None = None
    persist_mcp_provider_credential: Callable[[str, str, str], None] | None = None
    revoke_mcp_session_credential: Callable[[str, str], None] | None = None
    mark_mcp_provider_credential_archived: Callable[[str, str], None] | None = None
    control_check: Callable[[], str | None] | None = None
    # A false result means the worker no longer owns a valid execution lease.
    lease_check: Callable[[], bool] | None = None
    request_metadata: dict = field(default_factory=dict)
    # Durable event ID for the coordinator message that stops provider workflows.
    persist_workflow_stop_event: Callable[[str], None] | None = None


@dataclass
class ExecutionResult:
    provider: str
    external_run_id: str | None
    status: str
    detail: str = ""
    usage: dict | None = None


class RuntimeExecutionError(Exception):
    """The provider completed with an unsuccessful or unusable result."""


class RuntimeNotConfiguredError(RuntimeExecutionError):
    """The requested runtime or provider configuration is unavailable."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class RuntimeTransientError(RuntimeExecutionError):
    """A retryable provider/network failure."""


class RuntimeManualReviewRequired(RuntimeExecutionError):
    """The provider paused for a tool approval or other human decision."""

    def __init__(self, message: str, *, usage: dict | None = None):
        super().__init__(message)
        self.usage = usage


class RuntimeCancelled(RuntimeExecutionError):
    """The provider acknowledged a durable OS cancellation request."""


class RuntimePaused(RuntimeExecutionError):
    """The provider acknowledged a durable OS pause request and is idle."""


class RuntimeLeaseLost(RuntimeExecutionError):
    """The provider session was interrupted after the worker lost its lease."""


class RuntimeToolRejected(Exception):
    """An OS policy or authorization gate explicitly rejected a tool call."""


class AgentRuntime(ABC):
    @abstractmethod
    def start(self, request: ExecutionRequest) -> ExecutionResult: ...


class AgentSdkRuntime(AgentRuntime):
    def start(self, request: ExecutionRequest) -> ExecutionResult:
        return ExecutionResult(
            "claude_agent_sdk", None, "not_configured",
            "Self-managed runtime adapter is not configured.",
        )
