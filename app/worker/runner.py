import logging
import time
from threading import Event, Thread
from typing import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.artifact_storage import PrivateObjectStorage
from app.db import (
    WorkerSessionLocal,
    worker_engine,
    verify_postgres_role,
    scoped_worker_workspace_session_factory,
)
from app.worker.processor import process_one_execution
from app.integrations.runtime_registry import is_runtime_available
from app.worker.runtime_factory import get_runtime
from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage
from app.mcp_vault_cleanup import cleanup_pending_mcp_vault_credentials
from app.machine_identity import expire_due_agent_sessions
from app.retention import purge_due_retention_data
from app.deletion_governance import process_deletion_requests
from app.outbox_handlers import build_outbox_handlers
from app.outbox_service import dispatch_outbox_batch, reconcile_outbox_events, summarize_outbox
from app.operational_alert_service import sync_outbox_alerts
from app.worker_service import (
    expire_due_queued_executions,
    promote_due_retries,
    recover_expired_execution_leases,
    queue_ready_delegations,
    claim_worker_maintenance_scope,
    recover_expired_red_team_attempts,
)
from app.worker.red_team_processor import process_one_red_team_attempt
from app.red_team_synthetic import SyntheticSecurityTarget, build_synthetic_scenario_runners
from app.task_watchdog import create_completion_review_tasks
from app.red_team_evidence_reconciliation_worker import reconcile_red_team_evidence_in_scoped_workspace
from app.red_team_evidence_orphan_worker import reconcile_orphan_inventory_page

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Session]
ExecutionProcessor = Callable[..., str | None]


def _verify_worker_database_role() -> None:
    """Verify the dedicated NOBYPASSRLS role before production worker startup."""
    if settings.app_env.lower() != "production":
        return
    if settings.process_role != "worker":
        raise RuntimeError("Worker process must use PROCESS_ROLE=worker in production")
    if worker_engine.dialect.name != "postgresql":
        raise RuntimeError("Production worker execution requires PostgreSQL")
    verify_postgres_role(
        worker_engine,
        expected_bypassrls=False,
        require_rls=True,
        expected_role="agency_os_worker",
    )


def _run_maintenance(
    session_factory: SessionFactory,
    batch_size: int,
) -> tuple[int, int, int]:
    """Run maintenance only inside the supplied organization/workspace scope."""
    with session_factory() as db:
        expire_due_queued_executions(db, limit=batch_size)
        promoted_count = promote_due_retries(db, limit=batch_size)
        db.commit()

    with session_factory() as db:
        recovered_count = recover_expired_execution_leases(db, limit=batch_size)
        queued_delegations = queue_ready_delegations(db, limit=batch_size)
        db.commit()

    return promoted_count, recovered_count, queued_delegations




def _run_red_team_recovery(
    session_factory: SessionFactory,
    batch_size: int,
) -> int:
    """Recover expired Red Team leases only inside the active workspace."""
    with session_factory() as db:
        recovered = recover_expired_red_team_attempts(
            db, batch_size=min(batch_size, 100),
        )
        db.commit()
    return recovered


def _run_red_team_attempts(
    session_factory: SessionFactory,
    *,
    worker_id: str,
    batch_size: int,
    evidence_storage: PrivateObjectStorage | None = None,
    stop_event: Event | None = None,
) -> int:
    """Process only founder-authorized synthetic assessments on this worker.

    Strix is intentionally not loaded into this process. A future Strix worker
    must implement the separately reviewed isolated-runner contract and may not
    inherit this in-process fixture adapter.
    """
    if not settings.red_team_synthetic_runner_enabled:
        return 0
    processed = 0
    synthetic_runners = build_synthetic_scenario_runners(SyntheticSecurityTarget())
    for _ in range(min(batch_size, 10)):
        if stop_event is not None and stop_event.is_set():
            break
        if not process_one_red_team_attempt(
            session_factory=session_factory,
            worker_id=worker_id,
            lease_seconds=min(settings.worker_lease_seconds, 300),
            evidence_storage=evidence_storage,
            cancel_event=stop_event,
            scenario_runners=synthetic_runners,
            synthetic_only=True,
        ):
            break
        processed += 1
    return processed


