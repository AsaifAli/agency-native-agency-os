from types import SimpleNamespace

from app.config import settings


def test_mock_telephony_dispatch_is_disabled_by_default():
    assert settings.mock_telephony_dispatch_enabled is False


def test_worker_mock_telephony_provider_requires_development_or_test_environment(monkeypatch):
    from app.worker.runner import _run_outbox_maintenance

    monkeypatch.setattr(settings, "mock_telephony_dispatch_enabled", True)
    monkeypatch.setattr(settings, "app_env", "production")
    # Guard is evaluated before any database or provider operation.
    try:
        _run_outbox_maintenance(
            lambda: None, worker_id="worker", batch_size=1,
        )
    except RuntimeError as exc:
        assert "development/test" in str(exc)
    else:
        raise AssertionError("production must reject mock telephony dispatch")
