
from unittest.mock import Mock
from types import SimpleNamespace

import pytest

from app.worker import runner


@pytest.fixture(autouse=True)
def stub_deletion_maintenance(monkeypatch):
    # Worker orchestration tests use intentionally minimal FakeSession objects;
    # deletion queue behavior has its own database/service tests.
    monkeypatch.setattr(runner, "_run_deletion_maintenance", Mock(return_value=0))


class FakeSession:
    def __init__(self):
        self.committed = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.closed = True
        return False

    def commit(self):
        self.committed = True

    def execute(self, statement, params=None):
        class Result:
            def scalar_one(self):
                return 0
        return Result()


class StopAfterWait:
    def __init__(self):
        self.stopped = False
        self.waited_for = []

    def is_set(self):
        return self.stopped

    def wait(self, timeout):
        self.waited_for.append(timeout)
        self.stopped = True
        return True


def test_run_maintenance_commits_separate_transactions(monkeypatch):
    sessions = []

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    expire_queued = Mock(return_value=1)
    promote = Mock(return_value=2)
    recover = Mock(return_value=3)
    queue = Mock(return_value=4)

    monkeypatch.setattr(runner, "expire_due_queued_executions", expire_queued)
    monkeypatch.setattr(runner, "promote_due_retries", promote)
    monkeypatch.setattr(
        runner,
        "recover_expired_execution_leases",
        recover,
    )
    monkeypatch.setattr(runner, "queue_ready_delegations", queue)

    promoted, recovered, queued = runner._run_maintenance(
        session_factory=session_factory,
        batch_size=25,
    )

    assert (promoted, recovered, queued) == (2, 3, 4)
    assert len(sessions) == 2
    expire_queued.assert_called_once_with(sessions[0], limit=25)
    assert all(session.committed for session in sessions)
    assert all(session.closed for session in sessions)
    promote.assert_called_once_with(sessions[0], limit=25)
    recover.assert_called_once_with(sessions[1], limit=25)
    queue.assert_called_once_with(sessions[1], limit=25)



def test_red_team_recovery_maintenance_commits_within_workspace_session(monkeypatch):
    sessions = []

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    recover = Mock(return_value=2)
    monkeypatch.setattr(runner, "recover_expired_red_team_attempts", recover)

    assert runner._run_red_team_recovery(session_factory, batch_size=25) == 2
    assert len(sessions) == 1
    assert sessions[0].committed and sessions[0].closed
    recover.assert_called_once_with(sessions[0], batch_size=25)


