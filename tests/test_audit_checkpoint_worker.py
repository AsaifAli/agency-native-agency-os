"""Unit tests for the isolated audit checkpoint worker coordinator."""

from datetime import datetime, timezone
from threading import Event
import hashlib
import hmac

import pytest

import app.audit_checkpoint_worker as checkpoint_worker_module

from app.audit_checkpoint_errors import CheckpointLeaseLost
from app.audit_checkpoint_worker import (
    CheckpointLeaseHeartbeat,
    process_one_audit_checkpoint,
    run_audit_checkpoint_worker,
)


class FakeDatabase:
    def __init__(self, *, snapshot=None, claim=True, complete=True, renew=True):
        self.snapshot = snapshot or {
            "org_id": "org-synthetic-1",
            "checkpoint_sequence": 105,
            "checkpoint_hash": b"h" * 32,
            "head_sequence": 105,
            "head_hash": b"h" * 32,
            "serialization_version": 1,
            "chain_valid": True,
        }
        self.claim_enabled = claim
        self.complete_result = complete
        self.renew_result = renew
        self.claim_calls = []
        self.complete_calls = []
        self.fail_calls = []
        self.snapshot_calls = 0
        self.renew_calls = 0

    def claim(self, *, worker_id, token_hash, lease_seconds):
        self.claim_calls.append((worker_id, token_hash, lease_seconds))
        if not self.claim_enabled:
            return None
        return {
            "event_id": "event-1",
            "org_id": "org-synthetic-1",
            "chain_sequence": 100,
            "lease_generation": 1,
            "event_created_at": datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
        }

    def renew(self, claim, *, lease_seconds):
        self.renew_calls += 1
        return self.renew_result

    def verify_snapshot(self, claim):
        self.snapshot_calls += 1
        return self.snapshot

    def complete(self, claim):
        self.complete_calls.append(claim)
        return self.complete_result

    def fail(self, claim, *, error_code, base_retry_seconds, max_retry_seconds):
        self.fail_calls.append((claim, error_code, base_retry_seconds, max_retry_seconds))
        return "pending"


class FakeSigner:
    algorithm = "test-hmac-sha256"

    def __init__(self):
        self.secret = b"test-only-secret"
        self.calls = 0

    def sign(self, message, *, key_id):
        self.calls += 1
        assert key_id == "synthetic-key-v1"
        return hmac.new(self.secret, message, hashlib.sha256).digest()


class FakeVerifier:
    def __init__(self, signer):
        self.signer = signer

    def verify(self, signature, message, *, key_id, algorithm, key_fingerprint):
        expected = hmac.new(self.signer.secret, message, hashlib.sha256).digest()
        return (
            key_id == "synthetic-key-v1"
            and algorithm == self.signer.algorithm
            and key_fingerprint == "a" * 64
            and hmac.compare_digest(signature, expected)
        )


class FakeKeyRegistry:
    def resolve(self, key_id):
        from app.audit_checkpoints import TrustedCheckpointKey

        return TrustedCheckpointKey(
            key_id=key_id,
            signature_algorithm="test-hmac-sha256",
            public_key_fingerprint="a" * 64,
            status="active",
            valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )


class FakeStore:
    def __init__(self):
        self.records = {}

    def get(self, checkpoint_id):
        return self.records.get(checkpoint_id)

    def put_if_absent_monotonic(self, checkpoint_id, record):
        if checkpoint_id in self.records:
            return False
        self.records[checkpoint_id] = record
        return True


def dependencies(database):
    signer = FakeSigner()
    return {
        "database": database,
        "signer": signer,
        "verifier": FakeVerifier(signer),
        "key_registry": FakeKeyRegistry(),
        "store": FakeStore(),
        "signing_key_id": "synthetic-key-v1",
        "signature_algorithm": "test-hmac-sha256",
        "heartbeat_interval_seconds": 60,
    }


def test_checkpoint_worker_persists_verified_prefix_before_completing_event():
    database = FakeDatabase()
    deps = dependencies(database)

    result = process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert result["status"] == "completed"
    assert result["organization_id"] == "org-synthetic-1"
    assert result["chain_sequence"] == 105
    assert result["checkpoint_id"]
    assert len(deps["store"].records) == 1
    assert len(database.complete_calls) == 1
    assert database.fail_calls == []