def _run_task_completion_watchdog(
    session_factory: SessionFactory,
    *,
    org_id: str,
    workspace_id: str,
    batch_size: int,
) -> int:
    """Create idempotent QA review tasks inside the currently leased workspace."""
    if not settings.task_completion_watchdog_enabled:
        return 0
    with session_factory() as db:
        created = create_completion_review_tasks(
            db,
            org_id=org_id,
            workspace_id=workspace_id,
            limit=min(batch_size, 20),
            lookback_hours=settings.task_completion_watchdog_lookback_hours,
        )
        db.commit()
    return created


def _run_provider_usage_reconciliation(
    session_factory: SessionFactory,
    batch_size: int,
) -> int:
    """Recover missing usage only when the Managed Agents runtime is configured."""
    if not is_runtime_available("claude_managed_agents"):
        return 0
    runtime = get_runtime("claude_managed_agents")
    result = reconcile_abandoned_managed_agent_usage(
        session_factory,
        runtime=runtime,
        limit=min(batch_size, 10),
    )
    return result["reconciled"]




def _run_mcp_vault_cleanup(
    session_factory: SessionFactory,
    *,
    worker_id: str,
    batch_size: int,
) -> int:
    """Archive revoked provider credentials inside the current workspace lease."""
    if not is_runtime_available("claude_managed_agents"):
        return 0
    runtime = get_runtime("claude_managed_agents")
    return cleanup_pending_mcp_vault_credentials(
        session_factory,
        runtime=runtime,
        worker_id=worker_id,
        limit=min(batch_size, 10),
    )


def _run_session_maintenance(
    session_factory: SessionFactory,
    batch_size: int,
) -> int:
    """Expire machine sessions only within the selected workspace."""
    with session_factory() as db:
        expired_count = expire_due_agent_sessions(db, limit=batch_size)
        db.commit()
    return expired_count


def _run_deletion_maintenance(session_factory: SessionFactory, batch_size: int) -> int:
    return process_deletion_requests(session_factory, limit=min(batch_size, 20))


def _run_retention_maintenance(
    session_factory: SessionFactory,
    batch_size: int,
) -> dict[str, int]:
    """Scrub eligible session descriptions and tool payloads in one workspace."""
    with session_factory() as db:
        result = purge_due_retention_data(
            db,
            limit=min(batch_size, 1000),
            agent_session_days=settings.agent_session_metadata_retention_days,
            tool_invocation_payload_days=settings.tool_invocation_payload_retention_days,
            artifact_extracted_text_days=settings.artifact_extracted_text_retention_days,
        )
        db.commit()
    return result


def _run_browser_session_retention(
    session_factory: SessionFactory,
    batch_size: int,
) -> int:
    """Run the bounded SECURITY DEFINER retention operation; no table-wide bypass."""
    with session_factory() as db:
        deleted = db.execute(
            text(
                "SELECT agency_os_private.prune_expired_browser_sessions("
                ":retention_days, :batch_size)"
            ),
            {
                "retention_days": settings.browser_session_retention_days,
                "batch_size": min(batch_size, 1000),
            },
        ).scalar_one()
        db.commit()
    return int(deleted)


def _run_outbox_maintenance(
    session_factory: SessionFactory,
    *,
    worker_id: str,
    batch_size: int,
    artifact_storage: PrivateObjectStorage | None = None,
    artifact_scanner: object | None = None,
) -> tuple[int, int, int, int]:
    """Reconcile and dispatch only events visible in the selected workspace."""
    dead_lettered = 0
    requeued = 0
    telephony_provider = None
    automation_provider = None
    email_provider = None
    mock_flags = (
        settings.mock_telephony_dispatch_enabled,
        settings.mock_automation_dispatch_enabled,
        settings.mock_email_dispatch_enabled,
    )
    if any(mock_flags) and settings.app_env.lower() not in {"development", "test"}:
        raise RuntimeError("Mock outbox providers are restricted to development/test environments")
    if settings.mock_telephony_dispatch_enabled:
        from app.telephony.providers.base import MockTelephonyProvider
        telephony_provider = MockTelephonyProvider()
    if settings.mock_automation_dispatch_enabled:
        from app.integrations.mock_automation import MockAutomationProvider
        automation_provider = MockAutomationProvider()
    if settings.mock_email_dispatch_enabled:
        from app.outreach.providers.base import MockEmailProvider
        email_provider = MockEmailProvider()

    with session_factory() as db:
        requeued, dead_lettered = reconcile_outbox_events(db, limit=min(batch_size, 250))
        db.commit()

    handlers = build_outbox_handlers(
        session_factory=session_factory,
        artifact_session_factory=session_factory,
        artifact_storage=artifact_storage,
        artifact_scanner=artifact_scanner,
        telephony_provider=telephony_provider,
        automation_provider=automation_provider,
        email_provider=email_provider,
    )
    if not handlers:
        return 0, 0, dead_lettered, requeued

    published, retried, dispatched_dead = dispatch_outbox_batch(
        session_factory,
        worker_id=worker_id,
        handlers=handlers,
        limit=min(batch_size, 250),
        lease_seconds=settings.outbox_lease_seconds,
        base_retry_seconds=settings.outbox_base_retry_seconds,
        max_retry_seconds=settings.outbox_max_retry_seconds,
    )
    return published, retried, dead_lettered + dispatched_dead, requeued


