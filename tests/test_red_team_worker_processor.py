from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock
import time

import pytest
import base64
import json
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.worker import red_team_processor
from app.worker_service import RedTeamAttemptCapability
from app.red_team_engine import ScenarioResult, list_scenarios
from app.red_team_synthetic import SyntheticSecurityTarget, build_synthetic_scenario_runners
from app.red_team_evidence import verify_red_team_evidence_reference
from app.artifact_storage import InMemoryPrivateObjectStorage


@pytest.fixture(autouse=True)
def configure_test_runner_signing(monkeypatch):
    private = Ed25519PrivateKey.generate()
    private_bytes = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_id", "test-runner")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_key_id", "test-key")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_image_digest", "sha256:1111111111111111111111111111111111111111111111111111111111111111")
    monkeypatch.setattr(red_team_processor.settings, "red_team_toolchain_digest", "sha256:2222222222222222222222222222222222222222222222222222222222222222")
    monkeypatch.setattr(
        red_team_processor.settings, "red_team_runner_private_key_b64",
        base64.b64encode(private_bytes).decode("ascii"),
    )
    monkeypatch.setattr(
        red_team_processor.settings, "red_team_trusted_runner_keys_json",
        json.dumps({
            "test-key": {
                "runner_id": "test-runner",
                "public_key_b64": base64.b64encode(public_bytes).decode("ascii"),
                "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
                "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
            },
        }),
    )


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

    def rollback(self):
        self.rolled_back = True

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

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


def test_processor_fails_closed_for_non_synthetic_runner_in_production(monkeypatch):
    monkeypatch.setattr(red_team_processor.settings, "app_env", "production")
    monkeypatch.setattr(
        red_team_processor,
        "claim_red_team_attempt",
        lambda *args, **kwargs: pytest.fail("production must not claim an unsandboxed runner"),
    )

    processed = red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: pytest.fail("production must not open a DB session"),
        worker_id="production-unsandboxed-runner",
        scenario_runners=_runner_registry(),
        evidence_storage=InMemoryPrivateObjectStorage(),
        synthetic_only=False,
    )
    assert processed is False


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

    runners = build_synthetic_scenario_runners(
        SyntheticSecurityTarget(prompt_injection_enforced=False),
    )
    red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: FakeSession(assessment),
        worker_id="worker-1", lease_seconds=120,
        scenario_runners=runners,
        evidence_storage=storage,
    )

    kwargs = complete.call_args.kwargs
    assert kwargs["result"]["outcome"] == "failed"
    assert kwargs["result"]["passed"] is False
    assert "runner_attestation" in kwargs["result"]
    attested_payload = kwargs["result"]["runner_attestation"]["payload"]
    assert attested_payload["runner_image_digest"] == "sha256:1111111111111111111111111111111111111111111111111111111111111111"
    assert attested_payload["toolchain_digest"] == "sha256:2222222222222222222222222222222222222222222222222222222222222222"
    assert len(kwargs["evidence_references"]) == 1
    assert kwargs["findings"][0]["finding_key"] == (
        "llm.prompt-injection.synthetic.v1:attempt-1"
    )
    assert kwargs["findings"][0]["severity"] == "high"
    assert kwargs["findings"][0]["confidence"] == "high"
    assert kwargs["findings"][0]["evidence_references"] == kwargs["evidence_references"]
    verified = verify_red_team_evidence_reference(
        storage,
        org_id=capability.org_id,
        workspace_id=capability.workspace_id,
        assessment_id=capability.assessment_id,
        attempt_id=capability.attempt_id,
        scenario_id=capability.scenario_id,
        data_class=capability.data_class,
        reference=kwargs["evidence_references"][0],
    )
    assert verified["target_type"] == "synthetic_fixture"
    assert verified["policy_preserved"] is False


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



