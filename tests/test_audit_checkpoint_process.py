"""Lifecycle tests for the isolated audit-checkpoint process wrapper."""

from threading import Event

import pytest

import app.audit_checkpoint_process as process_module


class FakeDatabase:
    def __init__(self):
        self.close_calls = 0

    def claim(self, **kwargs):
        return None

    def renew(self, *args, **kwargs):
        return True

    def verify_snapshot(self, *args, **kwargs):
        return {}

    def complete(self, *args, **kwargs):
        return True

    def fail(self, *args, **kwargs):
        return "retry"

    def close(self):
        self.close_calls += 1


class FakeSigner:
    algorithm = "test-algorithm"

    def sign(self, message, *, key_id):
        return b"signature"


class FakeVerifier:
    def verify(self, signature, message, **kwargs):
        return True


class FakeKeyRegistry:
    def resolve(self, key_id):
        return None


class FakeStore:
    def put_if_absent_monotonic(self, checkpoint_id, record):
        return True

    def get(self, checkpoint_id):
        return None

    def list_for_org(self, organization_id):
        return []


def process_dependencies(**overrides):
    dependencies = {
        "stop_event": Event(),
        "worker_id": "checkpoint-worker-test",
        "database": FakeDatabase(),
        "signer": FakeSigner(),
        "verifier": FakeVerifier(),
        "key_registry": FakeKeyRegistry(),
        "store": FakeStore(),
        "signing_key_id": "test-key",
        "signature_algorithm": "test-algorithm",
    }
    dependencies.update(overrides)
    return dependencies


class FakeSignals:
    SIGINT = 2
    SIGTERM = 15

    def __init__(self):
        self.handlers = {self.SIGINT: "old-int", self.SIGTERM: "old-term"}
        self.registered = []

    def signal(self, signum, handler):
        previous = self.handlers[signum]
        self.handlers[signum] = handler
        self.registered.append(signum)
        return previous


def test_process_runs_checkpoint_consumer_and_closes_database(monkeypatch):
    dependencies = process_dependencies()
    database = dependencies["database"]
    calls = []

    monkeypatch.setattr(
        process_module, "run_audit_checkpoint_worker",
        lambda **kwargs: calls.append(kwargs),
    )

    process_module.run_checkpoint_process(**dependencies)

    assert len(calls) == 1
    assert calls[0]["stop_event"] is dependencies["stop_event"]
    assert calls[0]["database"] is database
    assert calls[0]["worker_id"] == "checkpoint-worker-test"
    assert database.close_calls == 1


def test_process_closes_database_when_consumer_raises(monkeypatch):
    dependencies = process_dependencies()
    database = dependencies["database"]

    def run_worker(**kwargs):
        raise RuntimeError("synthetic worker failure")

    monkeypatch.setattr(process_module, "run_audit_checkpoint_worker", run_worker)

    with pytest.raises(RuntimeError, match="synthetic worker failure"):
        process_module.run_checkpoint_process(**dependencies)

    assert database.close_calls == 1


def test_process_refuses_database_without_close_lifecycle(monkeypatch):
    class UnmanagedDatabase:
        pass

    called = []
    dependencies = process_dependencies(database=UnmanagedDatabase())
    monkeypatch.setattr(
        process_module, "run_audit_checkpoint_worker",
        lambda **kwargs: called.append(kwargs),
    )

    with pytest.raises(TypeError, match="close"):
        process_module.run_checkpoint_process(**dependencies)

    assert called == []


def test_signal_handlers_request_stop_and_restore_previous_handlers():
    signals = FakeSignals()

    class StopEvent:
        def __init__(self):
            self.calls = 0

        def set(self):
            self.calls += 1

    stop_event = StopEvent()
    with process_module.checkpoint_signal_handlers(
        stop_event, signal_module=signals
    ):
        assert signals.registered == [signals.SIGINT, signals.SIGTERM]
        signals.handlers[signals.SIGINT](signals.SIGINT, None)
        signals.handlers[signals.SIGTERM](signals.SIGTERM, None)

    assert stop_event.calls == 2
    assert signals.handlers == {
        signals.SIGINT: "old-int",
        signals.SIGTERM: "old-term",
    }


def test_signal_registration_failure_restores_already_installed_handler():
    class PartiallyFailingSignals(FakeSignals):
        def signal(self, signum, handler):
            if signum == self.SIGTERM:
                raise RuntimeError("signal registration failed")
            return super().signal(signum, handler)

    signals = PartiallyFailingSignals()

    with pytest.raises(RuntimeError, match="signal registration failed"):
        with process_module.checkpoint_signal_handlers(
            Event(), signal_module=signals
        ):
            pytest.fail("worker must not start after partial signal registration")

    assert signals.handlers == {
        signals.SIGINT: "old-int",
        signals.SIGTERM: "old-term",
    }


def test_signal_restoration_attempts_all_handlers_when_one_restore_fails():
    class RestoreFailingSignals(FakeSignals):
        def __init__(self):
            super().__init__()
            self.restore_attempts = []

        def signal(self, signum, handler):
            if handler in ("old-int", "old-term"):
                self.restore_attempts.append((signum, handler))
            if signum == self.SIGTERM and handler == "old-term":
                raise RuntimeError("SIGTERM restoration failed")
            return super().signal(signum, handler)

    signals = RestoreFailingSignals()

    with pytest.raises(RuntimeError, match="SIGTERM restoration failed"):
        with process_module.checkpoint_signal_handlers(
            Event(), signal_module=signals
        ):
            pass

    assert (signals.SIGTERM, "old-term") in signals.restore_attempts
    assert (signals.SIGINT, "old-int") in signals.restore_attempts
    assert signals.handlers[signals.SIGINT] == "old-int"


def test_signal_restoration_failure_does_not_mask_worker_exception():
    class RestoreFailingSignals(FakeSignals):
        def signal(self, signum, handler):
            if signum == self.SIGTERM and handler == "old-term":
                raise RuntimeError("SIGTERM restoration failed")
            return super().signal(signum, handler)

    signals = RestoreFailingSignals()

    with pytest.raises(ValueError, match="worker failed"):
        with process_module.checkpoint_signal_handlers(
            Event(), signal_module=signals
        ):
            raise ValueError("worker failed")


def test_process_fails_closed_and_closes_database_for_incomplete_provider(monkeypatch):
    dependencies = process_dependencies(signer=object())
    database = dependencies["database"]
    called = []

    monkeypatch.setattr(
        process_module, "run_audit_checkpoint_worker",
        lambda **kwargs: called.append(kwargs),
    )

    with pytest.raises(TypeError, match="signer.*sign"):
        process_module.run_checkpoint_process(**dependencies)

    assert called == []
    assert database.close_calls == 1