def test_checkpoint_worker_does_not_sign_or_store_an_invalid_local_chain():
    database = FakeDatabase(snapshot={
        "org_id": "org-synthetic-1",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"h" * 32,
        "head_sequence": 105,
        "head_hash": b"h" * 32,
        "serialization_version": 1,
        "chain_valid": False,
    })
    deps = dependencies(database)

    with pytest.raises(ValueError, match="local audit chain"):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert deps["signer"].calls == 0
    assert deps["store"].records == {}
    assert database.complete_calls == []
    assert database.fail_calls[0][1] == "CheckpointChainInvalid"


def test_checkpoint_worker_rejects_snapshot_scope_or_sequence_mismatch():
    database = FakeDatabase(snapshot={
        "org_id": "org-other",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"h" * 32,
        "head_sequence": 105,
        "head_hash": b"h" * 32,
        "serialization_version": 1,
        "chain_valid": True,
    })
    deps = dependencies(database)

    with pytest.raises(ValueError, match="scope"):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert deps["signer"].calls == 0
    assert deps["store"].records == {}
    assert database.fail_calls[0][1] == "CheckpointSnapshotScopeMismatch"


def test_checkpoint_worker_does_not_complete_when_lease_fence_rejects():
    database = FakeDatabase(complete=False)
    deps = dependencies(database)

    with pytest.raises(CheckpointLeaseLost):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert len(deps["store"].records) == 1
    assert database.complete_calls
    assert database.fail_calls == []


def test_checkpoint_worker_does_not_acknowledge_after_lease_loss_during_store_write():
    class RenewFailingDatabase(FakeDatabase):
        def __init__(self):
            super().__init__(renew=False)
            self.renew_attempted = Event()

        def renew(self, claim, *, lease_seconds):
            self.renew_calls += 1
            self.renew_attempted.set()
            return False

    class WaitForLeaseLossSigner(FakeSigner):
        def sign(self, message, *, key_id):
            assert database.renew_attempted.wait(timeout=3)
            return super().sign(message, key_id=key_id)

    database = RenewFailingDatabase()
    deps = dependencies(database)
    signer = WaitForLeaseLossSigner()
    deps["signer"] = signer
    deps["verifier"] = FakeVerifier(signer)
    deps["heartbeat_interval_seconds"] = 1

    with pytest.raises(CheckpointLeaseLost):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    # The provider write may have succeeded before the lease loss was observed.
    # It must remain idempotently recoverable, but the stale worker cannot ack.
    assert len(deps["store"].records) == 1
    assert database.renew_calls >= 1
    assert database.complete_calls == []
    assert database.fail_calls == []


def test_checkpoint_worker_returns_idle_without_creating_provider_calls():
    database = FakeDatabase(claim=False)
    deps = dependencies(database)

    assert process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps) is None
    assert deps["signer"].calls == 0
    assert deps["store"].records == {}
    assert database.complete_calls == []
    assert database.fail_calls == []


def test_checkpoint_worker_rejects_untrusted_snapshot_serialization_version():
    database = FakeDatabase(snapshot={
        "org_id": "org-synthetic-1",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"h" * 32,
        "head_sequence": 105,
        "head_hash": b"h" * 32,
        "serialization_version": 2,
        "chain_valid": True,
    })
    deps = dependencies(database)

    with pytest.raises(ValueError, match="serialization"):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert deps["signer"].calls == 0
    assert deps["store"].records == {}


def test_checkpoint_heartbeat_marks_a_rejected_renewal_as_lease_loss():
    database = FakeDatabase(renew=False)
    claim = {
        "event_id": "event-1",
        "org_id": "org-synthetic-1",
        "worker_id": "checkpoint-worker-1",
        "chain_sequence": 100,
        "lease_generation": 1,
    }
    heartbeat = CheckpointLeaseHeartbeat(
        database, claim, lease_seconds=120, interval_seconds=30,
    )

    assert heartbeat.renew_once() is False
    with pytest.raises(CheckpointLeaseLost):
        heartbeat.assert_healthy()