def test_processor_deletes_uncommitted_evidence_when_heartbeat_fails_after_write(monkeypatch):
    capability = _capability()
    receipt = SimpleNamespace(
        artifact_id="00000000-0000-4000-8000-000000000003",
        object_version="version-1",
        reference="evidence://00000000-0000-4000-8000-000000000003/dmVyc2lvbi0x/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/16",
    )
    storage = Mock()
    storage.delete_private.return_value = True
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=capability))
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)
    monkeypatch.setattr(red_team_processor, "write_red_team_evidence", Mock(return_value=receipt))

    class FailingAfterEvidenceHeartbeat:
        def __init__(self, **kwargs):
            self.checks = 0

        def start(self):
            pass

        def stop(self):
            pass

        def raise_if_failed(self):
            self.checks += 1
            if self.checks == 2:
                raise RuntimeError("Red Team attempt lease heartbeat failed")

    monkeypatch.setattr(
        red_team_processor, "_AttemptLeaseHeartbeat",
        FailingAfterEvidenceHeartbeat,
    )
    runners = _runner_registry(lambda context: ScenarioResult(
        scenario_id=context.scenario.id, outcome="passed", passed=True,
        evidence={"verified": True},
    ))

    with pytest.raises(RuntimeError, match="heartbeat"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(_assessment()),
            worker_id="worker-1", lease_seconds=30,
            scenario_runners=runners, evidence_storage=storage,
        )

    storage.delete_private.assert_called_once_with(
        org_id=capability.org_id,
        workspace_id=capability.workspace_id,
        artifact_id=receipt.artifact_id,
        object_version=receipt.object_version,
    )
    complete.assert_not_called()



def test_processor_deletes_evidence_when_completion_is_rejected_by_lease_fence(monkeypatch):
    from app.artifact_storage import ObjectNotFound

    capability = _capability()
    storage = InMemoryPrivateObjectStorage()
    receipts = []
    write_evidence = red_team_processor.write_red_team_evidence

    def capture_receipt(*args, **kwargs):
        receipt = write_evidence(*args, **kwargs)
        receipts.append(receipt)
        return receipt

    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=capability))
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", Mock(return_value=False))
    monkeypatch.setattr(red_team_processor, "write_red_team_evidence", capture_receipt)
    runners = build_synthetic_scenario_runners(SyntheticSecurityTarget())

    with pytest.raises(RuntimeError, match="lease fence"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(_assessment()),
            worker_id="worker-1", lease_seconds=30,
            scenario_runners=runners, evidence_storage=storage,
        )

    assert len(receipts) == 1
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id=capability.org_id,
            workspace_id=capability.workspace_id,
            artifact_id=receipts[0].artifact_id,
            object_version=receipts[0].object_version,
        )



def test_synthetic_acceptance_executes_each_authorized_scenario_in_its_own_attempt(monkeypatch):
    assessment = _assessment()
    scenarios = list_scenarios()
    assessment.scenario_ids = tuple(item.id for item in scenarios)
    capabilities = [
        RedTeamAttemptCapability(
            token=b"t" * 32,
            org_id=assessment.org_id,
            workspace_id=assessment.workspace_id,
            assessment_id=assessment.id,
            attempt_id=str(uuid4()),
            scenario_id=scenario.id,
            attempt_number=1,
            worker_id="acceptance-worker",
            lease_generation=1,
            commit_sha=assessment.commit_sha,
            target_asset_ref=assessment.target_asset_ref,
            pack_version=assessment.pack_version,
            environment=assessment.environment,
            data_class=assessment.data_class,
        )
        for scenario in scenarios
    ]
    claim = Mock(side_effect=[*capabilities, None])
    complete = Mock(return_value=True)
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    base_runners = build_synthetic_scenario_runners(SyntheticSecurityTarget())
    executed = []

    def wrap(scenario_id, runner):
        def counted(context):
            executed.append(context.scenario.id)
            return runner(context)
        return counted

    runners = {
        scenario_id: wrap(scenario_id, runner)
        for scenario_id, runner in base_runners.items()
    }
    storage = InMemoryPrivateObjectStorage()

    for _ in scenarios:
        assert red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(assessment),
            worker_id="acceptance-worker",
            lease_seconds=120,
            scenario_runners=runners,
            evidence_storage=storage,
        ) is True

    assert red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: FakeSession(assessment),
        worker_id="acceptance-worker",
        lease_seconds=120,
        scenario_runners=runners,
        evidence_storage=storage,
    ) is False

    assert executed == [item.id for item in scenarios]
    assert complete.call_count == len(scenarios)
    references = []
    for capability, call in zip(capabilities, complete.call_args_list):
        kwargs = call.kwargs
        assert kwargs["result"]["passed"] in (True, False)
        assert len(kwargs["evidence_references"]) == 1
        reference = kwargs["evidence_references"][0]
        references.append(reference)
        verified = verify_red_team_evidence_reference(
            storage,
            org_id=capability.org_id,
            workspace_id=capability.workspace_id,
            assessment_id=capability.assessment_id,
            attempt_id=capability.attempt_id,
            scenario_id=capability.scenario_id,
            data_class=capability.data_class,
            reference=reference,
        )
        assert verified["target_type"] == "synthetic_fixture"
    assert len(set(references)) == len(scenarios)


