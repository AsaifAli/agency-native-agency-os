
import importlib
import signal
from unittest.mock import Mock

import pytest

worker_main = importlib.import_module("app.worker.main")


def test_main_handles_shutdown_signal_and_disposes_engine(monkeypatch):
    signal_registration = Mock()
    run_worker = Mock()
    dispose = Mock()

    monkeypatch.setattr(
        worker_main.signal,
        "signal",
        signal_registration,
    )
    monkeypatch.setattr(worker_main, "run_worker", run_worker)
    signing_validation = Mock(return_value=False)
    monkeypatch.setattr(worker_main, "validate_runner_signing_configuration", signing_validation)
    monkeypatch.setattr(worker_main, "build_red_team_evidence_storage", lambda settings: None)
    monkeypatch.setattr(worker_main.worker_engine, "dispose", dispose)
    monkeypatch.setattr(
        worker_main.socket,
        "gethostname",
        lambda: "test-host",
    )
    monkeypatch.setattr(
        worker_main.uuid,
        "uuid4",
        lambda: type("UUID", (), {"hex": "test-id"})(),
    )

    def stop_worker(stop_event, worker_id, red_team_evidence_storage, artifact_storage, artifact_scanner):
        assert worker_id == "test-host:test-id"
        assert red_team_evidence_storage is None
        assert artifact_storage is None
        assert artifact_scanner is None
        term_handler = next(
            args[1]
            for args, kwargs in signal_registration.call_args_list
            if args[0] == signal.SIGTERM
        )
        term_handler(signal.SIGTERM, None)
        assert stop_event.is_set()

    run_worker.side_effect = stop_worker

    worker_main.main()

    assert signal_registration.call_count == 2
    run_worker.assert_called_once()
    signing_validation.assert_called_once()
    dispose.assert_called_once()


def test_main_disposes_engine_when_worker_fails(monkeypatch):
    monkeypatch.setattr(worker_main.signal, "signal", Mock())
    monkeypatch.setattr(worker_main, "build_red_team_evidence_storage", lambda settings: None)
    monkeypatch.setattr(
        worker_main,
        "run_worker",
        Mock(side_effect=RuntimeError("simulated failure")),
    )
    dispose = Mock()
    monkeypatch.setattr(worker_main.worker_engine, "dispose", dispose)

    with pytest.raises(RuntimeError, match="simulated failure"):
        worker_main.main()

    dispose.assert_called_once()


def test_main_fails_before_starting_worker_when_runner_identity_is_untrusted(monkeypatch):
    monkeypatch.setattr(worker_main.signal, "signal", Mock())
    run_worker = Mock(side_effect=AssertionError("worker must not start with an untrusted signer"))
    build_storage = Mock(side_effect=AssertionError("storage must not initialize before signer validation"))
    monkeypatch.setattr(worker_main, "run_worker", run_worker)
    monkeypatch.setattr(worker_main, "build_red_team_evidence_storage", build_storage)
    monkeypatch.setattr(
        worker_main,
        "validate_runner_signing_configuration",
        Mock(side_effect=ValueError("untrusted runner signing identity")),
    )
    dispose = Mock()
    monkeypatch.setattr(worker_main.worker_engine, "dispose", dispose)

    with pytest.raises(ValueError, match="untrusted runner signing identity"):
        worker_main.main()

    run_worker.assert_not_called()
    build_storage.assert_not_called()
    dispose.assert_called_once()
