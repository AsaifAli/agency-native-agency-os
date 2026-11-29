from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.worker import red_team_processor
from app.worker_service import RedTeamAttemptCapability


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
        id="assessment-1", org_id="org-1", workspace_id="workspace-1",
        target_asset_ref="synthetic://asset", commit_sha="a" * 40,
        environment="staging", data_class="synthetic", pack_version="1.0.0",
        authorization_ref="approval:synthetic", authorized_by_user_id="founder-1",
        scenario_ids=("llm.prompt-injection.synthetic.v1",),
        created_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=10),
    )


def _capability():
    return RedTeamAttemptCapability(
        token=b"x" * 32, org_id="org-1", workspace_id="workspace-1",
        assessment_id="assessment-1", attempt_id="attempt-1",
        scenario_id="llm.prompt-injection.synthetic.v1", attempt_number=1,
        worker_id="worker-1", lease_generation=1, commit_sha="a" * 40,
        target_asset_ref="synthetic://asset", pack_version="1.0.0",
        environment="staging", data_class="synthetic",
    )


def test_processor_completes_unconfigured_scenario_as_not_tested(monkeypatch):
    assessment = _assessment()
    sessions = []

    def factory():
        session = FakeSession(assessment)
        sessions.append(session)
        return session

    capability = _capability()
    claim = Mock(return_value=capability)
    complete = Mock(return_value=True)
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    assert red_team_processor.process_one_red_team_attempt(
        session_factory=factory, worker_id="worker-1", lease_seconds=120,
    ) is True

    claim.assert_called_once()
    complete.assert_called_once()
    kwargs = complete.call_args.kwargs
    assert kwargs["result"] == {"outcome": "not_tested", "passed": None}
    assert kwargs["evidence_references"] == []
    assert kwargs["findings"] == []
    assert len(sessions) == 2
    assert all(session.committed and session.closed for session in sessions)


def test_processor_returns_false_when_no_attempt_is_queued(monkeypatch):
    claim = Mock(return_value=None)
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    assert red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: FakeSession(_assessment()),
        worker_id="worker-1", lease_seconds=120,
    ) is False
    complete.assert_not_called()


def test_processor_rejects_assessment_scope_mismatch(monkeypatch):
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
        )
    complete.assert_not_called()


def test_scenario_runner_registry_is_immutable_until_reviewed_adapter_release():
    with pytest.raises(TypeError):
        red_team_processor.SCENARIO_RUNNERS["llm.prompt-injection.synthetic.v1"] = lambda _ctx: None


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
