import json
import threading
import re
import uuid
from datetime import datetime, timezone

from app.audit import record_event
from app.data_protection import DataProtectionBlocked, protect_execution_request, protect_execution_result
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import WorkerSessionLocal, scoped_worker_capability_session_factory
from app.integrations.runtime import (
    ExecutionRequest,
    ExecutionResult,
    RuntimeExecutionError,
    RuntimeManualReviewRequired,
    RuntimeCancelled,
    RuntimePaused,
    RuntimeNotConfiguredError,
    RuntimeTransientError,
)
from app.worker.runtime_factory import get_runtime
from app.worker.tool_executor import build_machine_mcp_session_preparer, build_machine_tool_executor
from app.execution_controls import (
    acknowledge_execution_cancel,
    get_execution_control_request,
)
from app.execution_service import current_execution_authorization_error
from app.worker_service import (
    LeaseExpired,
    claim_next_execution,
    complete_execution,
    ExecutionDeadlineExceeded,
    fail_execution,
    heartbeat_execution,
    start_execution,
    attach_external_run_id,
    claim_worker_execution_capability,
)
SessionFactory = Callable[[], Session]

MAX_RUNTIME_PROVIDER_LENGTH = 80
MAX_RUNTIME_RUN_ID_LENGTH = 200
MAX_RUNTIME_DETAIL_LENGTH = 16000
MAX_RUNTIME_RESULT_BYTES = 32768


_PROVIDER_ORCHESTRATION_EVENT_STATUSES = {
    "session.thread_created": "created",
    "session.thread_status_running": "running",
    "session.thread_status_idle": "idle",
    "session.thread_status_rescheduled": "rescheduled",
    "session.thread_status_terminated": "terminated",
    "agent.thread_message_received": "message_received",
    "agent.thread_message_sent": "message_sent",
    "workflow_run.created": "created",
    "workflow_run.status_running": "running",
    "workflow_run.status_idle": "idle",
    "workflow_run.status_ended": "ended",
    "workflow_run.error": "error",
    "workflow_run.phase_started": "phase_started",
    "workflow_run.phase_ended": "phase_ended",
    "user.define_outcome": "defined",
    "span.outcome_evaluation_start": "evaluating",
    "span.outcome_evaluation_ongoing": "evaluating",
    "span.outcome_evaluation_end": "ended",
}
_PROVIDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,200}$")


