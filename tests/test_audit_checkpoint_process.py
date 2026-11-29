"""Lifecycle tests for the isolated audit-checkpoint process wrapper."""

from threading import Event

import pytest

import app.audit_checkpoint_process as process_module


class FakeDatabase:
    def __init__(self):
        self.close_calls = 0

    def close(self):
        self.close_calls += 1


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
    database = FakeDatabase()
    stop_event = Event()
    calls = []

    def run_worker(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(process_module, "run_audit_checkpoint_worker", run_worker)

    process_module.run_checkpoint_process(
        stop_event=stop_event,
        worker_id="checkpoint-worker-test",
        database=database,
        signer=object(),
        verifier=object(),
        key_registry=object(),
        store=object(),
        signing_key_id="test-key",
        signature_algorithm="test-algorithm",
    )

    assert len(calls) == 1
    assert calls[0]["stop_event"] is stop_event
    assert calls[0]["database"] is database
    assert calls[0]["worker_id"] == "checkpoint-worker-test"
    assert database.close_calls == 1


def test_process_closes_database_when_consumer_raises(monkeypatch):
    database = FakeDatabase()

    def run_worker(**kwargs):
        raise RuntimeError("synthetic worker failure")

    monkeypatch.setattr(process_module, "run_audit_checkpoint_worker", run_worker)

    with pytest.raises(RuntimeError, match="synthetic worker failure"):
        process_module.run_checkpoint_process(
            stop_event=Event(),
            worker_id="checkpoint-worker-test",
            database=database,
            signer=object(),
            verifier=object(),
            key_registry=object(),
            store=object(),
            signing_key_id="test-key",
            signature_algorithm="test-algorithm",
        )

    assert database.close_calls == 1


def test_process_refuses_database_without_close_lifecycle(monkeypatch):
    class UnmanagedDatabase:
        pass

    called = []
    monkeypatch.setattr(
        process_module,
        "run_audit_checkpoint_worker",
        lambda **kwargs: called.append(kwargs),
    )

    with pytest.raises(TypeError, match="close"):
        process_module.run_checkpoint_process(
            stop_event=Event(),
            worker_id="checkpoint-worker-test",
            database=UnmanagedDatabase(),
            signer=object(),
            verifier=object(),
            key_registry=object(),
            store=object(),
            signing_key_id="test-key",
            signature_algorithm="test-algorithm",
        )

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