def _run_outbox_alert_reconciliation(
    session_factory: SessionFactory,
    *,
    org_id: str,
    workspace_id: str,
) -> dict[str, int]:
    """Persist outbox warning transitions inside the exact leased workspace."""
    with session_factory() as db:
        summary = summarize_outbox(
            db, org_id=org_id, workspace_id=workspace_id,
        )
        result = sync_outbox_alerts(
            db,
            org_id=org_id,
            workspace_id=workspace_id,
            summary=summary,
        )
        db.commit()
    return result


class MaintenanceLeaseHeartbeat:
    """Keep a workspace capability alive while bounded maintenance runs."""

    def __init__(self, session_factory: SessionFactory, lease_seconds: int) -> None:
        self.session_factory = session_factory
        self.lease_seconds = lease_seconds
        self.interval_seconds = min(30.0, lease_seconds / 3)
        self._stop = Event()
        self._thread: Thread | None = None
        self._error: Exception | None = None

    def start(self) -> None:
        self._thread = Thread(
            target=self._run, name="worker-maintenance-lease-heartbeat", daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                with self.session_factory() as db:
                    renewed = db.execute(text(
                        "SELECT agency_os_private.renew_worker_maintenance_scope(:lease_seconds)"
                    ), {"lease_seconds": self.lease_seconds}).scalar_one()
                    if renewed is not True:
                        raise RuntimeError("Worker maintenance capability could not be renewed")
                    db.commit()
            except Exception as exc:
                self._error = exc
                self._stop.set()
                return

    def assert_healthy(self) -> None:
        if self._error is not None:
            raise RuntimeError("Worker maintenance lease renewal failed") from self._error

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(5.0, self.interval_seconds))
            if self._thread.is_alive():
                raise RuntimeError("Worker maintenance heartbeat did not stop cleanly")


def _release_maintenance_scope(session_factory: SessionFactory) -> None:
    """Release the current workspace lease after all bounded maintenance work."""
    with session_factory() as db:
        released = db.execute(text(
            "SELECT agency_os_private.release_worker_maintenance_scope()"
        )).scalar_one()
        if released is not True:
            raise RuntimeError("Worker maintenance lease could not be released")
        db.commit()


