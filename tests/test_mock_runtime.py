import pytest

from app.integrations.mock_runtime import MockRuntime
from app.integrations.runtime import (
    ExecutionRequest,
    RuntimeCancelled,
    RuntimeExecutionError,
    RuntimeManualReviewRequired,
    RuntimePaused,
    RuntimeTransientError,
)
from app.models import DataClass


def _request(data_class=DataClass.synthetic, runtime_config=None):
    return ExecutionRequest(
        org_id="org-test",
        workspace_id="workspace-test",
        task_id="task-test",
        agent_id="agent-test",
        data_class=data_class,
        runtime_config=runtime_config or {},
    )


def test_mock_runtime_returns_deterministic_success():
    result = MockRuntime().start(_request())

    assert result.provider == "mock"
    assert result.external_run_id == "mock-task-test"
    assert result.status == "succeeded"
    assert result.detail == "Mock execution completed successfully."


@pytest.mark.parametrize(
    ("scenario", "exception"),
    [
        ("transient_failure", RuntimeTransientError),
        ("permanent_failure", RuntimeExecutionError),
        ("manual_review", RuntimeManualReviewRequired),
        ("paused", RuntimePaused),
        ("cancelled", RuntimeCancelled),
    ],
)
def test_mock_runtime_injects_supported_worker_lifecycle_scenarios(scenario, exception):
    with pytest.raises(exception, match="Injected mock"):
        MockRuntime().start(_request(runtime_config={"mock_scenario": scenario}))


def test_mock_runtime_rejects_unknown_scenarios():
    with pytest.raises(RuntimeExecutionError, match="not supported"):
        MockRuntime().start(_request(runtime_config={"mock_scenario": "arbitrary"}))


def test_mock_runtime_rejects_non_synthetic_data():
    with pytest.raises(RuntimeExecutionError, match="synthetic data"):
        MockRuntime().start(_request(data_class=DataClass.public))



def test_mock_runtime_uses_execution_id_for_stable_execution_identity():
    request = _request()
    request.execution_id = "execution-123"

    result = MockRuntime().start(request)

    assert result.external_run_id == "mock-execution-123"


def test_mock_runtime_rejects_non_object_configuration():
    request = _request()
    request.runtime_config = ["succeeded"]

    with pytest.raises(RuntimeExecutionError, match="configuration"):
        MockRuntime().start(request)


def test_mock_runtime_rejects_missing_execution_and_task_identity():
    request = _request()
    request.task_id = ""

    with pytest.raises(RuntimeExecutionError, match="requires an execution"):
        MockRuntime().start(request)