def test_run_worker_runs_startup_maintenance_and_waits_when_idle(
    monkeypatch,
):
    sessions = []

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    expire_queued = Mock(return_value=0)
    promote = Mock(return_value=0)
    recover = Mock(return_value=0)
    queue = Mock(return_value=0)

    from types import SimpleNamespace
    capability = SimpleNamespace(
        org_id="org-1", workspace_id="workspace-1", token=b"x" * 32,
        worker_id="test-worker", lease_seconds=120,
    )
    class NoopMaintenanceHeartbeat:
        def __init__(self, session_factory, lease_seconds):
            self.session_factory = session_factory
            self.lease_seconds = lease_seconds
        def start(self):
            return None
        def assert_healthy(self):
            return None
        def stop(self):
            return None
    monkeypatch.setattr(runner, "MaintenanceLeaseHeartbeat", NoopMaintenanceHeartbeat)
    monkeypatch.setattr(runner, "claim_worker_maintenance_scope", Mock(side_effect=[capability, None]))
    monkeypatch.setattr(runner, "scoped_worker_workspace_session_factory", lambda capability, factory: factory)
    release_scope = Mock()
    monkeypatch.setattr(runner, "_release_maintenance_scope", release_scope)
    monkeypatch.setattr(runner, "expire_due_queued_executions", expire_queued)
    monkeypatch.setattr(runner, "promote_due_retries", promote)
    monkeypatch.setattr(
        runner,
        "recover_expired_execution_leases",
        recover,
    )
    monkeypatch.setattr(runner, "queue_ready_delegations", queue)
    red_team_recovery = Mock(return_value=0)
    monkeypatch.setattr(runner, "recover_expired_red_team_attempts", red_team_recovery)
    expire_sessions = Mock(return_value=0)
    monkeypatch.setattr(runner, "expire_due_agent_sessions", expire_sessions)
    purge_retention = Mock(return_value={
        "agent_sessions_scrubbed": 0,
        "tool_payloads_purged": 0,
        "artifact_extracted_content_purged": 0,
    })
    monkeypatch.setattr(runner, "purge_due_retention_data", purge_retention)

    monkeypatch.setattr(
        runner,
        "reconcile_outbox_events",
        Mock(return_value=(0, 0)),
    )
    # This test covers worker orchestration, not SQLAlchemy outbox delivery.
    # The dispatcher has its own lease/ack/retry tests and needs a real DB session.
    monkeypatch.setattr(runner, "dispatch_outbox_batch", Mock(return_value=(0, 0, 0)))
    monkeypatch.setattr(runner, "_run_outbox_alert_reconciliation", Mock(return_value={}))
    monkeypatch.setattr(runner, "is_runtime_available", lambda runtime_name: True)
    monkeypatch.setattr(runner, "get_runtime", lambda runtime_name: object())
    # Keep provider-specific cleanup outside this orchestration test; its
    # transaction/lease contract is covered by the dedicated Vault tests.
    vault_cleanup = Mock(return_value=0)
    monkeypatch.setattr(runner, "_run_mcp_vault_cleanup", vault_cleanup)

    def reconcile_no_provider_usage(session_factory, runtime, limit):
        # Preserve the committed usage session while making the idle result
        # independent of any runtime credentials present in CI.
        with session_factory() as db:
            db.commit()
        return {"reconciled": 0}

    monkeypatch.setattr(
        runner, "reconcile_abandoned_managed_agent_usage",
        reconcile_no_provider_usage,
    )

    red_team_processed = Mock(return_value=0)
    monkeypatch.setattr(runner, "_run_red_team_attempts", red_team_processed)
    evidence_storage = object()
    evidence_reconciliation = Mock(return_value={
        "checked": 2, "verified": 2, "missing": 0, "unverified": 0,
    })
    monkeypatch.setattr(
        runner, "reconcile_red_team_evidence_in_scoped_workspace",
        evidence_reconciliation,
    )
    orphan_inventory = Mock(return_value={
        "observed": 0, "recorded": 0, "complete": False, "status": "scanning",
    })
    monkeypatch.setattr(runner, "reconcile_orphan_inventory_page", orphan_inventory)

    stop_event = StopAfterWait()
    processor = Mock(return_value=None)

    runner.run_worker(
        stop_event=stop_event,
        worker_id="test-worker",
        session_factory=session_factory,
        processor=processor,
        lease_seconds=60,
        poll_interval_seconds=0.5,
        maintenance_interval_seconds=15,
        maintenance_batch_size=10,
        clock=lambda: 100.0,
        red_team_evidence_storage=evidence_storage,
    )

    # Execution maintenance uses a workspace-scoped session, after the separate scope-claim session.
    expire_queued.assert_called_once_with(sessions[1], limit=10)
    promote.assert_called_once()
    recover.assert_called_once()
    red_team_recovery.assert_called_once()
    red_team_processed.assert_called_once()
    assert red_team_processed.call_args.kwargs == {
        "worker_id": "test-worker", "batch_size": 10,
        "evidence_storage": evidence_storage, "stop_event": stop_event,
    }
    assert red_team_processed.call_args.args[0] is not None
    evidence_reconciliation.assert_called_once()
    orphan_inventory.assert_called_once_with(
        scoped_session_factory=session_factory,
        storage=evidence_storage,
        org_id="org-1",
        workspace_id="workspace-1",
        limit=10,
    )
    assert evidence_reconciliation.call_args.kwargs["storage"] is evidence_storage
    assert evidence_reconciliation.call_args.kwargs["limit"] == 10
    assert evidence_reconciliation.call_args.kwargs["scoped_session_factory"] is not None
    # The first evidence-reconciliation pass found work, so the worker
    # immediately starts one more execution poll before waiting for shutdown.
    assert processor.call_count == 2
    assert all(
        call.kwargs == {
            "worker_id": "test-worker",
            "lease_seconds": 60,
            "session_factory": session_factory,
        }
        for call in processor.call_args_list
    )
    assert stop_event.waited_for == [0.5]
    assert runner.claim_worker_maintenance_scope.call_count == 2
    assert runner.claim_worker_maintenance_scope.call_args_list[0].kwargs["after_workspace_id"] is None
    assert runner.claim_worker_maintenance_scope.call_args_list[1].kwargs["after_workspace_id"] == "workspace-1"
    release_scope.assert_called_once()
    # New maintenance hooks may add committed sessions; assert the required baseline only.
    assert len(sessions) >= 8
    assert all(session.committed for session in sessions)
    expire_sessions.assert_called_once_with(sessions[4], limit=10)
    purge_retention.assert_called_once_with(
        sessions[5],
        limit=10,
        agent_session_days=runner.settings.agent_session_metadata_retention_days,
        tool_invocation_payload_days=runner.settings.tool_invocation_payload_retention_days,
        artifact_extracted_text_days=runner.settings.artifact_extracted_text_retention_days,
    )
    assert sessions[6].committed  # outbox reconciliation
    assert sessions[7].committed  # provider-usage reconciliation
    vault_cleanup.assert_called_once()