def run_worker(
    stop_event: Event,
    worker_id: str,
    session_factory: SessionFactory = WorkerSessionLocal,
    processor: ExecutionProcessor = process_one_execution,
    lease_seconds: int | None = None,
    poll_interval_seconds: float | None = None,
    maintenance_interval_seconds: int | None = None,
    maintenance_batch_size: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    red_team_evidence_storage: PrivateObjectStorage | None = None,
    artifact_storage: PrivateObjectStorage | None = None,
    artifact_scanner: object | None = None,
) -> None:
    """Process executions globally; maintenance uses one leased workspace at a time."""
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id must be a non-empty string")
    if len(worker_id) > 160:
        raise ValueError("worker_id must be 160 characters or fewer")

    lease_seconds = settings.worker_lease_seconds if lease_seconds is None else lease_seconds
    poll_interval_seconds = settings.worker_poll_interval_seconds if poll_interval_seconds is None else poll_interval_seconds
    maintenance_interval_seconds = settings.worker_maintenance_interval_seconds if maintenance_interval_seconds is None else maintenance_interval_seconds
    maintenance_batch_size = settings.worker_maintenance_batch_size if maintenance_batch_size is None else maintenance_batch_size

    if not 15 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 15 and 3600")
    if not 0.1 <= poll_interval_seconds <= 60:
        raise ValueError("poll_interval_seconds must be between 0.1 and 60")
    if maintenance_interval_seconds < 1:
        raise ValueError("maintenance_interval_seconds must be at least 1")
    if not 1 <= maintenance_batch_size <= 1000:
        raise ValueError("maintenance_batch_size must be between 1 and 1000")

    _verify_worker_database_role()

    next_maintenance_at = 0.0
    logger.info("Worker started: worker_id=%s", worker_id)

    while not stop_event.is_set():
        did_work = False
        now = clock()

        if now >= next_maintenance_at:
            cursor_workspace_id = None
            totals = [0] * 17
            while not stop_event.is_set():
                # The database chooses exactly one workspace. The worker never
                # receives an unscoped tenant inventory or chooses a tenant ID.
                with session_factory() as claim_db:
                    capability = claim_worker_maintenance_scope(
                        claim_db, worker_id=worker_id,
                        after_workspace_id=cursor_workspace_id,
                    )
                    claim_db.commit()
                if capability is None:
                    break

                scoped_factory = scoped_worker_workspace_session_factory(
                    capability, session_factory,
                )
                lease_heartbeat = MaintenanceLeaseHeartbeat(
                    scoped_factory, capability.lease_seconds,
                )
                lease_heartbeat.start()
                try:
                    # Each stage is bounded. A shutdown signal cannot safely
                    # interrupt an in-flight database transaction, but it prevents
                    # the worker from starting the next stage after that transaction
                    # returns. The capability is still released in finally.
                    promoted = recovered = queued = 0
                    expired_sessions = 0
                    deletion_requests = 0
                    retention = {
                        "agent_sessions_scrubbed": 0,
                        "tool_payloads_purged": 0,
                        "artifact_extracted_content_purged": 0,
                    }
                    published = retried = dead = requeued = 0
                    usage_reconciled = 0
                    vault_credentials_archived = 0
                    red_team_recovered = 0
                    red_team_processed = 0
                    evidence_reconciled = {"checked": 0, "verified": 0, "missing": 0, "unverified": 0}
                    orphan_inventory = {"observed": 0, "recorded": 0, "complete": False, "status": "disabled"}

                    if not stop_event.is_set():
                        promoted, recovered, queued = _run_maintenance(
                            scoped_factory, maintenance_batch_size,
                        )
                    if not stop_event.is_set() and settings.task_completion_watchdog_enabled:
                        _run_task_completion_watchdog(
                            scoped_factory,
                            org_id=capability.org_id,
                            workspace_id=capability.workspace_id,
                            batch_size=maintenance_batch_size,
                        )
                    if not stop_event.is_set():
                        red_team_recovered = _run_red_team_recovery(
                            scoped_factory, maintenance_batch_size,
                        )
                    if not stop_event.is_set():
                        red_team_processed = _run_red_team_attempts(
                            scoped_factory, worker_id=worker_id,
                            batch_size=maintenance_batch_size,
                            evidence_storage=red_team_evidence_storage,
                            stop_event=stop_event,
                        )
                    if not stop_event.is_set() and red_team_evidence_storage is not None:
                        evidence_reconciled = reconcile_red_team_evidence_in_scoped_workspace(
                            scoped_session_factory=scoped_factory,
                            storage=red_team_evidence_storage,
                            limit=min(25, maintenance_batch_size),
                        )
                    if not stop_event.is_set() and red_team_evidence_storage is not None:
                        orphan_inventory = reconcile_orphan_inventory_page(
                            scoped_session_factory=scoped_factory,
                            storage=red_team_evidence_storage,
                            org_id=capability.org_id,
                            workspace_id=capability.workspace_id,
                            limit=min(100, maintenance_batch_size),
                        )
                    if not stop_event.is_set():
                        expired_sessions = _run_session_maintenance(
                            scoped_factory, maintenance_batch_size,
                        )
                    if not stop_event.is_set():
                        deletion_requests = _run_deletion_maintenance(scoped_factory, maintenance_batch_size)
                        retention = _run_retention_maintenance(
                            scoped_factory, maintenance_batch_size,
                        )
                    if not stop_event.is_set():
                        published, retried, dead, requeued = _run_outbox_maintenance(
                            scoped_factory,
                            worker_id=worker_id,
                            batch_size=maintenance_batch_size,
                            artifact_storage=artifact_storage,
                            artifact_scanner=artifact_scanner,
                        )
                    if not stop_event.is_set():
                        _run_outbox_alert_reconciliation(
                            scoped_factory,
                            org_id=capability.org_id,
                            workspace_id=capability.workspace_id,
                        )
                    if not stop_event.is_set():
                        usage_reconciled = _run_provider_usage_reconciliation(
                            scoped_factory, maintenance_batch_size,
                        )
                    if not stop_event.is_set():
                        vault_credentials_archived = _run_mcp_vault_cleanup(
                            scoped_factory,
                            worker_id=worker_id,
                            batch_size=maintenance_batch_size,
                        )
                    lease_heartbeat.assert_healthy()
                finally:
                    try:
                        lease_heartbeat.stop()
                    finally:
                        try:
                            _release_maintenance_scope(scoped_factory)
                        except Exception:
                            logger.exception(
                                "Could not explicitly release maintenance scope; lease expiry will recover it"
                            )

                totals[0] += promoted
                totals[1] += recovered
                totals[2] += queued
                totals[3] += expired_sessions
                totals[4] += published
                totals[5] += retried
                totals[6] += dead + requeued
                totals[7] += retention["agent_sessions_scrubbed"]
                totals[8] += retention["tool_payloads_purged"]
                totals[9] += usage_reconciled
                totals[10] += red_team_recovered
                totals[11] += red_team_processed
                totals[12] += evidence_reconciled["checked"]
                totals[13] += vault_credentials_archived
                totals[14] += orphan_inventory["observed"]
                totals[15] += retention.get("artifact_extracted_content_purged", 0)
                totals[16] += deletion_requests
                cursor_workspace_id = capability.workspace_id
                did_work = did_work or any((
                    promoted, recovered, queued, expired_sessions,
                    published, retried, dead, requeued, usage_reconciled,
                    vault_credentials_archived,
                    red_team_recovered, red_team_processed, evidence_reconciled["checked"],
                    retention["agent_sessions_scrubbed"], retention["tool_payloads_purged"],
                    retention.get("artifact_extracted_content_purged", 0), deletion_requests,
                    orphan_inventory["observed"],
                ))

            # A shutdown request stops scheduling additional maintenance work.
            # Workspace-scoped work above is already bounded and releases its
            # capability in finally; do not start another global sweep on exit.
            pruned_browser_sessions = 0
            if not stop_event.is_set():
                pruned_browser_sessions = _run_browser_session_retention(
                    session_factory, maintenance_batch_size,
                )
            if any(totals) or pruned_browser_sessions:
                logger.info(
                    "Capability-scoped worker maintenance completed: promoted=%s recovered=%s "
                    "delegated_queued=%s red_team_attempts_recovered=%s red_team_attempts_processed=%s sessions_expired=%s outbox_published=%s "
                    "outbox_retried=%s outbox_reconciled=%s provider_usage_reconciled=%s agent_session_metadata_scrubbed=%s "
                    "tool_payloads_purged=%s artifact_extracted_content_purged=%s red_team_evidence_reconciled=%s red_team_orphan_inventory_observed=%s browser_sessions_pruned=%s vault_credentials_archived=%s deletion_requests=%s",
                    totals[0], totals[1], totals[2], totals[10], totals[11], totals[3], totals[4], totals[5], totals[6], totals[9], totals[7], totals[8], totals[15], totals[12], totals[14], pruned_browser_sessions, totals[13], totals[16],
                )
            next_maintenance_at = clock() + maintenance_interval_seconds

        if stop_event.is_set():
            break

        execution_id = processor(
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            session_factory=session_factory,
        )
        if execution_id is not None:
            did_work = True

        if not did_work and not stop_event.is_set():
            stop_event.wait(poll_interval_seconds)

    logger.info("Worker stopping: worker_id=%s", worker_id)
