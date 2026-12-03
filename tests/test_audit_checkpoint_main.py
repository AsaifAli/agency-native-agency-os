"""Executable composition tests for the isolated audit-checkpoint worker."""

from threading import Event
from types import SimpleNamespace

import pytest

import app.audit_checkpoint_main as main_module


class FakeDatabase:
    pass


class FakeFactory:
    def __init__(self, result=None):
        self.result = result or {
            "signer": object(),
            "verifier": object(),
            "key_registry": object(),
            "store": object(),
            "signing_key_id": "key-1",
            "signature_algorithm": "test-ed25519",
        }
        self.calls = 0

    def create_checkpoint_adapters(self):
        self.calls += 1
        return self.result


def test_main_composes_dedicated_database_and_explicit_provider_factory(monkeypatch):
    factory = FakeFactory()
    database = FakeDatabase()
    captured = {}

    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY",
        "test_provider:create_checkpoint_adapters",
    )
    monkeypatch.setattr(
        main_module.importlib,
        "import_module",
        lambda name: SimpleNamespace(create_checkpoint_adapters=factory.create_checkpoint_adapters),
    )
    monkeypatch.setattr(
        main_module.PostgresCheckpointDatabase,
        "from_environment",
        classmethod(lambda cls: database),
    )
    monkeypatch.setattr(
        main_module,
        "run_checkpoint_process",
        lambda **kwargs: captured.update(kwargs),
    )
    monkeypatch.setattr(main_module.socket, "gethostname", lambda: "host-test")

    main_module.main()

    assert factory.calls == 1
    assert captured["database"] is database
    assert captured["worker_id"].startswith("host-test:")
    assert isinstance(captured["stop_event"], Event)
    assert captured["signing_key_id"] == "key-1"
    assert captured["signature_algorithm"] == "test-ed25519"
    assert captured["signer"] is factory.result["signer"]


def test_main_fails_closed_when_provider_factory_is_not_configured(monkeypatch):
    monkeypatch.delenv("AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY", raising=False)
    database_calls = []
    monkeypatch.setattr(
        main_module.PostgresCheckpointDatabase,
        "from_environment",
        classmethod(lambda cls: database_calls.append(True)),
    )

    with pytest.raises(RuntimeError, match="AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY"):
        main_module.main()

    assert database_calls == []


@pytest.mark.parametrize(
    "factory_result",
    [
        None,
        {},
        {"signer": object()},
        {
            "signer": object(),
            "verifier": object(),
            "key_registry": object(),
            "store": object(),
            "signing_key_id": "key-1",
            "signature_algorithm": "test-ed25519",
            "unexpected": "value",
        },
        {
            "signer": object(),
            "verifier": object(),
            "key_registry": object(),
            "store": object(),
            "signing_key_id": "key-1",
            "signature_algorithm": "test-ed25519",
            "worker_options": {"worker_id": "attacker-controlled"},
        },
    ],
)
def test_main_rejects_incomplete_or_unexpected_provider_factory_contract(
    monkeypatch, factory_result
):
    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY",
        "test_provider:create_checkpoint_adapters",
    )
    monkeypatch.setattr(
        main_module.importlib,
        "import_module",
        lambda name: SimpleNamespace(
            create_checkpoint_adapters=lambda: factory_result
        ),
    )
    with pytest.raises((TypeError, ValueError)):
        main_module.main()


def test_main_sanitizes_provider_factory_startup_errors(monkeypatch):
    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY",
        "test_provider:create_checkpoint_adapters",
    )
    database_calls = []

    def fail_with_sensitive_details():
        raise RuntimeError("provider-secret=do-not-log")

    monkeypatch.setattr(
        main_module.importlib,
        "import_module",
        lambda name: SimpleNamespace(
            create_checkpoint_adapters=fail_with_sensitive_details
        ),
    )
    monkeypatch.setattr(
        main_module.PostgresCheckpointDatabase,
        "from_environment",
        classmethod(lambda cls: database_calls.append(True)),
    )

    with pytest.raises(RuntimeError) as exc_info:
        main_module.main()

    assert "provider-secret" not in str(exc_info.value)
    assert database_calls == []