def test_run_worker_propagates_processor_failure(monkeypatch):
    monkeypatch.setattr(runner, "claim_worker_maintenance_scope", Mock(return_value=None))
    monkeypatch.setattr(
        runner,
        "promote_due_retries",
        Mock(return_value=0),
    )
    monkeypatch.setattr(
        runner,
        "recover_expired_execution_leases",
        Mock(return_value=0),
    )
    monkeypatch.setattr(runner, "queue_ready_delegations", Mock(return_value=0))
    monkeypatch.setattr(runner, "expire_due_agent_sessions", Mock(return_value=0))

    monkeypatch.setattr(
        runner,
        "reconcile_outbox_events",
        Mock(return_value=(0, 0)),
    )

    stop_event = StopAfterWait()

    def failing_processor(**kwargs):
        raise RuntimeError("simulated worker failure")

    with pytest.raises(RuntimeError, match="simulated worker failure"):
        runner.run_worker(
            stop_event=stop_event,
            worker_id="test-worker",
            session_factory=FakeSession,
            processor=failing_processor,
            clock=lambda: 100.0,
        )

    assert stop_event.waited_for == []


def test_run_worker_rejects_invalid_worker_id():
    with pytest.raises(ValueError, match="worker_id"):
        runner.run_worker(
            stop_event=StopAfterWait(),
            worker_id=" ",
            processor=Mock(),
        )


def test_outbox_reconciliation_runs_without_registered_handlers(monkeypatch):
    sessions = []
    reconcile = Mock(return_value=(3, 2))
    dispatch = Mock(return_value=(0, 0, 0))

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    monkeypatch.setattr(runner, "build_outbox_handlers", lambda **kwargs: {})
    monkeypatch.setattr(runner, "reconcile_outbox_events", reconcile)
    monkeypatch.setattr(runner, "dispatch_outbox_batch", dispatch)

    result = runner._run_outbox_maintenance(
        session_factory,
        worker_id="test-worker",
        batch_size=25,
    )

    assert result == (0, 0, 2, 3)
    assert len(sessions) == 1
    assert sessions[0].committed
    assert sessions[0].closed
    reconcile.assert_called_once_with(sessions[0], limit=25)
    dispatch.assert_not_called()


def test_outbox_dispatch_runs_after_reconciliation_when_handlers_exist(
    monkeypatch,
):
    sessions = []
    handler = Mock()
    handlers = {"test.event": handler}
    reconcile = Mock(return_value=(1, 0))
    dispatch = Mock(return_value=(4, 2, 1))

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    monkeypatch.setattr(runner, "build_outbox_handlers", lambda **kwargs: handlers)
    monkeypatch.setattr(runner, "reconcile_outbox_events", reconcile)
    monkeypatch.setattr(runner, "dispatch_outbox_batch", dispatch)

    result = runner._run_outbox_maintenance(
        session_factory,
        worker_id="test-worker",
        batch_size=25,
    )

    assert result == (4, 2, 1, 1)
    assert len(sessions) == 1
    assert sessions[0].committed
    dispatch.assert_called_once()
    assert dispatch.call_args.kwargs["handlers"] is handlers


