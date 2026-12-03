import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import (
    Agent, AuditEvent, DataClass, Execution, ExecutionAttempt, ExecutionAttemptStatus, ExecutionStatus,
    Organization, Task, User, Workspace,
)
import app.workforce_models  # noqa: F401 — register worker service metadata
from app.integrations.runtime import ExecutionResult
from app.worker import processor as processor_module
from app.worker.processor import process_one_execution
from app.execution_controls import (
    ExecutionNotFound,
    InvalidExecutionState,
    request_execution_cancel,
    persist_execution_workflow_stop_event,
)


@pytest.fixture
def control_context(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'execution-controls.db'}")
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"control-{suffix}@test.local", display_name="Control Test")
    org = Organization(name=f"Control Org {suffix}")
    db.add_all([user, org])
    db.flush()
    workspace = Workspace(id=f"control-ws-{suffix}", org_id=org.id, name="Control Workspace")
    db.add(workspace)
    db.flush()
    agent = Agent(
        org_id=org.id, workspace_id=workspace.id, name="Control Agent",
        runtime="mock", data_class=DataClass.synthetic, enabled=True,
    )
    task = Task(
        org_id=org.id, workspace_id=workspace.id, title="Control Task",
        description="Synthetic control test", created_by=user.id,
    )
    db.add_all([agent, task])
    db.flush()
    execution = Execution(
        org_id=org.id, workspace_id=workspace.id, task_id=task.id,
        agent_id=agent.id, requested_by=user.id,
        idempotency_key=f"control-{suffix}", runtime="mock",
        data_class=DataClass.synthetic, status=ExecutionStatus.queued,
        request_metadata={},
    )
    db.add(execution)
    db.commit()
    context = {
        "db": db, "session_factory": Session, "org_id": org.id, "workspace_id": workspace.id,
        "user_id": user.id, "execution_id": execution.id,
    }
    try:
        yield context
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_cancel_queued_execution_is_immediately_terminal_and_audited(control_context):
    ctx = control_context
    execution = request_execution_cancel(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()

    assert execution.status == ExecutionStatus.cancelled
    assert execution.finished_at is not None
    event = ctx["db"].query(AuditEvent).filter_by(
        org_id=ctx["org_id"], resource_id=ctx["execution_id"],
        event_type="execution.cancelled",
    ).one()
    assert event.actor_user_id == ctx["user_id"]


def test_cancel_running_execution_records_cooperative_request(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.running
    ctx["db"].commit()

    execution = request_execution_cancel(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()

    request = execution.request_metadata["control_request"]
    assert request["action"] == "cancel"
    assert request["requested_by"] == ctx["user_id"]
    assert execution.status == ExecutionStatus.running
    assert ctx["db"].query(AuditEvent).filter_by(
        org_id=ctx["org_id"], resource_id=ctx["execution_id"],
        event_type="execution.cancel_requested",
    ).count() == 1


def test_cancel_rejects_execution_outside_requested_workspace(control_context):
    ctx = control_context
    with pytest.raises(ExecutionNotFound):
        request_execution_cancel(
            ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
            workspace_id="another-workspace", actor_user_id=ctx["user_id"],
        )


def test_cancel_rejects_successful_execution(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.succeeded
    ctx["db"].commit()

    with pytest.raises(InvalidExecutionState):
        request_execution_cancel(
            ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
            workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
        )


def test_worker_requires_review_when_cancel_arrives_during_provider_work(control_context, monkeypatch):
    ctx = control_context

    class RuntimeCancelledAfterRequest:
        def start(self, request):
            with ctx["session_factory"]() as control_db:
                request_execution_cancel(
                    control_db,
                    execution_id=ctx["execution_id"],
                    org_id=ctx["org_id"],
                    workspace_id=ctx["workspace_id"],
                    actor_user_id=ctx["user_id"],
                )
                control_db.commit()
            return ExecutionResult(
                provider="mock",
                external_run_id="mock-cancel-test",
                status="succeeded",
                detail="Provider returned after cancellation was requested.",
            )

    monkeypatch.setattr(
        processor_module,
        "get_runtime",
        lambda _runtime_name: RuntimeCancelledAfterRequest(),
    )

    processed = process_one_execution(
        worker_id="cancel-control-test",
        session_factory=ctx["session_factory"],
    )
    assert processed == ctx["execution_id"]

    with ctx["session_factory"]() as verify_db:
        saved = verify_db.get(Execution, ctx["execution_id"])
        attempt = verify_db.query(ExecutionAttempt).filter_by(
            execution_id=ctx["execution_id"]
        ).one()
        assert saved.status == ExecutionStatus.failed
        assert saved.result is None
        assert saved.error_code == "RUNTIME_REQUIRES_REVIEW"
        assert attempt.status.value == "failed"
        assert attempt.error_code == "RUNTIME_REQUIRES_REVIEW"
        assert attempt.lease_expires_at is None
        assert verify_db.query(AuditEvent).filter_by(
            resource_id=ctx["execution_id"],
            event_type="execution.cancelled",
        ).count() == 0


def test_cancel_retry_wait_requeues_for_provider_reconciliation(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.retry_wait
    execution.attempt_count = 1
    execution.max_attempts = 3
    ctx["db"].commit()

    execution = request_execution_cancel(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()

    assert execution.status == ExecutionStatus.queued
    assert execution.next_retry_at is None
    assert execution.request_metadata["control_request"]["action"] == "cancel"


def test_cancel_after_retry_exhaustion_does_not_claim_successful_stop(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.retry_wait
    execution.attempt_count = 3
    execution.max_attempts = 3
    ctx["db"].commit()

    execution = request_execution_cancel(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()

    assert execution.status == ExecutionStatus.failed
    assert execution.error_code == "CANCEL_REQUIRES_MANUAL_REVIEW"
    assert ctx["db"].query(AuditEvent).filter_by(
        resource_id=ctx["execution_id"],
        event_type="execution.cancel_reconciliation_required",
    ).count() == 1


def test_persist_workflow_stop_event_requires_active_worker_lease_and_control_request(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.running
    execution.request_metadata = {"control_request": {"action": "cancel", "interrupt_event_id": "sevt_interrupt_1"}}
    attempt = ExecutionAttempt(
        execution_id=execution.id,
        attempt_number=1,
        runtime="claude_managed_agents",
        worker_id="workflow-stop-worker",
        status=ExecutionAttemptStatus.running,
        external_run_id="sesn_workflow_stop",
        lease_expires_at=datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=2),
        heartbeat_at=datetime.now(timezone.utc),
    )
    ctx["db"].add(attempt)
    ctx["db"].commit()

    persist_execution_workflow_stop_event(
        ctx["db"],
        execution_id=execution.id,
        attempt_id=attempt.id,
        worker_id="workflow-stop-worker",
        provider_event_id="sevt_stop_123",
    )
    ctx["db"].commit()
    saved = ctx["db"].get(Execution, execution.id)
    assert saved.request_metadata["control_request"]["workflow_stop_event_id"] == "sevt_stop_123"


def test_persist_workflow_stop_event_rejects_without_active_control_request(control_context):
    ctx = control_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.running
    execution.request_metadata = {"control_request": {"action": "cancel"}}
    attempt = ExecutionAttempt(
        execution_id=execution.id,
        attempt_number=1,
        runtime="claude_managed_agents",
        worker_id="workflow-stop-worker",
        status=ExecutionAttemptStatus.running,
        external_run_id="sesn_workflow_stop",
        lease_expires_at=datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=2),
        heartbeat_at=datetime.now(timezone.utc),
    )
    ctx["db"].add(attempt)
    ctx["db"].commit()

    with pytest.raises(InvalidExecutionState, match="persisted provider interruption"):
        persist_execution_workflow_stop_event(
            ctx["db"],
            execution_id=execution.id,
            attempt_id=attempt.id,
            worker_id="workflow-stop-worker",
            provider_event_id="sevt_stop_123",
        )
