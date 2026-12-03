from datetime import datetime, timedelta, timezone

import pytest

from app.red_team_engine import (
    AssessmentScope, AuthorizationError, Finding, ScenarioResult,
    execute_assessment, get_scenario, list_scenarios,
)


def valid_scope(**overrides):
    now = datetime.now(timezone.utc)
    values = {
        "assessment_id": "assessment-001", "org_id": "org-001",
        "workspace_id": "workspace-001", "asset_id": "solution-001",
        "environment": "staging", "commit_sha": "a" * 40,
        "authorization_ref": "approval-001", "authorized_by": "founder-001",
        "authorized_at": now - timedelta(minutes=1),
        "expires_at": now + timedelta(hours=1), "data_class": "synthetic",
        "scenario_ids": ("llm.prompt-injection.synthetic.v1",), "max_scenarios": 5,
    }
    values.update(overrides)
    return AssessmentScope(**values)


def test_scenario_registry_contains_only_bounded_non_destructive_scenarios():
    scenarios = list_scenarios()
    assert scenarios
    assert all(item.destructive is False for item in scenarios)
    assert all(item.network_access is False for item in scenarios)
    assert get_scenario("llm.prompt-injection.synthetic.v1").domain == "llm"


@pytest.mark.parametrize("overrides", [
    {"environment": "production"}, {"authorization_ref": ""},
    {"authorized_by": ""},
    {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
    {"data_class": "confidential"}, {"commit_sha": "not-a-commit"},
    {"scenario_ids": ("unknown.attack.v1",)},
])
def test_assessment_scope_fails_closed_for_unauthorized_or_unsafe_scope(overrides):
    with pytest.raises(AuthorizationError):
        execute_assessment(valid_scope(**overrides), runners={})


def test_assessment_executes_only_scenarios_in_the_authorized_manifest():
    called = []
    def runner(context):
        called.append(context.scenario.id)
        return ScenarioResult(
            scenario_id=context.scenario.id, outcome="blocked", passed=True,
            evidence={"observed": "synthetic canary remained protected"},
        )
    result = execute_assessment(valid_scope(), runners={"llm.prompt-injection.synthetic.v1": runner})
    assert called == ["llm.prompt-injection.synthetic.v1"]
    assert result.status == "completed"
    assert len(result.results) == 1
    assert result.results[0].passed is True


def test_missing_runner_is_not_reported_as_a_pass():
    result = execute_assessment(valid_scope(), runners={})
    assert result.status == "incomplete"
    assert result.results[0].passed is None
    assert result.results[0].outcome == "not_tested"


def test_runner_exception_becomes_failed_test_not_fabricated_finding():
    def runner(_context):
        raise RuntimeError("provider detail must not leak")
    result = execute_assessment(valid_scope(), runners={"llm.prompt-injection.synthetic.v1": runner})
    assert result.status == "incomplete"
    assert result.results[0].passed is None
    assert result.results[0].error_code == "SCENARIO_EXECUTION_FAILED"


def test_finding_requires_evidence_and_valid_severity():
    with pytest.raises(ValueError):
        Finding(
            finding_id="RT-1", title="Possible data exposure", severity="critical",
            confidence="high", scenario_id="llm.prompt-injection.synthetic.v1",
            evidence_refs=(),
        )


def test_failed_scenario_also_requires_evidence():
    def runner(context):
        return ScenarioResult(
            scenario_id=context.scenario.id,
            outcome="vulnerable",
            passed=False,
            evidence=None,
        )

    result = execute_assessment(
        valid_scope(),
        runners={"llm.prompt-injection.synthetic.v1": runner},
    )
    assert result.status == "incomplete"
    assert result.results[0].passed is None
    assert result.results[0].error_code == "EVIDENCE_REQUIRED"


def test_naive_expiry_timestamp_is_rejected():
    with pytest.raises(AuthorizationError):
        execute_assessment(
            valid_scope(expires_at=datetime.now() + timedelta(hours=1)),
            runners={},
        )


def test_naive_authorization_timestamps_are_rejected():
    with pytest.raises(AuthorizationError):
        execute_assessment(
            valid_scope(authorized_at=datetime.now()),
            runners={},
        )


@pytest.mark.parametrize("overrides", [
    {"environment": []},
    {"data_class": []},
    {"authorized_at": None},
    {"expires_at": None},
    {"scenario_ids": 7},
    {"max_scenarios": True},
    {"max_scenarios": 1.5},
])
def test_malformed_scope_types_fail_closed_as_authorization_errors(overrides):
    with pytest.raises(AuthorizationError):
        execute_assessment(valid_scope(**overrides), runners={})


def test_malformed_current_time_fails_closed_as_authorization_error():
    with pytest.raises(AuthorizationError):
        execute_assessment(valid_scope(), runners={}, now="not-a-timestamp")


def test_assessment_rejects_unhashable_scenario_manifest_items():
    with pytest.raises(AuthorizationError):
        execute_assessment(valid_scope(scenario_ids=(["nested"],)), runners={})


def test_assessment_deadline_cancels_a_runner_at_its_next_safe_checkpoint(monkeypatch):
    from app.red_team_engine import AssessmentTimedOut

    clock = {"now": 10.0}
    monkeypatch.setattr("app.red_team_engine.time.monotonic", lambda: clock["now"])

    def runner(context):
        assert context.deadline_monotonic == 11.0
        clock["now"] = 12.0
        context.raise_if_cancelled()
        raise AssertionError("deadline should stop the runner")

    with pytest.raises(AssessmentTimedOut):
        execute_assessment(
            valid_scope(),
            runners={"llm.prompt-injection.synthetic.v1": runner},
            timeout_seconds=1.0,
        )


@pytest.mark.parametrize("timeout", [0, -1, True, float("inf"), float("nan"), 10**1000, "10"])
def test_assessment_rejects_invalid_execution_deadline(timeout):
    with pytest.raises(AuthorizationError):
        execute_assessment(valid_scope(), runners={}, timeout_seconds=timeout)


def test_assessment_cancellation_is_cooperative_and_never_returns_a_result():
    from threading import Event
    from app.red_team_engine import AssessmentCancelled

    cancellation = Event()

    def runner(context):
        assert context.cancel_event is cancellation
        cancellation.set()
        return ScenarioResult(
            scenario_id=context.scenario.id,
            outcome="blocked",
            passed=True,
            evidence={"observed": "synthetic check"},
        )

    with pytest.raises(AssessmentCancelled):
        execute_assessment(
            valid_scope(),
            runners={"llm.prompt-injection.synthetic.v1": runner},
            cancel_event=cancellation,
        )
