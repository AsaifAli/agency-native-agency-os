"""Deterministic local runtime for worker lifecycle and failure-injection tests.

This adapter performs no external calls and accepts synthetic data only. Scenario
selection is an explicit, validated runtime_config field so the same worker
lifecycle can be exercised without provider credentials.
"""
from app.integrations.runtime import (
    AgentRuntime,
    ExecutionRequest,
    ExecutionResult,
    RuntimeCancelled,
    RuntimeExecutionError,
    RuntimeManualReviewRequired,
    RuntimePaused,
    RuntimeTransientError,
)


class MockRuntime(AgentRuntime):
    """Deterministic runtime with bounded lifecycle failure scenarios."""

    _SCENARIOS = frozenset({
        "succeeded",
        "transient_failure",
        "permanent_failure",
        "manual_review",
        "paused",
        "cancelled",
    })

    def start(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request, ExecutionRequest):
            raise RuntimeExecutionError("Mock runtime requires an ExecutionRequest.")
        data_class = getattr(request.data_class, "value", request.data_class)
        if data_class != "synthetic":
            raise RuntimeExecutionError("Mock runtime accepts synthetic data only.")
        config = request.runtime_config
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise RuntimeExecutionError("Mock runtime configuration must be an object.")
        scenario = config.get("mock_scenario", "succeeded")
        if not isinstance(scenario, str) or scenario not in self._SCENARIOS:
            raise RuntimeExecutionError("Mock runtime scenario is not supported.")
        if scenario == "transient_failure":
            raise RuntimeTransientError("Injected mock transient failure.")
        if scenario == "permanent_failure":
            raise RuntimeExecutionError("Injected mock permanent failure.")
        if scenario == "manual_review":
            raise RuntimeManualReviewRequired("Injected mock approval pause.")
        if scenario == "paused":
            raise RuntimePaused("Injected mock pause.")
        if scenario == "cancelled":
            raise RuntimeCancelled("Injected mock cancellation.")
        # The OS execution ID is stable across retries; task IDs are not unique
        # execution identities and can collide when a task is re-run.
        run_identity = request.execution_id or request.task_id
        if not isinstance(run_identity, str) or not run_identity.strip():
            raise RuntimeExecutionError("Mock runtime requires an execution or task ID.")
        return ExecutionResult(
            provider="mock",
            external_run_id=f"mock-{run_identity}",
            status="succeeded",
            detail="Mock execution completed successfully.",
        )
