import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
import app.workforce_models  # noqa: F401 — register execution foreign-key metadata
from app.models import (
    Agent, AuditEvent, DataClass, Execution, ExecutionAttempt, ExecutionAttemptStatus,
    ExecutionStatus, Organization, Task, User, Workspace,
)
from app.integrations.runtime import ExecutionResult, RuntimeCancelled, RuntimePaused
from app.worker import processor as processor_module
from app.worker.processor import process_one_execution
from app.execution_controls import (
    ExecutionNotFound,
    InvalidExecutionState,
    request_execution_pause,
    request_execution_cancel,
    resume_execution,
    acknowledge_execution_pause,
    persist_execution_control_event,
)


@pytest.fixture
def pause_context(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'execution-pause.db'}")
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"pause-{suffix}@test.local", display_name="Pause Test")
    org = Organization(name=f"Pause Org {suffix}")
    db.add_all([user, org])
    db.flush()
    workspace = Workspace(id=f"pause-ws-{suffix}", org_id=org.id, name="Pause Workspace")
    db.add(workspace)
    db.flush()
    agent = Agent(org_id=org.id, workspace_id=workspace.id, name="Pause Agent",
                  runtime="claude_managed_agents", data_class=DataClass.synthetic, enabled=True)
    task = Task(org_id=org.id, workspace_id=workspace.id, title="Pause Task",
                description="Synthetic pause test", created_by=user.id)
    db.add_all([agent, task])
    db.flush()
    execution = Execution(
        org_id=org.id, workspace_id=workspace.id, task_id=task.id, agent_id=agent.id,
        requested_by=user.id, idempotency_key=f"pause-{suffix}",
        runtime="claude_managed_agents", data_class=DataClass.synthetic,
        status=ExecutionStatus.queued, request_metadata={},
    )
    db.add(execution)
    db.commit()
    ctx = {"db": db, "session_factory": Session, "org_id": org.id,
           "workspace_id": workspace.id, "user_id": user.id, "execution_id": execution.id}
    try:
        yield ctx
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_pause_queued_execution_without_attempts_is_immediate_and_audited(pause_context):
    ctx = pause_context
    execution = request_execution_pause(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    assert execution.status == ExecutionStatus.paused
    assert execution.finished_at is None
    assert ctx["db"].query(AuditEvent).filter_by(
        resource_id=ctx["execution_id"], event_type="execution.paused"
    ).count() == 1


def test_pause_active_execution_persists_request_until_worker_acknowledges(pause_context):
    ctx = pause_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.running
    attempt = ExecutionAttempt(
        execution_id=execution.id, attempt_number=1, worker_id="pause-worker",
        runtime=execution.runtime, status=ExecutionAttemptStatus.running,
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    ctx["db"].add(attempt)
    ctx["db"].commit()
    attempt_id = attempt.id

    execution = request_execution_pause(
        ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    assert execution.status == ExecutionStatus.running
    assert execution.request_metadata["control_request"]["action"] == "pause"

    with ctx["session_factory"]() as worker_db:
        persist_execution_control_event(
            worker_db, execution_id=execution.id, attempt_id=attempt_id,
            worker_id="pause-worker", action="pause", provider_event_id="evt_pause_1",
        )
        worker_db.commit()
        acknowledged, saved_attempt = acknowledge_execution_pause(
            worker_db, execution_id=execution.id, attempt_id=attempt_id,
            worker_id="pause-worker",
        )
        worker_db.commit()
        assert acknowledged.status == ExecutionStatus.paused
        assert saved_attempt.status == ExecutionAttemptStatus.paused
        assert saved_attempt.lease_expires_at is None
        assert acknowledged.request_metadata["control_request"]["interrupt_event_id"] == "evt_pause_1"


def test_resume_paused_execution_queues_same_provider_session_and_rotates_token(pause_context):
    ctx = pause_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.paused
    execution.attempt_count = 1
    execution.request_metadata = {
        "control_request": {"action": "pause", "requested_by": ctx["user_id"], "resume_token": "old-token"},
    }
    attempt = ExecutionAttempt(
        execution_id=execution.id, attempt_number=1, worker_id="old-worker",
        runtime=execution.runtime, status=ExecutionAttemptStatus.paused,
        external_run_id="sesn_existing",
    )
    ctx["db"].add(attempt)
    ctx["db"].commit()

    resumed = resume_execution(
        ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    from app.models import AuditEvent
    audit_event = (
        ctx["db"].query(AuditEvent)
        .filter_by(event_type="execution.resume_requested", resource_id=execution.id)
        .order_by(AuditEvent.created_at.desc())
        .first()
    )
    assert audit_event is not None
    assert audit_event.payload == {"provider_session_reuse_required": True}
    assert "resume_token" not in audit_event.payload
    control = resumed.request_metadata["control_request"]
    assert resumed.status == ExecutionStatus.queued
    assert control["action"] == "resume"
    assert control["resume_token"]
    assert control["resume_token"] != "old-token"
    assert control["resume_event_id"] is None
    saved_attempt = ctx["db"].query(ExecutionAttempt).filter_by(execution_id=execution.id).one()
    assert saved_attempt.external_run_id == "sesn_existing"
    repeated = resume_execution(
        ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    assert repeated.request_metadata["control_request"]["resume_token"] == control["resume_token"]


def test_worker_resume_reuses_provider_session_and_persists_resume_event(pause_context, monkeypatch):
    ctx = pause_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.paused
    execution.attempt_count = 1
    execution.request_metadata = {
        "control_request": {
            "action": "pause",
            "requested_by": ctx["user_id"],
            "resume_token": "previous-token",
        },
    }
    prior_attempt = ExecutionAttempt(
        execution_id=execution.id,
        attempt_number=1,
        worker_id="previous-worker",
        runtime=execution.runtime,
        status=ExecutionAttemptStatus.paused,
        external_run_id="sesn_existing",
    )
    ctx["db"].add(prior_attempt)
    ctx["db"].commit()

    resumed = resume_execution(
        ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    resume_token = resumed.request_metadata["control_request"]["resume_token"]
    observed = {}

    class ResumeAwareRuntime:
        def start(self, request):
            observed["external_run_id"] = request.external_run_id
            observed["attempt_number"] = request.attempt_number
            observed["resume_token"] = request.request_metadata["control_request"]["resume_token"]
            assert request.persist_resume_event is not None
            request.persist_resume_event(resume_token, "evt_resume_worker_1")
            with ctx["session_factory"]() as verify_db:
                current = verify_db.get(Execution, ctx["execution_id"])
                observed["persisted_resume_event_id"] = (
                    current.request_metadata["control_request"]["resume_event_id"]
                )
            return ExecutionResult(
                provider="claude_managed_agents",
                external_run_id=request.external_run_id,
                status="succeeded",
                detail="Resumed existing provider session.",
            )

    monkeypatch.setattr(
        processor_module, "get_runtime", lambda _name: ResumeAwareRuntime()
    )
    processed = process_one_execution(
        worker_id="resume-worker", session_factory=ctx["session_factory"],
    )

    assert processed == ctx["execution_id"]
    assert observed == {
        "external_run_id": "sesn_existing",
        "attempt_number": 2,
        "resume_token": resume_token,
        "persisted_resume_event_id": "evt_resume_worker_1",
    }
    with ctx["session_factory"]() as verify_db:
        saved = verify_db.get(Execution, ctx["execution_id"])
        attempts = (
            verify_db.query(ExecutionAttempt)
            .filter_by(execution_id=ctx["execution_id"])
            .order_by(ExecutionAttempt.attempt_number.asc())
            .all()
        )
        assert saved.status == ExecutionStatus.succeeded
        assert saved.attempt_count == 2
        assert len(attempts) == 2
        assert attempts[0].status == ExecutionAttemptStatus.paused
        assert attempts[0].external_run_id == "sesn_existing"
        assert attempts[1].status == ExecutionAttemptStatus.succeeded
        assert saved.request_metadata.get("control_request") is None


def test_resume_rejects_non_paused_execution(pause_context):
    ctx = pause_context
    with pytest.raises(InvalidExecutionState):
        resume_execution(
            ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
            workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
        )


def test_pause_rejects_execution_outside_requested_workspace(pause_context):
    ctx = pause_context
    with pytest.raises(ExecutionNotFound):
        request_execution_pause(
            ctx["db"], execution_id=ctx["execution_id"], org_id=ctx["org_id"],
            workspace_id="other-workspace", actor_user_id=ctx["user_id"],
        )



def test_pause_rejects_active_runtime_without_safe_interrupt_support(pause_context):
    ctx = pause_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.runtime = "mock"
    execution.status = ExecutionStatus.running
    ctx["db"].commit()
    with pytest.raises(InvalidExecutionState, match="cannot safely pause"):
        request_execution_pause(
            ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
            workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
        )



def test_worker_persists_pause_only_after_runtime_acknowledgement(pause_context, monkeypatch):
    ctx = pause_context
    class PauseAwareRuntime:
        def start(self, request):
            with ctx["session_factory"]() as control_db:
                request_execution_pause(
                    control_db, execution_id=ctx["execution_id"],
                    org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
                    actor_user_id=ctx["user_id"],
                )
                control_db.commit()
            raise RuntimePaused("Provider session is interrupted and idle.")

    monkeypatch.setattr(processor_module, "get_runtime", lambda _name: PauseAwareRuntime())
    processed = process_one_execution(
        worker_id="pause-worker", session_factory=ctx["session_factory"],
    )
    assert processed == ctx["execution_id"]
    with ctx["session_factory"]() as verify_db:
        saved = verify_db.get(Execution, ctx["execution_id"])
        attempt = verify_db.query(ExecutionAttempt).filter_by(
            execution_id=ctx["execution_id"]
        ).one()
        assert saved.status == ExecutionStatus.paused
        assert attempt.status == ExecutionAttemptStatus.paused
        assert attempt.lease_expires_at is None
        assert verify_db.query(AuditEvent).filter_by(
            resource_id=ctx["execution_id"], event_type="execution.paused"
        ).count() == 1



def test_worker_persists_cancel_only_after_runtime_acknowledgement(pause_context, monkeypatch):
    ctx = pause_context

    class CancelAwareRuntime:
        def start(self, request):
            with ctx["session_factory"]() as control_db:
                request_execution_cancel(
                    control_db, execution_id=ctx["execution_id"],
                    org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
                    actor_user_id=ctx["user_id"],
                )
                control_db.commit()
            raise RuntimeCancelled("Provider session interruption acknowledged.")

    monkeypatch.setattr(processor_module, "get_runtime", lambda _name: CancelAwareRuntime())
    processed = process_one_execution(
        worker_id="cancel-worker", session_factory=ctx["session_factory"],
    )
    assert processed == ctx["execution_id"]
    with ctx["session_factory"]() as verify_db:
        saved = verify_db.get(Execution, ctx["execution_id"])
        attempt = verify_db.query(ExecutionAttempt).filter_by(
            execution_id=ctx["execution_id"]
        ).one()
        assert saved.status == ExecutionStatus.cancelled
        assert saved.error_code == "EXECUTION_CANCELLED"
        assert attempt.status == ExecutionAttemptStatus.failed
        assert attempt.error_code == "EXECUTION_CANCELLED"
        assert attempt.lease_expires_at is None
        assert verify_db.query(AuditEvent).filter_by(
            resource_id=ctx["execution_id"], event_type="execution.cancelled"
        ).count() == 1



def test_stop_supersedes_pause_without_losing_provider_interrupt_reference(pause_context):
    ctx = pause_context
    execution = ctx["db"].get(Execution, ctx["execution_id"])
    execution.status = ExecutionStatus.running
    attempt = ExecutionAttempt(
        execution_id=execution.id, attempt_number=1, worker_id="pause-worker",
        runtime=execution.runtime, status=ExecutionAttemptStatus.running,
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    ctx["db"].add(attempt)
    ctx["db"].commit()
    request_execution_pause(
        ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    persist_execution_control_event(
        ctx["db"], execution_id=execution.id, attempt_id=attempt.id,
        worker_id="pause-worker", action="pause", provider_event_id="evt_pause_keep",
    )
    ctx["db"].commit()
    stopped = request_execution_cancel(
        ctx["db"], execution_id=execution.id, org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"], actor_user_id=ctx["user_id"],
    )
    ctx["db"].commit()
    assert stopped.request_metadata["control_request"]["action"] == "cancel"
    assert stopped.request_metadata["control_request"]["interrupt_event_id"] == "evt_pause_keep"