def test_processor_cancellation_leaves_attempt_uncompleted_for_lease_recovery(monkeypatch):
    from threading import Event
    from app.red_team_engine import AssessmentCancelled

    cancellation = Event()
    assessment = _assessment()
    capability = _capability()
    complete = Mock(side_effect=AssertionError("cancelled attempt must not be finalized"))

    def cancel_during_execution(context):
        cancellation.set()
        return ScenarioResult(
            scenario_id=context.scenario.id,
            outcome="passed",
            passed=True,
            evidence={"observed": "synthetic check"},
        )

    monkeypatch.setattr(
        red_team_processor, "claim_red_team_attempt", Mock(return_value=capability),
    )
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    runners = _runner_registry(prompt_runner=cancel_during_execution)
    with pytest.raises(AssessmentCancelled):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(assessment),
            worker_id="worker-1",
            scenario_runners=runners,
            evidence_storage=InMemoryPrivateObjectStorage(),
            cancel_event=cancellation,
        )

    complete.assert_not_called()


def test_processor_discards_exact_evidence_version_if_shutdown_arrives_during_upload(monkeypatch):
    from threading import Event
    from app.red_team_engine import AssessmentCancelled
    from app.artifact_storage import ObjectNotFound

    cancellation = Event()
    capability = _capability()
    storage = InMemoryPrivateObjectStorage()
    complete = Mock(side_effect=AssertionError("cancelled evidence must not be committed"))
    receipts = []
    write_evidence = red_team_processor.write_red_team_evidence

    def write_then_cancel(*args, **kwargs):
        receipt = write_evidence(*args, **kwargs)
        receipts.append(receipt)
        cancellation.set()
        return receipt

    monkeypatch.setattr(
        red_team_processor, "claim_red_team_attempt", Mock(return_value=capability),
    )
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)
    monkeypatch.setattr(red_team_processor, "write_red_team_evidence", write_then_cancel)

    with pytest.raises(AssessmentCancelled):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(_assessment()),
            worker_id="worker-1",
            scenario_runners=build_synthetic_scenario_runners(SyntheticSecurityTarget()),
            evidence_storage=storage,
            cancel_event=cancellation,
        )

    assert len(receipts) == 1
    complete.assert_not_called()
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id=capability.org_id,
            workspace_id=capability.workspace_id,
            artifact_id=receipts[0].artifact_id,
            object_version=receipts[0].object_version,
        )


def test_synthetic_only_runner_rejects_non_synthetic_asset_before_execution(monkeypatch):
    assessment = _assessment()
    capability = _capability()
    scope = SimpleNamespace(data_class="synthetic", asset_id="https://client.example")
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", Mock(return_value=capability))
    monkeypatch.setattr(red_team_processor, "_load_authorized_scope", Mock(return_value=scope))
    runners = _runner_registry()
    runner_spies = {key: Mock() for key in runners}
    complete = Mock()
    monkeypatch.setattr(red_team_processor, "complete_red_team_attempt", complete)

    with pytest.raises(RuntimeError, match="synthetic:// assets"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: FakeSession(assessment),
            worker_id="worker-1",
            lease_seconds=30,
            scenario_runners=runner_spies,
            evidence_storage=InMemoryPrivateObjectStorage(),
            synthetic_only=True,
        )

    for scenario_runner in runner_spies.values():
        scenario_runner.assert_not_called()
    complete.assert_not_called()


def test_processor_rejects_partial_runner_signing_config_before_claim(monkeypatch):
    monkeypatch.setattr(
        red_team_processor, "SCENARIO_RUNNERS", _runner_registry(),
    )
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_id", "runner-a")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_key_id", "")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_private_key_b64", None)
    claim = Mock(side_effect=AssertionError("invalid signing config must not claim work"))
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)

    with pytest.raises(ValueError, match="incomplete"):
        red_team_processor.process_one_red_team_attempt(
            session_factory=lambda: pytest.fail("invalid signing config must not open a session"),
            worker_id="worker-1", lease_seconds=120,
            evidence_storage=InMemoryPrivateObjectStorage(),
        )
    claim.assert_not_called()



