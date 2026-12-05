from app.config import settings


def test_mock_outbox_provider_flags_are_disabled_by_default():
    assert settings.mock_telephony_dispatch_enabled is False
    assert settings.mock_automation_dispatch_enabled is False
    assert settings.mock_email_dispatch_enabled is False


def test_worker_rejects_any_mock_outbox_provider_in_production(monkeypatch):
    from app.worker.runner import _run_outbox_maintenance

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "mock_telephony_dispatch_enabled", False)
    monkeypatch.setattr(settings, "mock_automation_dispatch_enabled", True)
    monkeypatch.setattr(settings, "mock_email_dispatch_enabled", False)

    try:
        _run_outbox_maintenance(lambda: None, worker_id="worker", batch_size=1)
    except RuntimeError as exc:
        assert "development/test" in str(exc)
    else:
        raise AssertionError("production must reject mock outbox providers")


def test_worker_wires_all_mock_providers_in_test_environment(monkeypatch):
    import app.worker.runner as runner
    from app.config import settings

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_telephony_dispatch_enabled", True)
    monkeypatch.setattr(settings, "mock_automation_dispatch_enabled", True)
    monkeypatch.setattr(settings, "mock_email_dispatch_enabled", True)

    captured = {}
    monkeypatch.setattr(runner, "reconcile_outbox_events", lambda db, limit: (0, 0))
    class DummySession:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def commit(self): pass
    def factory(): return DummySession()
    def build(**kwargs):
        captured.update(kwargs)
        return {"noop": lambda message: None}
    monkeypatch.setattr(runner, "build_outbox_handlers", build)
    monkeypatch.setattr(runner, "dispatch_outbox_batch", lambda *args, **kwargs: (0, 0, 0))
    runner._run_outbox_maintenance(factory, worker_id="worker", batch_size=1)
    assert captured["telephony_provider"].name == "mock_telephony"
    assert captured["automation_provider"].name == "mock_automation"
    assert captured["email_provider"].name == "mock_email"
