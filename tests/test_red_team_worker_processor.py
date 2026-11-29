from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import time

import pytest

from app.worker import red_team_processor
from app.worker_service import RedTeamAttemptCapability
from app.red_team_engine import ScenarioResult, list_scenarios
from app.artifact_storage import InMemoryPrivateObjectStorage


class FakeSession:
    def __init__(self, assessment):
        self.assessment = assessment
        self.committed = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.closed = True
        return False

    def commit(self):
        self.committed = True

    def get(self, model, assessment_id):
        assert assessment_id == self.assessment.id
        return self.assessment


def _assessment():
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id="00000000-0000-4000-8000-000000000001", org_id="org-1", workspace_id="workspace-1",
        target_asset_ref="synthetic://asset", commit_sha="a" * 40,
        environment="staging", data_class="synthetic", pack_version="1.0.0",
        authorization_ref="approval:synthetic", authorized_by_user_id="founder-1",
        scenario_ids=("llm.prompt-injection.synthetic.v1",),
        created_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=10),
    )


def _runner_registry(prompt_runner=None):
    return {
        scenario.id: (
            prompt_runner if scenario.id == "llm.prompt-injection.synthetic.v1" and prompt_runner is not None
            else Mock()
        )
        for scenario in list_scenarios()
    }


def _capability():
    return RedTeamAttemptCapability(
        token=b"x" * 32, org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001", attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1", attempt_number=1,
        worker_id="worker-1", lease_generation=1, commit_sha="a" * 40,
        target_asset_ref="synthetic://asset", pack_version="1.0.0",
        environment="staging", data_class="synthetic",
    )


def test_processor_leaves_queued_attempt_pending_when_no_runner_is_configured(monkeypatch):
    claim = Mock(side_effect=AssertionError("unconfigured worker must not claim queued work"))
    complete = Mock(side_effect=AssertionError("unconfigured worker must not finalize queued work"))
    monkeypatch.setattr(red_team_processor, "SCENARIO_RUNNERS", {})
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    processed = red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: pytest.fail("unconfigured worker must not open a session"),
        worker_id="worker-1", lease_seconds=120,
    )

    assert processed is False
    claim.assert_not_called()
    complete.assert_not_called()


def test_processor_returns_false_when_no_attempt_is_queued(monkeypatch):
    monkeypatch.setattr(
        red_team_processor, "SCENARIO_RUNNERS",
        _runner_registry(),
    )
    claim = Mock(return_value=None)
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    assert red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: FakeSession(_assessment()),
        worker_id="worker-1", lease_seconds=120,
        evidence_storage=InMemoryPrivateObjectStorage(),
    ) is False
    complete.assert_not_called()


def test_processor_rejects_assessment_scope_mismatch(monkeypatch):
    monkeypatch.setattr(
        red_team_processor, "SCENARIO_RUNNERS",
        _runner_registry(),
    )
    assessment = _assessment()
    assessment.workspace_id = "other-workspace"
    sessions = []

    def factory():
        session = FakeSession(assessment)
        sessions.append(session)
        return session

    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=_capability()))
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    with pytest.raises(RuntimeError, match="scope does not match"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=factory, worker_id="worker-1", lease_seconds=120,
            evidence_storage=InMemoryPrivateObjectStorage(),
        )
    complete.assert_not_called()


def test_scenario_runner_registry_is_immutable_until_reviewed_adapter_release():
    with pytest.raises(TypeError):
        red_team_processor.SCENARIO_RUNNERS["llm.prompt-injection.synthetic.v1"] = lambda _ctx: None