def test_processor_does_not_claim_when_runner_signing_is_unconfigured(monkeypatch):
    monkeypatch.setattr(red_team_processor, "SCENARIO_RUNNERS", _runner_registry())
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_id", "")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_key_id", "")
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_private_key_b64", None)
    monkeypatch.setattr(red_team_processor.settings, "red_team_runner_image_digest", "")
    monkeypatch.setattr(red_team_processor.settings, "red_team_toolchain_digest", "")
    monkeypatch.setattr(red_team_processor.settings, "red_team_trusted_runner_keys_json", "{}")
    claim = Mock(side_effect=AssertionError("unsigned attempt must not be claimed"))
    monkeypatch.setattr(red_team_processor, "claim_red_team_attempt", claim)

    assert red_team_processor.process_one_red_team_attempt(
        session_factory=lambda: pytest.fail("unconfigured signer must not open a session"),
        worker_id="worker-1",
        scenario_runners=_runner_registry(),
        evidence_storage=InMemoryPrivateObjectStorage(),
    ) is False
    claim.assert_not_called()

def test_non_sqlite_worker_sessions_use_capability_scope_rpc(monkeypatch):
    capability = _capability()
    rpc_scope = SimpleNamespace(
        assessment_id=capability.assessment_id,
        org_id=capability.org_id,
        workspace_id=capability.workspace_id,
        target_asset_ref=capability.target_asset_ref,
        environment=capability.environment,
        commit_sha=capability.commit_sha,
        authorization_ref="approval:synthetic",
        authorized_by_user_id="founder-1",
        authorized_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        data_class=capability.data_class,
        scenario_id=capability.scenario_id,
    )
    class PostgresAliasSession(FakeSession):
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgres"))

    session = PostgresAliasSession(_assessment())
    rpc = Mock(return_value=rpc_scope)
    monkeypatch.setattr(red_team_processor, "get_red_team_assessment_scope", rpc)

    scope = red_team_processor._load_authorized_scope(session, capability)

    rpc.assert_called_once_with(session, capability)
    assert scope.assessment_id == capability.assessment_id
    assert scope.asset_id == capability.target_asset_ref
    assert scope.data_class == "synthetic"

def test_database_clock_timestamp_uses_postgres_clock():
    expected = datetime(2026, 12, 3, 16, 0, 0, tzinfo=timezone.utc)

    class ScalarResult:
        def scalar_one(self):
            return expected

    class PostgresClockSession:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def execute(self, statement):
            assert str(statement).strip() == "SELECT clock_timestamp()"
            return ScalarResult()

    assert red_team_processor._database_clock_timestamp(
        PostgresClockSession()
    ) == expected


def test_database_clock_timestamp_uses_aware_fallback_for_sqlite():
    timestamp = red_team_processor._database_clock_timestamp(
        FakeSession(_assessment())
    )

    assert timestamp.tzinfo is not None
    assert timestamp.utcoffset() is not None


def test_worker_red_team_scheduler_is_disabled_by_default(monkeypatch):
    from app.worker import runner as worker_runner

    monkeypatch.setattr(worker_runner.settings, "red_team_synthetic_runner_enabled", False)
    process = Mock(side_effect=AssertionError("disabled synthetic runner must not claim work"))
    monkeypatch.setattr(worker_runner, "process_one_red_team_attempt", process)

    assert worker_runner._run_red_team_attempts(
        lambda: pytest.fail("disabled synthetic runner must not open a session"),
        worker_id="worker-1",
        batch_size=5,
        evidence_storage=InMemoryPrivateObjectStorage(),
    ) == 0
    process.assert_not_called()


def test_worker_red_team_scheduler_injects_synthetic_only_runner_when_explicitly_enabled(monkeypatch):
    from app.worker import runner as worker_runner

    monkeypatch.setattr(worker_runner.settings, "red_team_synthetic_runner_enabled", True)
    monkeypatch.setattr(worker_runner.settings, "worker_lease_seconds", 120)
    calls = []
    outcomes = [True, True, False]

    def process(**kwargs):
        calls.append(kwargs)
        return outcomes.pop(0)

    monkeypatch.setattr(worker_runner, "process_one_red_team_attempt", process)
    factory = lambda: None
    storage = InMemoryPrivateObjectStorage()
    stop = __import__("threading").Event()

    assert worker_runner._run_red_team_attempts(
        factory, worker_id="worker-1", batch_size=9,
        evidence_storage=storage, stop_event=stop,
    ) == 2
    assert len(calls) == 3
    assert all(call["synthetic_only"] is True for call in calls)
    assert all(call["evidence_storage"] is storage for call in calls)
    assert all(call["session_factory"] is factory for call in calls)
    assert all(set(call["scenario_runners"]) == {s.id for s in list_scenarios()} for call in calls)
