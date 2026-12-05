"""Deterministic local runtime for worker lifecycle and failure-injection tests.

This runtime performs no external calls and processes no client content. Scenario
selection is restricted to an explicit, non-secret runtime_config field so tests
can exercise the same worker recovery paths without provider credentials.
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
        if request.data_class.value != "synthetic":
            raise RuntimeExecutionError(
                "Mock runtime accepts synthetic data only."
            )
        config = request.runtime_config or {}
        scenario = config.get("mock_scenario", "succeeded")
        if scenario not in self._SCENARIOS:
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
        return ExecutionResult(
            provider="mock",
            external_run_id=f"mock-{request.task_id}",
            status="succeeded",
            detail="Mock execution completed successfully.",
        )
