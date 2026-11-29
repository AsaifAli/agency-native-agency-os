"""Lifecycle tests for the isolated audit-checkpoint process wrapper."""

import pytest

import app.audit_checkpoint_process as process_module


class FakeDatabase:
    def __init__(self):
        self.close_calls = 0

    def close(self):
        self.close_calls += 1


def test_process_runs_checkpoint_consumer_and_closes_database(monkeypatch):
    database = FakeDatabase()
    stop_event = object()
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
            stop_event=object(),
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
            stop_event=object(),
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