def test_checkpoint_worker_rejects_snapshot_when_checkpoint_is_not_latest_verified_head():
    database = FakeDatabase(snapshot={
        "org_id": "org-synthetic-1",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"h" * 32,
        "head_sequence": 106,
        "head_hash": b"x" * 32,
        "serialization_version": 1,
        "chain_valid": True,
        "event_created_at": datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
    })
    deps = dependencies(database)

    with pytest.raises(ValueError, match="latest verified head"):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert deps["signer"].calls == 0
    assert deps["store"].records == {}
    assert database.complete_calls == []


def test_checkpoint_worker_rejects_snapshot_when_prefix_and_head_hashes_disagree():
    database = FakeDatabase(snapshot={
        "org_id": "org-synthetic-1",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"c" * 32,
        "head_sequence": 105,
        "head_hash": b"h" * 32,
        "serialization_version": 1,
        "chain_valid": True,
        "event_created_at": datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
    })
    deps = dependencies(database)

    with pytest.raises(ValueError, match="latest verified head"):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert deps["signer"].calls == 0
    assert deps["store"].records == {}
    assert database.complete_calls == []


def test_checkpoint_worker_loop_stops_cleanly_when_queue_is_idle():
    class StopAfterWait:
        def __init__(self):
            self.stopped = False
            self.waits = []

        def is_set(self):
            return self.stopped

        def wait(self, timeout):
            self.waits.append(timeout)
            self.stopped = True
            return True

    database = FakeDatabase(claim=False)
    deps = dependencies(database)
    stop_event = StopAfterWait()

    run_audit_checkpoint_worker(
        stop_event=stop_event,
        worker_id="checkpoint-worker-1",
        **deps,
        poll_interval_seconds=0.25,
    )

    assert stop_event.stopped is True
    assert stop_event.waits == [0.25]
    assert len(database.claim_calls) == 1
    assert deps["signer"].calls == 0
    assert deps["store"].records == {}


def test_checkpoint_worker_loop_processes_a_bounded_batch_before_checking_shutdown(monkeypatch):
    class StopAfterTwo:
        def __init__(self):
            self.calls = 0

        def is_set(self):
            return self.calls >= 2

        def wait(self, timeout):
            raise AssertionError("productive batch should not wait")

    stop_event = StopAfterTwo()
    calls = []

    def process(**kwargs):
        calls.append(kwargs["worker_id"])
        stop_event.calls += 1
        return {"status": "completed"}

    monkeypatch.setattr(
        checkpoint_worker_module, "process_one_audit_checkpoint", process,
    )
    deps = dependencies(FakeDatabase())
    run_audit_checkpoint_worker(
        stop_event=stop_event,
        worker_id="checkpoint-worker-1",
        batch_size=2,
        **deps,
    )

    assert calls == ["checkpoint-worker-1", "checkpoint-worker-1"]


def test_checkpoint_worker_derives_safe_heartbeat_interval_for_short_leases():
    class StopAfterWait:
        def __init__(self):
            self.stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, timeout):
            self.stopped = True
            return True

    database = FakeDatabase(claim=False)
    deps = dependencies(database)
    deps.pop("heartbeat_interval_seconds")
    stop_event = StopAfterWait()

    run_audit_checkpoint_worker(
        stop_event=stop_event,
        worker_id="checkpoint-worker-1",
        lease_seconds=15,
        **deps,
    )

    assert len(database.claim_calls) == 1
    assert stop_event.stopped is True


def test_checkpoint_worker_recovers_after_ambiguous_store_write_without_resigning():
    class WriteThenTimeoutStore(FakeStore):
        def __init__(self):
            super().__init__()
            self.first_write = True

        def put_if_absent_monotonic(self, checkpoint_id, record):
            if self.first_write:
                self.first_write = False
                self.records[checkpoint_id] = record
                raise TimeoutError("synthetic ambiguous provider response")
            return super().put_if_absent_monotonic(checkpoint_id, record)

    database = FakeDatabase()
    deps = dependencies(database)
    store = WriteThenTimeoutStore()
    deps["store"] = store

    with pytest.raises(TimeoutError):
        process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert len(store.records) == 1
    assert database.fail_calls[0][1] == "TimeoutError"
    assert database.complete_calls == []

    result = process_one_audit_checkpoint(worker_id="checkpoint-worker-1", **deps)

    assert result["status"] == "completed"
    assert result["persistence"] == "already_present"
    assert len(store.records) == 1
    assert deps["signer"].calls == 1
    assert len(database.complete_calls) == 1