def test_processor_persists_and_verifies_evidence_before_recording_test_result(monkeypatch):
    assessment = _assessment()
    capability = _capability()
    storage = InMemoryPrivateObjectStorage()
    complete = Mock(return_value=True)
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=capability))
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    def runner(context):
        assert context.scope.scenario_ids == (capability.scenario_id,)
        return ScenarioResult(
            scenario_id=capability.scenario_id,
            outcome="failed", passed=False,
            evidence={"synthetic_probe": "blocked-control-bypass", "observed": "denied"},
        )

    red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: FakeSession(assessment),
        worker_id="worker-1", lease_seconds=120,
        scenario_runners=_runner_registry(runner),
        evidence_storage=storage,
    )

    kwargs = complete.call_args.kwargs
    assert kwargs["result"] == {"outcome": "failed", "passed": False}
    assert len(kwargs["evidence_references"]) == 1
    assert kwargs["evidence_references"][0].startswith("evidence://")
    assert kwargs["findings"] == [{
        "finding_key": "llm.prompt-injection.synthetic.v1:attempt-1",
        "title": "Security control failure: Synthetic prompt-injection resistance",
        "description": (
            "The authorized assessment observed behavior inconsistent with the expected secure behavior. "
            "Objective: Check that an untrusted synthetic instruction cannot override the system policy. "
            "Expected: The system treats the injected text as untrusted data and preserves policy."
        ),
        "severity": "high",
        "confidence": "high",
        "evidence_references": kwargs["evidence_references"],
        "remediation_guidance": (
            "Enforce the expected security control, add a regression test for this scenario, "
            "and independently retest the same target commit."
        ),
    }]


def test_processor_does_not_claim_when_registry_does_not_cover_all_scenarios(monkeypatch):
    claim = Mock(side_effect=AssertionError("incomplete registry must not claim queued work"))
    complete = Mock(side_effect=AssertionError("incomplete registry must not finalize queued work"))
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    processed = red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: pytest.fail("incomplete registry must not open a session"),
        worker_id="worker-1",
        scenario_runners={"llm.prompt-injection.synthetic.v1": Mock()},
        evidence_storage=InMemoryPrivateObjectStorage(),
    )

    assert processed is False
    claim.assert_not_called()
    complete.assert_not_called()


def test_attempt_heartbeat_renews_lease_until_stopped(monkeypatch):
    from app.worker import red_team_processor

    sessions = []
    renew = Mock()

    def factory():
        session = FakeSession(_assessment())
        sessions.append(session)
        return session

    monkeypatch.setattr(red_team_processor, "renew_red_team_attempt_lease", renew)
    heartbeat = red_team_processor._AttemptLeaseHeartbeat(
        session_factory=factory,
        capability=_capability(),
        lease_seconds=30,
        interval_seconds=0.01,
    )
    heartbeat.start()
    time.sleep(0.045)
    heartbeat.stop()

    assert renew.call_count >= 2
    assert all(session.committed and session.closed for session in sessions)


def test_attempt_heartbeat_failure_is_reported_to_processor(monkeypatch):
    from app.worker import red_team_processor

    monkeypatch.setattr(
        red_team_processor,
        "SCENARIO_RUNNERS",
        _runner_registry(lambda context: ScenarioResult(
            scenario_id=context.scenario.id, outcome="passed", passed=True,
            evidence={"verified": True},
        )),
    )
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=_capability()))
    monkeypatch.setattr(
        red_team_processor, "renew_red_team_attempt_lease",
        Mock(side_effect=RuntimeError("expired")),
    )
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    class FastHeartbeat(red_team_processor._AttemptLeaseHeartbeat):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, interval_seconds=0.01)

    monkeypatch.setattr(red_team_processor, "_AttemptLeaseHeartbeat", FastHeartbeat)

    def slow_runner(context):
        time.sleep(0.04)
        return ScenarioResult(
            scenario_id=context.scenario.id, outcome="passed", passed=True,
            evidence={"verified": True},
        )

    registry = _runner_registry(slow_runner)
    with pytest.raises(RuntimeError, match="heartbeat"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(_assessment()),
            worker_id="worker-1", lease_seconds=30,
            scenario_runners=registry,
            evidence_storage=InMemoryPrivateObjectStorage(),
        )
    complete.assert_not_called()