def validate_provider_orchestration_snapshot(
    snapshot: dict, *, expected_session_id: str,
) -> dict:
    """Revalidate adapter output at the worker's durable audit-write boundary."""
    required = {
        "provider_event_id", "provider_session_id", "provider_event_type",
        "status", "session_thread_id", "workflow_run_id", "agent_name",
        "phase_id", "workflow_result_type", "outcome_id", "outcome_result",
        "outcome_iteration", "processed_at", "os_agent_id", "os_agent_version_id",
    }
    if not isinstance(snapshot, dict) or set(snapshot) != required:
        raise ValueError("Provider orchestration event snapshot shape is invalid")
    if (
        not isinstance(expected_session_id, str)
        or _PROVIDER_ID_PATTERN.fullmatch(expected_session_id) is None
        or snapshot["provider_session_id"] != expected_session_id
        or not isinstance(snapshot["provider_event_id"], str)
        or _PROVIDER_ID_PATTERN.fullmatch(snapshot["provider_event_id"]) is None
    ):
        raise ValueError("Provider orchestration event/session identity is invalid")
    event_type = snapshot["provider_event_type"]
    if (
        not isinstance(event_type, str)
        or event_type not in _PROVIDER_ORCHESTRATION_EVENT_STATUSES
        or snapshot["status"] != _PROVIDER_ORCHESTRATION_EVENT_STATUSES[event_type]
    ):
        raise ValueError("Provider orchestration event type/status is invalid")

    thread_id = snapshot["session_thread_id"]
    thread_event = event_type.startswith("session.thread_") or event_type.startswith("agent.thread_message_")
    if thread_id is not None and (
        not isinstance(thread_id, str) or _PROVIDER_ID_PATTERN.fullmatch(thread_id) is None
    ):
        raise ValueError("Provider orchestration thread identity is invalid")
    if thread_event and thread_id is None:
        raise ValueError("Provider orchestration thread event is missing its thread identity")

    workflow_id = snapshot["workflow_run_id"]
    if workflow_id is not None and (
        not isinstance(workflow_id, str) or _PROVIDER_ID_PATTERN.fullmatch(workflow_id) is None
    ):
        raise ValueError("Provider workflow identity is invalid")

    agent_name = snapshot["agent_name"]
    if agent_name is not None and (
        not isinstance(agent_name, str) or not 1 <= len(agent_name) <= 120
        or any(not char.isprintable() for char in agent_name)
    ):
        raise ValueError("Provider agent attribution is invalid")
    phase_id = snapshot["phase_id"]
    if phase_id is not None and (
        not isinstance(phase_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", phase_id) is None
    ):
        raise ValueError("Provider workflow phase identity is invalid")
    workflow_result = snapshot["workflow_result_type"]
    if workflow_result is not None and (
        not isinstance(workflow_result, str)
        or workflow_result not in {"completed", "error", "stopped"}
    ):
        raise ValueError("Provider workflow result is invalid")

    outcome_event = event_type.startswith("span.outcome_") or event_type == "user.define_outcome"
    outcome_id = snapshot["outcome_id"]
    if outcome_event:
        if not isinstance(outcome_id, str) or _PROVIDER_ID_PATTERN.fullmatch(outcome_id) is None:
            raise ValueError("Provider outcome identity is invalid")
    elif outcome_id is not None:
        raise ValueError("Unexpected provider outcome identity")
    outcome_result = snapshot["outcome_result"]
    if outcome_result is not None and (
        not isinstance(outcome_result, str)
        or outcome_result not in {
            "satisfied", "needs_revision", "max_iterations_reached", "failed", "interrupted",
        }
    ):
        raise ValueError("Provider outcome result is invalid")
    iteration = snapshot["outcome_iteration"]
    if iteration is not None and (
        isinstance(iteration, bool) or not isinstance(iteration, int) or not 0 <= iteration <= 20
    ):
        raise ValueError("Provider outcome iteration is invalid")
    processed_at = snapshot["processed_at"]
    if processed_at is not None and (
        not isinstance(processed_at, str) or len(processed_at) > 64
        or any(not char.isprintable() for char in processed_at)
    ):
        raise ValueError("Provider event processing timestamp is invalid")

    agent_id, version_id = snapshot["os_agent_id"], snapshot["os_agent_version_id"]
    if (agent_id is None) != (version_id is None):
        raise ValueError("Provider OS agent identity must include both agent and version identity")
    if agent_id is not None:
        try:
            if str(uuid.UUID(agent_id)) != agent_id or str(uuid.UUID(version_id)) != version_id:
                raise ValueError("non-canonical UUID")
        except (TypeError, ValueError, AttributeError):
            raise ValueError("Provider OS agent identity is invalid") from None
    return dict(snapshot)

class HeartbeatRenewalError(Exception):
    """Raised when the worker cannot confirm lease renewal."""

class HeartbeatShutdownError(Exception):
    """Raised when a heartbeat thread cannot stop within its deadline."""

@dataclass
class LeaseHeartbeat:
    session_factory: SessionFactory
    execution_id: str
    attempt_id: str
    worker_id: str
    lease_seconds: int
    interval_seconds: float | None = None

    _stop_event: threading.Event = field(default_factory=threading.Event, init=False)
    _thread: threading.Thread | None = field(default=None, init=False)
    _error: Exception | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if not 15 <= self.lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 15 and 3600")
        if self.interval_seconds is None:
            self.interval_seconds = self.lease_seconds / 3
        if not 0 < self.interval_seconds < self.lease_seconds:
            raise ValueError("Heartbeat interval must be shorter than the lease")

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"lease-heartbeat-{self.attempt_id}", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                with self.session_factory() as db:
                    heartbeat_execution(
                        db, execution_id=self.execution_id, attempt_id=self.attempt_id,
                        worker_id=self.worker_id, lease_seconds=self.lease_seconds,
                    )
                    if db.get_bind().dialect.name == "postgresql":
                        renewed = db.execute(text(
                            "SELECT agency_os_private.renew_worker_execution_capability()"
                        )).scalar_one()
                        if renewed is not True:
                            raise LeaseExpired("Worker capability could not be renewed")
                    db.commit()
            except Exception as exc:
                self._error = exc
                self._stop_event.set()
                return

    def assert_healthy(self) -> None:
        if self._error is None:
            return
        if isinstance(self._error, LeaseExpired):
            raise LeaseExpired("Worker execution lease is no longer valid.") from self._error
        raise HeartbeatRenewalError(
            "Worker could not confirm execution lease renewal."
        ) from self._error

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is None:
            return
        self._thread.join(timeout=settings.worker_heartbeat_shutdown_timeout_seconds)
        if self._thread.is_alive():
            raise HeartbeatShutdownError(
                "Heartbeat thread did not stop within its shutdown deadline. "
                "Worker process termination is required."
            )

def _record_failure(
    session_factory: SessionFactory, *, execution_id: str, attempt_id: str,
    worker_id: str, error_code: str, error_message: str, retryable: bool,
    provider_usage: dict | None = None,
) -> None:
    """Persist a sanitized failure in its own transaction."""
    with session_factory() as db:
        fail_execution(
            db, execution_id=execution_id, attempt_id=attempt_id, worker_id=worker_id,
            error_code=error_code, error_message=error_message, retryable=retryable,
            provider_usage=provider_usage,
        )
        db.commit()

def _serialize_result(result: ExecutionResult) -> dict:
    """Validate and serialize bounded, structured runtime output."""
    if not isinstance(result, ExecutionResult):
        raise ValueError("Runtime returned an invalid result type")
    if not isinstance(result.status, str):
        raise ValueError("Runtime returned an invalid status")
    if result.status != "succeeded":
        raise RuntimeExecutionError("Runtime did not report a successful execution.")
    if (
        not isinstance(result.provider, str) or not result.provider.strip()
        or len(result.provider) > MAX_RUNTIME_PROVIDER_LENGTH
    ):
        raise ValueError("Runtime returned an invalid provider")
    if result.external_run_id is not None and (
        not isinstance(result.external_run_id, str)
        or not result.external_run_id.strip()
        or len(result.external_run_id) > MAX_RUNTIME_RUN_ID_LENGTH
    ):
        raise ValueError("Runtime returned an invalid external run ID")
    if not isinstance(result.detail, str) or len(result.detail) > MAX_RUNTIME_DETAIL_LENGTH:
        raise ValueError("Runtime returned invalid detail")
    payload = {
        "provider": result.provider, "external_run_id": result.external_run_id,
        "status": "succeeded", "detail": result.detail,
    }
    if result.usage is not None:
        payload["usage"] = result.usage
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(serialized) > MAX_RUNTIME_RESULT_BYTES:
        raise ValueError("Runtime result exceeds the permitted size")
    return payload

def _record_data_protection_failure(
    session_factory: SessionFactory, *, execution_id: str, attempt_id: str,
    worker_id: str, org_id: str, workspace_id: str, reason_code: str,
    event_type: str,
) -> None:
    """Persist the policy block and failed attempt atomically; never send raw data."""
    try:
        with session_factory() as db:
            record_event(
                db, org_id, None, event_type, "execution", execution_id,
                workspace_id, {"reason_code": reason_code},
            )
            fail_execution(
                db, execution_id=execution_id, attempt_id=attempt_id,
                worker_id=worker_id, error_code="DATA_PROTECTION_BLOCKED",
                error_message="Execution blocked by data-protection policy.",
                retryable=False,
            )
            db.commit()
    except Exception:
        _record_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, error_code="DATA_PROTECTION_AUDIT_FAILED",
            error_message="Data-protection audit could not be persisted; provider execution was blocked.",
            retryable=True,
        )