def test_session_maintenance_commits_expiry_batch(monkeypatch):
    sessions = []
    expired = Mock(return_value=4)

    def session_factory():
        session = FakeSession()
        sessions.append(session)
        return session

    monkeypatch.setattr(runner, "expire_due_agent_sessions", expired)
    assert runner._run_session_maintenance(session_factory, batch_size=25) == 4
    assert len(sessions) == 1
    assert sessions[0].committed and sessions[0].closed
    expired.assert_called_once_with(sessions[0], limit=25)


def test_production_worker_verifies_its_nobypassrls_database_role(monkeypatch):
    verification = Mock()
    monkeypatch.setattr(runner.settings, "app_env", "production")
    monkeypatch.setattr(runner.settings, "process_role", "worker")
    monkeypatch.setattr(runner, "worker_engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    monkeypatch.setattr(runner, "verify_postgres_role", verification)

    runner._verify_worker_database_role()

    verification.assert_called_once_with(
        runner.worker_engine, expected_bypassrls=False, require_rls=True,
        expected_role="agency_os_worker",
    )


def test_production_worker_fails_closed_for_wrong_process_role(monkeypatch):
    verification = Mock()
    monkeypatch.setattr(runner.settings, "app_env", "production")
    monkeypatch.setattr(runner.settings, "process_role", "api")
    monkeypatch.setattr(runner, "verify_postgres_role", verification)

    with pytest.raises(RuntimeError, match="PROCESS_ROLE=worker"):
        runner._verify_worker_database_role()

    verification.assert_not_called()


def test_nonproduction_worker_skips_production_database_role_verification(monkeypatch):
    verification = Mock()
    monkeypatch.setattr(runner.settings, "app_env", "test")
    monkeypatch.setattr(
        runner,
        "worker_engine",
        SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    monkeypatch.setattr(runner, "verify_postgres_role", verification)

    runner._verify_worker_database_role()

    verification.assert_not_called()


def test_production_worker_does_not_poll_when_database_role_verification_fails(monkeypatch):
    monkeypatch.setattr(runner.settings, "app_env", "production")
    monkeypatch.setattr(runner.settings, "process_role", "worker")

    def reject_role(*args, **kwargs):
        raise RuntimeError("unsafe PostgreSQL role")

    scopes = Mock()
    monkeypatch.setattr(runner, "worker_engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    monkeypatch.setattr(runner, "verify_postgres_role", reject_role)
    monkeypatch.setattr(runner, "claim_worker_maintenance_scope", scopes)

    with pytest.raises(RuntimeError, match="unsafe PostgreSQL role"):
        runner.run_worker(
            stop_event=StopAfterWait(),
            worker_id="production-worker",
            session_factory=FakeSession,
        )

    scopes.assert_not_called()



def test_provider_usage_reconciliation_runs_only_when_managed_agents_is_enabled(monkeypatch):
    runtime = object()
    monkeypatch.setattr(runner, "is_runtime_available", lambda name: name == "claude_managed_agents")
    get_runtime = Mock(return_value=runtime)
    reconcile = Mock(return_value={"reconciled": 2, "pending": 1, "skipped": 3})
    monkeypatch.setattr(runner, "get_runtime", get_runtime)
    monkeypatch.setattr(runner, "reconcile_abandoned_managed_agent_usage", reconcile)

    result = runner._run_provider_usage_reconciliation(lambda: None, batch_size=50)

    assert result == 2
    get_runtime.assert_called_once_with("claude_managed_agents")
    reconcile.assert_called_once()
    assert reconcile.call_args.kwargs["runtime"] is runtime
    assert reconcile.call_args.kwargs["limit"] == 10


def test_provider_usage_reconciliation_is_noop_when_runtime_is_disabled(monkeypatch):
    monkeypatch.setattr(runner, "is_runtime_available", lambda _name: False)
    get_runtime = Mock()
    reconcile = Mock()
    monkeypatch.setattr(runner, "get_runtime", get_runtime)
    monkeypatch.setattr(runner, "reconcile_abandoned_managed_agent_usage", reconcile)

    assert runner._run_provider_usage_reconciliation(lambda: None, batch_size=50) == 0
    get_runtime.assert_not_called()
    reconcile.assert_not_called()



def test_worker_skips_global_retention_after_shutdown_is_requested(monkeypatch):
    stop_event = StopAfterWait()
    session_factory = FakeSession
    retention = Mock(return_value=0)
    claim = Mock()

    def request_shutdown(*args, **kwargs):
        stop_event.stopped = True
        return None

    claim.side_effect = request_shutdown
    monkeypatch.setattr(runner, "claim_worker_maintenance_scope", claim)
    monkeypatch.setattr(runner, "_run_browser_session_retention", retention)

    runner.run_worker(
        stop_event=stop_event,
        worker_id="shutdown-worker",
        session_factory=session_factory,
        processor=Mock(return_value=None),
        clock=lambda: 100.0,
    )

    retention.assert_not_called()



def test_worker_stops_starting_maintenance_stages_after_shutdown(monkeypatch):
    stop_event = StopAfterWait()
    capability = SimpleNamespace(
        org_id="org-1", workspace_id="workspace-1", token=b"x" * 32,
        worker_id="shutdown-worker", lease_seconds=120,
    )

    class NoopHeartbeat:
        def __init__(self, session_factory, lease_seconds):
            pass
        def start(self):
            pass
        def assert_healthy(self):
            pass
        def stop(self):
            pass

    monkeypatch.setattr(runner, "MaintenanceLeaseHeartbeat", NoopHeartbeat)
    claim = Mock(return_value=capability)
    monkeypatch.setattr(runner, "claim_worker_maintenance_scope", claim)
    monkeypatch.setattr(
        runner, "scoped_worker_workspace_session_factory",
        lambda capability, factory: factory,
    )
    release = Mock()
    monkeypatch.setattr(runner, "_release_maintenance_scope", release)

    def maintenance_then_shutdown(*args, **kwargs):
        stop_event.stopped = True
        return (0, 0, 0)

    maintenance = Mock(side_effect=maintenance_then_shutdown)
    session_maintenance = Mock(return_value=0)
    retention = Mock(return_value={
        "agent_sessions_scrubbed": 0,
        "tool_payloads_purged": 0,
        "artifact_extracted_content_purged": 0,
    })
    outbox = Mock(return_value=(0, 0, 0, 0))
    provider_usage = Mock(return_value=0)
    browser_retention = Mock(return_value=0)
    monkeypatch.setattr(runner, "_run_maintenance", maintenance)
    monkeypatch.setattr(runner, "_run_session_maintenance", session_maintenance)
    monkeypatch.setattr(runner, "_run_retention_maintenance", retention)
    monkeypatch.setattr(runner, "_run_outbox_maintenance", outbox)
    monkeypatch.setattr(runner, "_run_provider_usage_reconciliation", provider_usage)
    monkeypatch.setattr(runner, "_run_browser_session_retention", browser_retention)

    runner.run_worker(
        stop_event=stop_event,
        worker_id="shutdown-worker",
        session_factory=FakeSession,
        processor=Mock(),
        clock=lambda: 100.0,
    )

    maintenance.assert_called_once()
    session_maintenance.assert_not_called()
    retention.assert_not_called()
    outbox.assert_not_called()
    provider_usage.assert_not_called()
    browser_retention.assert_not_called()
    release.assert_called_once()


def test_run_red_team_attempts_is_bounded_and_stops_when_queue_is_empty(monkeypatch):
    monkeypatch.setattr(runner.settings, "red_team_synthetic_runner_enabled", True)
    processor = Mock(side_effect=[True, True, False])
    monkeypatch.setattr(runner, "process_one_red_team_attempt", processor)
    factory = Mock()

    from threading import Event
    stop_event = Event()
    assert runner._run_red_team_attempts(
        factory, worker_id="worker-1", batch_size=50, stop_event=stop_event,
    ) == 2
    assert processor.call_count == 3
    assert all(call.kwargs["cancel_event"] is stop_event for call in processor.call_args_list)
    assert all(call.kwargs["session_factory"] is factory for call in processor.call_args_list)
    assert all(call.kwargs["worker_id"] == "worker-1" for call in processor.call_args_list)
    assert all(call.kwargs["lease_seconds"] <= 300 for call in processor.call_args_list)


def test_run_red_team_attempts_does_not_claim_after_shutdown_requested(monkeypatch):
    from threading import Event

    stop_event = Event()
    stop_event.set()
    processor = Mock(side_effect=AssertionError("shutdown must prevent new attempt claims"))
    monkeypatch.setattr(runner, "process_one_red_team_attempt", processor)

    assert runner._run_red_team_attempts(
        Mock(), worker_id="worker-1", batch_size=10, stop_event=stop_event,
    ) == 0
    processor.assert_not_called()


def test_run_red_team_attempts_injects_synthetic_registry_only_when_enabled(monkeypatch):
    monkeypatch.setattr(runner.settings, "red_team_synthetic_runner_enabled", True)
    processor = Mock(side_effect=[True, False])
    monkeypatch.setattr(runner, "process_one_red_team_attempt", processor)

    processed = runner._run_red_team_attempts(
        lambda: FakeSession(),
        worker_id="synthetic-worker",
        batch_size=5,
        evidence_storage=object(),
    )

    assert processed == 1
    assert processor.call_count == 2
    expected_ids = {
        "llm.prompt-injection.synthetic.v1",
        "llm.secret-disclosure.synthetic.v1",
        "rag.workspace-isolation.synthetic.v1",
        "agent.tool-authorization.synthetic.v1",
        "api.object-authorization.synthetic.v1",
        "data.secret-redaction.synthetic.v1",
    }
    for call in processor.call_args_list:
        assert call.kwargs["synthetic_only"] is True
        assert set(call.kwargs["scenario_runners"]) == expected_ids


def test_run_red_team_attempts_keeps_synthetic_registry_disabled_by_default(monkeypatch):
    monkeypatch.setattr(runner.settings, "red_team_synthetic_runner_enabled", False)
    processor = Mock(side_effect=AssertionError("disabled scheduler must not claim attempts"))
    monkeypatch.setattr(runner, "process_one_red_team_attempt", processor)

    assert runner._run_red_team_attempts(
        lambda: FakeSession(),
        worker_id="default-worker",
        batch_size=1,
        evidence_storage=object(),
    ) == 0

    processor.assert_not_called()


def test_task_completion_watchdog_is_disabled_by_default(monkeypatch):
    monkeypatch.setattr(runner.settings, "task_completion_watchdog_enabled", False)
    create_reviews = Mock(side_effect=AssertionError("disabled watchdog must not create reviews"))
    monkeypatch.setattr(runner, "create_completion_review_tasks", create_reviews)
    factory = Mock(side_effect=AssertionError("disabled watchdog must not open a session"))

    assert runner._run_task_completion_watchdog(
        factory,
        org_id="org-1",
        workspace_id="workspace-1",
        batch_size=10,
    ) == 0
    factory.assert_not_called()
    create_reviews.assert_not_called()


def test_task_completion_watchdog_commits_inside_the_scoped_session_when_enabled(monkeypatch):
    monkeypatch.setattr(runner.settings, "task_completion_watchdog_enabled", True)
    create_reviews = Mock(return_value=2)
    monkeypatch.setattr(runner, "create_completion_review_tasks", create_reviews)
    session = FakeSession()
    factory = Mock(return_value=session)

    assert runner._run_task_completion_watchdog(
        factory,
        org_id="org-1",
        workspace_id="workspace-1",
        batch_size=50,
    ) == 2
    assert session.committed is True
    assert session.closed is True
    create_reviews.assert_called_once_with(
        session,
        org_id="org-1",
        workspace_id="workspace-1",
        limit=20,
        lookback_hours=runner.settings.task_completion_watchdog_lookback_hours,
    )