def process_one_execution(
    *, worker_id: str, lease_seconds: int = 60,
    heartbeat_interval_seconds: float | None = None,
    session_factory: SessionFactory = WorkerSessionLocal,
) -> str | None:
    """Claim and process one execution; provider work runs outside DB transactions."""
    with session_factory() as db:
        if db.get_bind().dialect.name == "postgresql":
            capability = claim_worker_execution_capability(
                db, worker_id=worker_id, lease_seconds=lease_seconds,
            )
            if capability is None:
                return None
            execution_id, attempt_id = capability.execution_id, capability.attempt_id
            db.commit()
            # Every subsequent transaction re-establishes the database-verified
            # capability. No tenant GUC or workspace inventory authorizes reads.
            session_factory = scoped_worker_capability_session_factory(
                capability, session_factory,
            )
            from app.models import Execution, ExecutionAttempt
            with session_factory() as scoped_db:
                execution = scoped_db.query(Execution).filter_by(id=execution_id).one()
                attempt = scoped_db.query(ExecutionAttempt).filter_by(
                    id=attempt_id, execution_id=execution_id,
                ).one()
                attempt_number = attempt.attempt_number
                scoped_db.commit()
        else:
            claimed = claim_next_execution(
                db, worker_id=worker_id, lease_seconds=lease_seconds,
            )
            if claimed is None:
                return None
            execution, attempt = claimed
            execution_id, attempt_id = execution.id, attempt.id
            attempt_number = attempt.attempt_number
            db.commit()

    with session_factory() as db:
        execution, _ = start_execution(
            db, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, lease_seconds=lease_seconds,
        )
        if execution.status.value != "running":
            db.commit()
            return execution_id
        from app.models import Agent, AgentVersion, ExecutionAttempt, Task
        agent = db.query(Agent).filter_by(
            id=execution.agent_id, org_id=execution.org_id,
            workspace_id=execution.workspace_id,
        ).one()
        agent_version = None
        if execution.agent_version_id:
            agent_version = db.query(AgentVersion).filter_by(
                id=execution.agent_version_id,
                org_id=execution.org_id,
                workspace_id=execution.workspace_id,
                agent_id=execution.agent_id,
            ).one_or_none()
            if (
                agent_version is None
                or agent_version.runtime != execution.runtime
                or agent_version.data_class != execution.data_class
            ):
                fail_execution(
                    db,
                    execution_id=execution.id,
                    attempt_id=attempt_id,
                    worker_id=worker_id,
                    error_code="AGENT_VERSION_UNAVAILABLE",
                    error_message="Pinned agent configuration is unavailable or inconsistent.",
                    retryable=False,
                )
                db.commit()
                return execution.id
        authorization_error = current_execution_authorization_error(
            db, execution, agent,
        )
        if authorization_error is not None:
            error_code, error_message = authorization_error
            record_event(
                db,
                execution.org_id,
                None,
                "execution.authorization_revoked",
                "execution",
                execution.id,
                execution.workspace_id,
                {
                    "reason_code": error_code,
                    "required_capability_action": execution.required_capability_action,
                    "agent_version_id": execution.agent_version_id,
                },
            )
            fail_execution(
                db,
                execution_id=execution.id,
                attempt_id=attempt_id,
                worker_id=worker_id,
                error_code=error_code,
                error_message=error_message,
                retryable=False,
            )
            db.commit()
            return execution.id

        task = db.query(Task).filter_by(
            id=execution.task_id, org_id=execution.org_id,
            workspace_id=execution.workspace_id,
        ).one()
        prior_attempt = (
            db.query(ExecutionAttempt)
            .filter(
                ExecutionAttempt.execution_id == execution.id,
                ExecutionAttempt.runtime == execution.runtime,
                ExecutionAttempt.external_run_id.is_not(None),
            )
            .order_by(ExecutionAttempt.attempt_number.desc())
            .first()
        )

        def persist_provider_run(external_run_id: str) -> None:
            with session_factory() as callback_db:
                attach_external_run_id(
                    callback_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id, external_run_id=external_run_id,
                )
                callback_db.commit()

        def check_worker_lease() -> bool:
            try:
                heartbeat.assert_healthy()
                return True
            except Exception:
                return False

        execution_deadline_at = execution.deadline_at
        if execution_deadline_at is not None and execution_deadline_at.tzinfo is None:
            execution_deadline_at = execution_deadline_at.replace(tzinfo=timezone.utc)

        from app.knowledge_retrieval import retrieve_runtime_knowledge
        runtime_metadata = dict(execution.request_metadata or {})
        provider_outcome = runtime_metadata.pop("provider_outcome", None)
        if execution.runtime == "claude_managed_agents":
            approved_knowledge = retrieve_runtime_knowledge(
                db, org_id=execution.org_id, workspace_id=execution.workspace_id,
                data_class=execution.data_class,
            )
            if approved_knowledge:
                runtime_metadata["approved_knowledge"] = approved_knowledge

        provider_multiagent = None
        provider_agent_roster = {}
        if execution.runtime == "claude_managed_agents" and agent_version and (agent_version.runtime_config or {}).get("multiagent"):
            from app.managed_agent_orchestration import resolve_provider_multiagent
            try:
                provider_multiagent, provider_agent_roster = resolve_provider_multiagent(
                    db, org_id=execution.org_id, workspace_id=execution.workspace_id,
                    parent_agent_id=execution.agent_id, runtime_config=agent_version.runtime_config or {},
                )
            except ValueError:
                fail_execution(
                    db, execution_id=execution.id, attempt_id=attempt_id,
                    worker_id=worker_id, error_code="CLAUDE_AGENT_ROSTER_INVALID",
                    error_message="The pinned Claude specialist roster is unavailable or ineligible.",
                    retryable=False,
                )
                db.commit()
                return execution_id

        request = ExecutionRequest(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            task_id=execution.task_id, agent_id=execution.agent_id,
            data_class=execution.data_class, runtime=execution.runtime, execution_id=execution.id,
            deadline_at=execution_deadline_at,
            client_authorized=execution.client_authorized,
            agent_name=agent_version.name if agent_version else agent.name,
            agent_department=agent_version.department if agent_version else agent.department,
            agent_instructions=agent_version.instructions if agent_version else agent.instructions,
            runtime_config=(agent_version.runtime_config or {}) if agent_version else {},
            provider_multiagent=provider_multiagent,
            provider_agent_roster=provider_agent_roster,
            provider_outcome=provider_outcome,
            task_title=task.title,
            task_description=task.description,
            external_run_id=prior_attempt.external_run_id if prior_attempt else None,
            attempt_number=attempt_number,
            persist_external_run_id=persist_provider_run,
            request_metadata=runtime_metadata,
            lease_check=check_worker_lease,
        )
        if execution.runtime == "claude_managed_agents":
            def reserve_claude_session_spend() -> None:
                from app.provider_spend import reserve_claude_provider_session

                with session_factory() as spend_db:
                    reserve_claude_provider_session(
                        spend_db,
                        execution_id=execution_id,
                        attempt_id=attempt_id,
                        worker_id=worker_id,
                        amount_minor=settings.claude_managed_session_budget_cents,
                    )
                    # Commit before the adapter sends its billable session-create request.
                    spend_db.commit()

            request.reserve_provider_session = reserve_claude_session_spend

            def release_claude_session_spend(status_code: int) -> None:
                from app.provider_spend import release_claude_provider_session_reservation

                with session_factory() as spend_db:
                    release_claude_provider_session_reservation(
                        spend_db,
                        execution_id=execution_id,
                        attempt_id=attempt_id,
                        worker_id=worker_id,
                        reason=(
                            "Claude Managed Agents definitively rejected session "
                            f"creation with HTTP {status_code}"
                        ),
                    )
                    spend_db.commit()

            request.release_provider_session = release_claude_session_spend

        def persist_resume_event(resume_token: str, provider_event_id: str) -> None:
            from app.execution_controls import persist_execution_resume_event
            with session_factory() as callback_db:
                persist_execution_resume_event(
                    callback_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id, resume_token=resume_token,
                    provider_event_id=provider_event_id,
                )
                callback_db.commit()

        def persist_control_event(action: str, provider_event_id: str) -> None:
            from app.execution_controls import persist_execution_control_event
            with session_factory() as callback_db:
                persist_execution_control_event(
                    callback_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id, action=action,
                    provider_event_id=provider_event_id,
                )
                callback_db.commit()

        def persist_workflow_stop_event(provider_event_id: str) -> None:
            from app.execution_controls import persist_execution_workflow_stop_event
            with session_factory() as callback_db:
                persist_execution_workflow_stop_event(
                    callback_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id, provider_event_id=provider_event_id,
                )
                callback_db.commit()

        def persist_provider_event(snapshot: dict) -> None:
            from sqlalchemy.exc import IntegrityError
            from app.models import ExecutionAttempt
            with session_factory() as callback_db:
                attempt = callback_db.query(ExecutionAttempt).filter_by(
                    id=attempt_id, execution_id=execution_id, worker_id=worker_id,
                ).with_for_update().one_or_none()
                if attempt is None or not attempt.external_run_id:
                    raise RuntimeError("Provider orchestration event has no durable session binding.")
                snapshot = validate_provider_orchestration_snapshot(
                    snapshot, expected_session_id=attempt.external_run_id,
                )
                lease_expires_at = attempt.lease_expires_at if attempt is not None else None
                if lease_expires_at is not None and lease_expires_at.tzinfo is None:
                    lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
                if (
                    attempt is None or getattr(attempt.status, "value", attempt.status) != "running"
                    or lease_expires_at is None
                    or lease_expires_at <= datetime.now(timezone.utc)
                    or attempt.external_run_id != snapshot["provider_session_id"]
                ):
                    raise RuntimeError("Provider orchestration event lost its execution lease or session binding.")
                try:
                    record_event(
                        callback_db, execution_org_id, None,
                        "execution.provider_orchestration_event", "execution", execution_id,
                        execution_workspace_id, snapshot,
                    )
                    callback_db.commit()
                except IntegrityError as exc:
                    callback_db.rollback()
                    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                    if constraint == "uq_audit_provider_orchestration_event":
                        return
                    raise

        def check_execution_control() -> str | None:
            with session_factory() as control_db:
                return get_execution_control_request(
                    control_db,
                    execution_id=execution_id,
                    attempt_id=attempt_id,
                    worker_id=worker_id,
                )

        request.control_check = check_execution_control
        request.persist_resume_event = persist_resume_event
        request.persist_control_event = persist_control_event
        request.persist_workflow_stop_event = persist_workflow_stop_event
        if provider_multiagent is not None or provider_outcome is not None:
            request.persist_provider_event = persist_provider_event
        runtime_name = execution.runtime
        execution_org_id = execution.org_id
        execution_workspace_id = execution.workspace_id
        execution_data_class = execution.data_class
        db.commit()

    try:
        request, protection_report = protect_execution_request(request)
    except DataProtectionBlocked as exc:
        _record_data_protection_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, org_id=execution_org_id,
            workspace_id=execution_workspace_id, reason_code=exc.code,
            event_type="execution.data_protection_blocked",
        )
        return execution_id

    if protection_report.total_redactions:
        try:
            with session_factory() as protection_db:
                record_event(
                    protection_db, execution_org_id, None,
                    "execution.data_redacted", "execution", execution_id,
                    execution_workspace_id,
                    {
                        "redaction_counts": protection_report.redaction_counts,
                        "data_class": execution_data_class.value,
                    },
                )
                protection_db.commit()
        except Exception:
            _record_failure(
                session_factory, execution_id=execution_id, attempt_id=attempt_id,
                worker_id=worker_id, error_code="DATA_PROTECTION_AUDIT_FAILED",
                error_message="Data-protection audit could not be persisted; provider execution was blocked.",
                retryable=True,
            )
            return execution_id

    heartbeat = LeaseHeartbeat(
        session_factory=session_factory, execution_id=execution_id,
        attempt_id=attempt_id, worker_id=worker_id, lease_seconds=lease_seconds,
        interval_seconds=heartbeat_interval_seconds,
    )
    heartbeat.start()
    runtime_error: tuple[str, str, bool] | None = None
    runtime_failure_usage: dict | None = None
    serialized_result: dict | None = None
    cancellation_requested = False
    pause_requested = False
    data_protection_block_code: str | None = None
    try:
        runtime = get_runtime(runtime_name)
        # A retry resumes the previous provider session. Persist that same
        # correlation ID onto the new attempt before provider work so usage
        # aggregation treats cumulative snapshots as one session, not deltas.
        if request.external_run_id:
            persist_provider_run(request.external_run_id)
        if runtime_name == "claude_managed_agents":
            request.execute_custom_tool = build_machine_tool_executor(
                session_factory=session_factory,
                request=request,
                execution_id=execution_id,
                attempt_id=attempt_id,
                worker_id=worker_id,
                session_ttl_seconds=settings.claude_managed_timeout_seconds,
            )
            if settings.claude_managed_mcp_enabled:
                request.prepare_mcp_session = build_machine_mcp_session_preparer(
                    session_factory=session_factory,
                    request=request,
                    execution_id=execution_id,
                    attempt_id=attempt_id,
                    worker_id=worker_id,
                    session_ttl_seconds=min(settings.claude_managed_timeout_seconds, 3600),
                    provider_vault_id=settings.claude_managed_mcp_vault_id,
                    max_active_vault_credentials=settings.claude_managed_mcp_max_active_credentials,
                )
                from app.session_credentials import (
                    load_provider_credential_info,
                    mark_provider_credential_archived,
                    persist_provider_credential,
                    revoke_session_credential,
                )

                def get_mcp_provider_credential() -> dict | None:
                    with session_factory() as callback_db:
                        return load_provider_credential_info(
                            callback_db, execution_id=execution_id
                        )

                def persist_mcp_provider_credential(credential_id: str, vault_id: str, provider_id: str) -> None:
                    with session_factory() as callback_db:
                        persist_provider_credential(
                            callback_db, credential_id=credential_id, vault_id=vault_id,
                            provider_credential_id=provider_id, org_id=execution_org_id,
                            workspace_id=execution_workspace_id,
                        )

                def revoke_mcp_session_credential(credential_id: str, reason: str) -> None:
                    with session_factory() as callback_db:
                        revoke_session_credential(
                            callback_db, credential_id=credential_id, reason=reason,
                            org_id=execution_org_id, workspace_id=execution_workspace_id,
                        )

                def mark_mcp_provider_credential_archived(credential_id: str, provider_id: str) -> None:
                    with session_factory() as callback_db:
                        mark_provider_credential_archived(
                            callback_db, credential_id=credential_id,
                            provider_credential_id=provider_id, org_id=execution_org_id,
                            workspace_id=execution_workspace_id,
                        )

                request.get_mcp_provider_credential = get_mcp_provider_credential
                request.persist_mcp_provider_credential = persist_mcp_provider_credential
                request.revoke_mcp_session_credential = revoke_mcp_session_credential
                request.mark_mcp_provider_credential_archived = mark_mcp_provider_credential_archived

                def revoke_terminal_mcp_credential(reason: str) -> None:
                    if request.get_mcp_provider_credential is None:
                        return
                    info = request.get_mcp_provider_credential()
                    if isinstance(info, dict) and isinstance(info.get("credential_id"), str):
                        request.revoke_mcp_session_credential(info["credential_id"], reason)
        if (
            execution_deadline_at is not None
            and execution_deadline_at <= datetime.now(timezone.utc)
        ):
            runtime_error = (
                "EXECUTION_DEADLINE_EXCEEDED",
                "The OS-owned execution deadline elapsed before provider dispatch.",
                False,
            )
        else:
            if runtime_name != "claude_managed_agents" and request.control_check is not None:
                pre_dispatch_control = request.control_check()
                if pre_dispatch_control == "cancel":
                    raise RuntimeCancelled("OS cancellation requested before provider dispatch.")
                if pre_dispatch_control == "pause":
                    raise RuntimePaused("OS pause requested before provider dispatch.")
            runtime_result = runtime.start(request)
            post_return_control = (
                request.control_check() if request.control_check is not None else None
            )
            if post_return_control in {"cancel", "pause"}:
                raise RuntimeManualReviewRequired(
                    "Execution control arrived after provider return; completion is ambiguous."
                )
            if (
                execution_deadline_at is not None
                and execution_deadline_at <= datetime.now(timezone.utc)
            ):
                runtime_failure_usage = (
                    runtime_result.usage if isinstance(runtime_result.usage, dict) else None
                )
                runtime_error = (
                    "RUNTIME_REQUIRES_REVIEW",
                    "The OS-owned deadline elapsed after provider dispatch; late provider output was discarded.",
                    False,
                )
            else:
                runtime_result, output_protection = protect_execution_result(runtime_result)
                if output_protection.total_redactions:
                    try:
                        with session_factory() as audit_db:
                            record_event(
                                audit_db, execution_org_id, None,
                                "execution.output_redacted", "execution", execution_id,
                                execution_workspace_id,
                                {
                                    "redaction_counts": output_protection.redaction_counts,
                                    "data_class": execution_data_class.value,
                                },
                            )
                            audit_db.commit()
                    except Exception:
                        runtime_error = (
                            "DATA_PROTECTION_AUDIT_FAILED",
                            "Data-protection audit could not be persisted; provider output was discarded.",
                            False,
                        )
                if runtime_error is None:
                    serialized_result = _serialize_result(runtime_result)
                    runtime_failure_usage = (
                        runtime_result.usage if isinstance(runtime_result.usage, dict) else None
                    )
    except DataProtectionBlocked as exc:
        if settings.claude_managed_mcp_enabled and "revoke_terminal_mcp_credential" in locals():
            revoke_terminal_mcp_credential("MCP_EXECUTION_DATA_PROTECTION_BLOCKED")
        data_protection_block_code = exc.code
        runtime_error = (
            "DATA_PROTECTION_BLOCKED",
            "Runtime output blocked by data-protection policy.",
            False,
        )
    except RuntimeNotConfiguredError:
        if settings.claude_managed_mcp_enabled and "revoke_terminal_mcp_credential" in locals():
            revoke_terminal_mcp_credential("MCP_RUNTIME_NOT_CONFIGURED")
        runtime_error = (
            "RUNTIME_NOT_CONFIGURED", "The requested runtime is unavailable.", False,
        )
    except RuntimeManualReviewRequired as exc:
        if isinstance(exc.usage, dict):
            runtime_failure_usage = exc.usage
        runtime_error = (
            "RUNTIME_REQUIRES_REVIEW",
            "The runtime requires human review before this execution can be treated as complete.",
            False,
        )
    except RuntimeCancelled:
        if settings.claude_managed_mcp_enabled and "revoke_terminal_mcp_credential" in locals():
            revoke_terminal_mcp_credential("MCP_EXECUTION_CANCELLED")
        cancellation_requested = True
    except RuntimePaused:
        pause_requested = True
    except RuntimeTransientError:
        runtime_error = (
            "RUNTIME_TRANSIENT_ERROR",
            "The runtime provider or network is temporarily unavailable.", True,
        )
    except RuntimeExecutionError:
        if settings.claude_managed_mcp_enabled and "revoke_terminal_mcp_credential" in locals():
            revoke_terminal_mcp_credential("MCP_RUNTIME_UNSUCCESSFUL")
        runtime_error = (
            "RUNTIME_UNSUCCESSFUL",
            "The runtime did not complete successfully.", True,
        )
    except Exception as exc:
        from app.provider_spend import (
            ProviderSpendDispatchDisabled,
            ProviderSpendLimitExceeded,
            ProviderSpendReservationError,
        )

        if isinstance(exc, ProviderSpendDispatchDisabled):
            runtime_error = (
                "PROVIDER_DISPATCH_DISABLED",
                "New Claude provider session creation is disabled by founder policy.",
                False,
            )
        elif isinstance(exc, ProviderSpendLimitExceeded):
            runtime_error = (
                "PROVIDER_SPEND_LIMIT_EXCEEDED",
                "The configured monthly Claude provider spend limit has been reached.",
                False,
            )
        elif isinstance(exc, ProviderSpendReservationError):
            runtime_error = (
                "PROVIDER_SPEND_RESERVATION_FAILED",
                "Claude provider spend could not be safely authorized.",
                False,
            )
        else:
            runtime_error = (
                "RUNTIME_ERROR", "The runtime encountered an execution error.", True,
            )
    finally:
        heartbeat.stop()

    if data_protection_block_code is not None:
        _record_data_protection_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, org_id=execution_org_id,
            workspace_id=execution_workspace_id,
            reason_code=data_protection_block_code,
            event_type="execution.output_protection_blocked",
        )
        return execution_id

    deadline_elapsed_after_runtime = (
        execution_deadline_at is not None
        and execution_deadline_at <= datetime.now(timezone.utc)
    )
    if deadline_elapsed_after_runtime:
        runtime_error = (
            "RUNTIME_REQUIRES_REVIEW",
            "The OS-owned deadline elapsed after provider dispatch; late provider output was discarded.",
            False,
        )
    else:
        heartbeat.assert_healthy()
    if pause_requested:
        from app.execution_controls import acknowledge_execution_pause
        with session_factory() as pause_db:
            current_control = get_execution_control_request(
                pause_db, execution_id=execution_id, attempt_id=attempt_id,
                worker_id=worker_id,
            )
            if current_control == "cancel":
                acknowledge_execution_cancel(
                    pause_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id,
                )
            else:
                acknowledge_execution_pause(
                    pause_db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id,
                )
            pause_db.commit()
        return execution_id

    if cancellation_requested:
        with session_factory() as cancel_db:
            acknowledge_execution_cancel(
                cancel_db,
                execution_id=execution_id,
                attempt_id=attempt_id,
                worker_id=worker_id,
            )
            cancel_db.commit()
        return execution_id

    if runtime_error is not None:
        error_code, error_message, retryable = runtime_error
        _record_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, error_code=error_code,
            error_message=error_message, retryable=retryable,
            provider_usage=runtime_failure_usage,
        )
        return execution_id

    final_control_requires_review = False
    try:
        with session_factory() as db:
            heartbeat.assert_healthy()
            final_control = get_execution_control_request(
                db,
                execution_id=execution_id,
                attempt_id=attempt_id,
                worker_id=worker_id,
            )
            if final_control in {"cancel", "pause"}:
                # The control read holds the execution row lock. Release it
                # before recording the terminal review failure.
                db.rollback()
                final_control_requires_review = True
            else:
                complete_execution(
                    db, execution_id=execution_id, attempt_id=attempt_id,
                    worker_id=worker_id, result=serialized_result,
                )
                db.commit()
    except ExecutionDeadlineExceeded:
        _record_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, error_code="RUNTIME_REQUIRES_REVIEW",
            error_message="The OS-owned deadline elapsed during result finalization; provider completion is ambiguous.",
            retryable=False, provider_usage=runtime_failure_usage,
        )
        return execution_id
    if final_control_requires_review:
        _record_failure(
            session_factory, execution_id=execution_id, attempt_id=attempt_id,
            worker_id=worker_id, error_code="RUNTIME_REQUIRES_REVIEW",
            error_message="Execution control arrived during finalization; provider completion is ambiguous.",
            retryable=False, provider_usage=runtime_failure_usage,
        )
    return execution_id
