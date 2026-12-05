
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.execution_service import (
    AgentNotEnabled,
    ExecutionConflict,
    PolicyViolation,
    ResourceNotFound,
    create_execution,
)
from app.config import settings
from app.agent_registry_service import create_agent_version
from app.models import (
    Agent,
    AuditEvent,
    DataClass,
    Organization,
    Task,
    User,
    Workspace,
)


@pytest.fixture
def execution_context(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    # create_all() does not migrate existing tables. Use a fresh database so
    # this fixture always reflects the current ORM schema without touching
    # the developer's shared agency_os.db.
    test_engine = create_engine(
        f"sqlite:///{tmp_path / 'execution-tests.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    TestSessionLocal = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False
    )
    db = TestSessionLocal()

    suffix = uuid.uuid4().hex[:10]

    user = User(
        email=f"execution-{suffix}@test.local",
        display_name="Execution Test",
    )
    org = Organization(name=f"Execution Org {suffix}")
    other_org = Organization(name=f"Other Org {suffix}")

    db.add_all([user, org, other_org])
    db.flush()

    workspace = Workspace(
        id=f"ws-{suffix}",
        org_id=org.id,
        name="Execution Workspace",
    )
    other_workspace = Workspace(
        id=f"other-ws-{suffix}",
        org_id=other_org.id,
        name="Other Workspace",
    )
    db.add_all([workspace, other_workspace])
    db.flush()

    agent = Agent(
        org_id=org.id,
        workspace_id=workspace.id,
        name="Test Agent",
        runtime="mock",
        data_class=DataClass.synthetic,
        enabled=True,
    )
    other_agent = Agent(
        org_id=other_org.id,
        workspace_id=other_workspace.id,
        name="Other Agent",
        runtime="mock",
        data_class=DataClass.synthetic,
        enabled=True,
    )
    task = Task(
        org_id=org.id,
        workspace_id=workspace.id,
        title="Test Task",
        description="Synthetic test task",
        created_by=user.id,
    )
    other_task = Task(
        org_id=other_org.id,
        workspace_id=other_workspace.id,
        title="Other Task",
        created_by=user.id,
    )

    db.add_all([agent, other_agent, task, other_task])
    db.commit()

    context = {
        "db": db,
        "org_id": org.id,
        "other_org_id": other_org.id,
        "workspace_id": workspace.id,
        "other_workspace_id": other_workspace.id,
        "user_id": user.id,
        "agent_id": agent.id,
        "other_agent_id": other_agent.id,
        "task_id": task.id,
        "other_task_id": other_task.id,
    }

    try:
        yield context
    finally:
        db.rollback()
        db.close()
        test_engine.dispose()


def create_test_execution(ctx, **overrides):
    args = {
        "org_id": ctx["org_id"],
        "workspace_id": ctx["workspace_id"],
        "task_id": ctx["task_id"],
        "agent_id": ctx["agent_id"],
        "requested_by": ctx["user_id"],
        "idempotency_key": f"exec-{uuid.uuid4().hex}",
    }
    args.update(overrides)
    return create_execution(ctx["db"], **args)


def test_create_execution_queues_and_audits(execution_context):
    ctx = execution_context

    execution = create_test_execution(ctx)
    ctx["db"].commit()
    ctx["db"].refresh(execution)

    assert execution.status.value == "queued"
    assert execution.attempt_count == 0
    assert execution.max_attempts == 3
    assert execution.runtime == "mock"
    assert execution.data_class == DataClass.synthetic
    assert execution.client_authorized is False
    assert execution.request_metadata == {}
    assert execution.deadline_at is not None

    event = (
        ctx["db"].query(AuditEvent)
        .filter_by(
            org_id=ctx["org_id"],
            resource_type="execution",
            resource_id=execution.id,
            event_type="execution.queued",
        )
        .one()
    )
    assert event.actor_user_id == ctx["user_id"]
    assert event.workspace_id == ctx["workspace_id"]


def test_same_idempotency_key_returns_existing_execution(execution_context):
    ctx = execution_context
    key = f"same-{uuid.uuid4().hex}"

    first = create_test_execution(ctx, idempotency_key=key)
    ctx["db"].commit()

    second = create_test_execution(ctx, idempotency_key=key)

    assert second.id == first.id


def test_idempotency_key_conflict_is_rejected(execution_context):
    ctx = execution_context
    key = f"conflict-{uuid.uuid4().hex}"

    create_test_execution(ctx, idempotency_key=key)
    ctx["db"].commit()

    with pytest.raises(ExecutionConflict):
        create_test_execution(
            ctx,
            idempotency_key=key,
            task_id=ctx["other_task_id"],
        )


def test_task_from_another_tenant_is_rejected(execution_context):
    ctx = execution_context

    with pytest.raises(ResourceNotFound):
        create_test_execution(ctx, task_id=ctx["other_task_id"])


def test_agent_from_another_tenant_is_rejected(execution_context):
    ctx = execution_context

    with pytest.raises(ResourceNotFound):
        create_test_execution(ctx, agent_id=ctx["other_agent_id"])


def test_disabled_agent_is_rejected(execution_context):
    ctx = execution_context
    agent = ctx["db"].get(Agent, ctx["agent_id"])
    agent.enabled = False
    ctx["db"].commit()

    with pytest.raises(AgentNotEnabled):
        create_test_execution(ctx)


def test_unconfigured_claude_runtime_is_rejected_before_queueing(execution_context):
    ctx = execution_context
    agent = ctx["db"].get(Agent, ctx["agent_id"])
    agent.runtime = "claude_managed_agents"
    ctx["db"].commit()

    with pytest.raises(PolicyViolation, match="not configured"):
        create_test_execution(ctx)


def test_mock_runtime_is_rejected_when_disabled(execution_context, monkeypatch):
    ctx = execution_context
    monkeypatch.setattr(settings, "mock_runtime_enabled", False)

    with pytest.raises(PolicyViolation, match="not configured"):
        create_test_execution(ctx)


def test_mock_runtime_is_restricted_to_synthetic_data(execution_context):
    ctx = execution_context
    agent = ctx["db"].get(Agent, ctx["agent_id"])
    agent.data_class = DataClass.commercial
    ctx["db"].commit()

    with pytest.raises(PolicyViolation, match="synthetic data"):
        create_test_execution(ctx)


@pytest.mark.parametrize(
    "data_class",
    [
        DataClass.commercial,
        DataClass.confidential,
        DataClass.regulated,
    ],
)
def test_restricted_data_classes_are_rejected(execution_context, data_class):
    ctx = execution_context
    agent = ctx["db"].get(Agent, ctx["agent_id"])
    agent.data_class = data_class
    ctx["db"].commit()

    with pytest.raises(PolicyViolation):
        create_test_execution(ctx)



def test_create_execution_pins_immutable_agent_version(execution_context):
    from app.models import AgentVersion

    ctx = execution_context
    execution = create_test_execution(ctx)
    ctx["db"].commit()
    ctx["db"].refresh(execution)

    agent = ctx["db"].get(Agent, ctx["agent_id"])
    version = ctx["db"].get(AgentVersion, execution.agent_version_id)

    assert execution.agent_version_id is not None
    assert agent.current_version_id == version.id
    assert version.agent_id == agent.id
    assert version.version_number == 1
    assert version.name == agent.name
    assert version.instructions == agent.instructions
    assert version.runtime == execution.runtime
    assert version.data_class == execution.data_class
    assert len(version.config_sha256) == 64



def test_agent_version_activation_and_rollback_are_append_only(execution_context):
    from app.agent_registry_service import (
        activate_agent_version,
        create_agent_version,
        rollback_agent_version,
    )
    from app.models import AgentVersion

    ctx = execution_context
    execution = create_test_execution(ctx)
    db = ctx["db"]
    db.commit()
    agent = db.get(Agent, ctx["agent_id"])
    version_one = db.get(AgentVersion, execution.agent_version_id)

    draft = create_agent_version(
        db,
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        agent_id=agent.id,
        name="Version Two",
        department="Solutions",
        instructions="Updated instructions.",
        runtime="mock",
        data_class=DataClass.synthetic,
        runtime_config={},
        change_reason="Improve instructions",
        created_by=ctx["user_id"],
    )
    assert draft.version_number == 2
    assert agent.current_version_id == version_one.id

    activate_agent_version(
        db,
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        agent_id=agent.id,
        version_id=draft.id,
        actor_user_id=ctx["user_id"],
    )
    db.commit()
    assert agent.current_version_id == draft.id
    assert agent.instructions == "Updated instructions."

    rollback = rollback_agent_version(
        db,
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        agent_id=agent.id,
        source_version_id=version_one.id,
        actor_user_id=ctx["user_id"],
        change_reason="Restore version one behavior",
    )
    db.commit()

    assert rollback.version_number == 3
    assert rollback.config_sha256 == version_one.config_sha256
    assert rollback.id != version_one.id
    assert agent.current_version_id == rollback.id
    versions = db.query(AgentVersion).filter_by(agent_id=agent.id).all()
    assert {row.version_number for row in versions} == {1, 2, 3}


@pytest.mark.parametrize(
    ("worker_timeout", "version_timeout", "expected_timeout"),
    [(3600, 120, 120), (90, 120, 90)],
)
def test_create_execution_derives_deadline_from_pinned_managed_agents_version(
    execution_context, monkeypatch, worker_timeout, version_timeout, expected_timeout,
):
    ctx = execution_context
    db = ctx["db"]
    agent = db.get(Agent, ctx["agent_id"])
    agent.runtime = "claude_managed_agents"
    agent.data_class = DataClass.public

    version = create_agent_version(
        db,
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        agent_id=agent.id,
        name=agent.name,
        department=agent.department,
        instructions=agent.instructions or "",
        runtime="claude_managed_agents",
        data_class=DataClass.public,
        runtime_config={"timeout_seconds": version_timeout},
        change_reason="Test pinned runtime deadline",
        created_by=ctx["user_id"],
    )
    agent.current_version_id = version.id
    db.flush()

    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda _runtime: True)
    monkeypatch.setattr(
        "app.execution_service.assert_managed_agents_eligible",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(settings, "worker_execution_timeout_seconds", worker_timeout)
    monkeypatch.setattr(settings, "claude_managed_timeout_seconds", 900)

    before = datetime.now(timezone.utc)
    execution = create_test_execution(ctx)
    remaining = (execution.deadline_at - before).total_seconds()

    assert execution.agent_version_id == version.id
    assert version.runtime_config == {"timeout_seconds": version_timeout}
    assert expected_timeout <= remaining <= expected_timeout + 5


def test_create_execution_rejects_caller_supplied_deadline(execution_context):
    with pytest.raises(TypeError, match="deadline_at"):
        create_test_execution(
            execution_context,
            deadline_at=datetime.now(timezone.utc),
        )



def test_create_execution_persists_bounded_native_outcome_for_public_claude_agent(execution_context, monkeypatch):
    ctx = execution_context
    db = ctx["db"]
    agent = db.get(Agent, ctx["agent_id"])
    agent.runtime = "claude_managed_agents"
    agent.data_class = DataClass.public
    version = create_agent_version(
        db, org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], agent_id=agent.id,
        name=agent.name, department=agent.department, instructions=agent.instructions or "",
        runtime="claude_managed_agents", data_class=DataClass.public,
        runtime_config={}, change_reason="Enable native outcome", created_by=ctx["user_id"],
    )
    agent.current_version_id = version.id
    db.flush()
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda _runtime: True)
    monkeypatch.setattr("app.execution_service.assert_managed_agents_eligible", lambda *_args, **_kwargs: None)
    outcome = {
        "description": "Produce a verified synthetic research brief.",
        "rubric": "# Acceptance rubric\n- Every claim has a source.\n- Unknowns are stated.",
        "max_iterations": 2,
    }
    execution = create_execution(
        db, org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        task_id=ctx["task_id"], agent_id=agent.id, requested_by=ctx["user_id"],
        idempotency_key="provider-outcome-key", provider_outcome=outcome,
    )
    assert execution.request_metadata["provider_outcome"] == outcome


def test_create_execution_rejects_native_outcome_for_mock_runtime(execution_context):
    ctx = execution_context
    with pytest.raises(PolicyViolation, match="Claude native Outcomes"):
        create_execution(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            task_id=ctx["task_id"], agent_id=ctx["agent_id"], requested_by=ctx["user_id"],
            idempotency_key="mock-outcome-key",
            provider_outcome={
                "description": "Do the task and provide a result.",
                "rubric": "# Rubric\n- Include evidence and risks.",
                "max_iterations": 2,
            },
        )


def test_create_execution_idempotency_includes_provider_outcome(execution_context, monkeypatch):
    ctx = execution_context
    db = ctx["db"]
    agent = db.get(Agent, ctx["agent_id"])
    agent.runtime = "claude_managed_agents"
    agent.data_class = DataClass.public
    version = create_agent_version(
        db, org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], agent_id=agent.id,
        name=agent.name, department=agent.department, instructions=agent.instructions or "",
        runtime="claude_managed_agents", data_class=DataClass.public,
        runtime_config={}, change_reason="Enable native outcome idempotency", created_by=ctx["user_id"],
    )
    agent.current_version_id = version.id
    db.flush()
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda _runtime: True)
    monkeypatch.setattr("app.execution_service.assert_managed_agents_eligible", lambda *_args, **_kwargs: None)
    common = dict(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"], task_id=ctx["task_id"],
        agent_id=agent.id, requested_by=ctx["user_id"], idempotency_key="outcome-idempotency",
    )
    first = {"description": "Produce a verified synthetic research brief.", "rubric": "# Rubric\n- Cite sources.", "max_iterations": 2}
    create_execution(db, **common, provider_outcome=first)
    with pytest.raises(ExecutionConflict):
        create_execution(db, **common, provider_outcome={**first, "max_iterations": 3})



def test_worker_rechecks_workforce_authorization_against_locked_live_rows(execution_context):
    from app.execution_service import current_execution_authorization_error
    from app.workforce_models import WorkforceCapability, WorkforceMember

    ctx = execution_context
    db = ctx["db"]
    member = WorkforceMember(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        agent_id=ctx["agent_id"],
        member_type="agent",
        name="Execution Test Agent",
        title="Test Agent",
        department_key="test_execution_agent",
        responsibilities=["Synthetic execution authorization test"],
        autonomy_level=1,
        status="active",
        is_founder_reserved=False,
    )
    db.add(member)
    db.flush()
    grant = WorkforceCapability(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        member_id=member.id,
        capability_key="task.execution",
        scope="workspace",
        allowed_data_classes=["synthetic"],
        allowed_actions=["task.execute"],
        tool_allowlist=[],
        budget_minor=0,
        currency="INR",
        enabled=True,
    )
    db.add(grant)
    db.flush()

    execution = create_test_execution(ctx, required_capability_action="task.execute")
    db.commit()
    agent = db.get(Agent, ctx["agent_id"])
    assert current_execution_authorization_error(db, execution, agent) is None

    # A concurrent founder pause/revocation is visible to the worker's
    # pre-dispatch authorization transaction and prevents provider start.
    grant.enabled = False
    db.flush()
    error = current_execution_authorization_error(db, execution, agent)
    assert error is not None
    assert error[0] == "WORKFORCE_CAPABILITY_REVOKED"

    grant.enabled = True
    member.status = "paused"
    db.flush()
    error = current_execution_authorization_error(db, execution, agent)
    assert error is not None
    assert error[0] == "WORKFORCE_MEMBER_INACTIVE"

    member.status = "active"
    agent.enabled = False
    db.flush()
    error = current_execution_authorization_error(db, execution, agent)
    assert error is not None
    assert error[0] == "AGENT_DISABLED"



def test_worker_reauthorization_blocks_commercial_rows_even_with_boolean_flag(execution_context):
    from app.execution_service import current_execution_authorization_error

    ctx = execution_context
    db = ctx["db"]
    execution = create_test_execution(ctx)
    db.commit()
    agent = db.get(Agent, ctx["agent_id"])

    execution.data_class = DataClass.commercial
    execution.client_authorized = False
    db.flush()
    error = current_execution_authorization_error(db, execution, agent)
    assert error is not None
    assert error[0] == "CLIENT_AUTHORIZATION_INVALID"

    # A bare boolean is not evidence of a client-specific authorization grant.
    execution.client_authorized = True
    db.flush()
    error = current_execution_authorization_error(db, execution, agent)
    assert error is not None
    assert error[0] == "CLIENT_AUTHORIZATION_REQUIRED"


def _commercial_execution_scope(ctx, *, authorization_client_id=None, expires_in_seconds=3600):
    from datetime import timedelta
    from app.domain_models import Client, Milestone, Project
    from app.security_models import ClientRuntimeAuthorization, MachineIdentity
    from app.models import Approval, ApprovalStatus

    db = ctx["db"]
    agent = db.query(Agent).filter_by(id=ctx["agent_id"]).one()
    agent.runtime = "claude_managed_agents"
    agent.data_class = DataClass.commercial
    client = Client(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        name=f"Commercial Client {uuid.uuid4().hex[:8]}", created_by=ctx["user_id"],
    )
    db.add(client)
    db.flush()
    project = Project(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        client_id=client.id, name="Client Delivery Project",
        owner_user_id=ctx["user_id"],
    )
    db.add(project)
    db.flush()
    milestone = Milestone(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        project_id=project.id, title="Authorized milestone",
    )
    db.add(milestone)
    db.flush()
    task = Task(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        milestone_id=milestone.id, title="Client task",
        description="Commercial client execution", created_by=ctx["user_id"],
    )
    db.add(task)
    secret = uuid.uuid4().hex
    identity = MachineIdentity(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        name=f"Agent identity {secret[:8]}", subject_type="agent",
        subject_id=agent.id, token_hash=secret * 2, token_prefix="test",
        scopes=["sessions:create", "tools:invoke", "tool:business.workflow.context.read"],
        allowed_data_classes=["public", "synthetic"],
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        created_by_user_id=ctx["user_id"],
    )
    db.add(identity)
    db.flush()
    approval = Approval(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        action_type="security.permission.change",
        resource_id=f"client-runtime:{client.id}:{identity.id}",
        idempotency_key=f"grant-{uuid.uuid4().hex}",
        request_payload={"operation": "grant_client_runtime"},
        status=ApprovalStatus.approved, requested_by=ctx["user_id"],
        decided_by=ctx["user_id"],
    )
    db.add(approval)
    db.flush()
    grant = ClientRuntimeAuthorization(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        client_id=authorization_client_id or client.id,
        machine_identity_id=identity.id,
        runtime="claude_managed_agents", data_class="commercial",
        purpose="Approved client execution", evidence_reference="contract:scope",
        approval_id=approval.id, granted_by_user_id=ctx["user_id"],
        granted_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
    )
    db.add(grant)
    db.flush()
    return agent, client, task, identity, grant


def test_commercial_execution_requires_a_client_runtime_authorization(execution_context, monkeypatch):
    ctx = execution_context
    agent, _, task, _, _ = _commercial_execution_scope(ctx)
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda runtime: True)
    monkeypatch.setattr("app.execution_service.assert_managed_agents_eligible", lambda data_class, client_authorized: None)

    with pytest.raises(PolicyViolation, match="founder-approved client runtime authorization"):
        create_execution(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            task_id=task.id, agent_id=agent.id, requested_by=ctx["user_id"],
            idempotency_key=f"commercial-no-grant-{uuid.uuid4().hex}",
        )


def test_commercial_execution_persists_client_and_grant_binding_and_rechecks_revocation(
    execution_context, monkeypatch
):
    from app.execution_service import current_execution_authorization_error

    ctx = execution_context
    agent, client, task, _, grant = _commercial_execution_scope(ctx)
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda runtime: True)
    monkeypatch.setattr("app.execution_service.assert_managed_agents_eligible", lambda data_class, client_authorized: None)

    execution = create_execution(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        task_id=task.id, agent_id=agent.id, requested_by=ctx["user_id"],
        idempotency_key=f"commercial-valid-{uuid.uuid4().hex}",
        client_runtime_authorization_id=grant.id,
    )
    ctx["db"].flush()
    assert execution.client_id == client.id
    assert execution.client_runtime_authorization_id == grant.id
    assert current_execution_authorization_error(ctx["db"], execution, agent) is None

    grant.revoked_at = datetime.now(timezone.utc)
    ctx["db"].flush()
    error = current_execution_authorization_error(ctx["db"], execution, agent)
    assert error is not None
    assert error[0] == "CLIENT_AUTHORIZATION_INVALID"


def test_commercial_execution_rejects_grant_for_another_client(execution_context, monkeypatch):
    ctx = execution_context
    from app.domain_models import Client

    other_client = Client(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        name="Other Client", created_by=ctx["user_id"],
    )
    ctx["db"].add(other_client)
    ctx["db"].flush()
    agent, _, task, _, grant = _commercial_execution_scope(
        ctx, authorization_client_id=other_client.id
    )
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda runtime: True)
    monkeypatch.setattr("app.execution_service.assert_managed_agents_eligible", lambda data_class, client_authorized: None)
    with pytest.raises(PolicyViolation, match="invalid, expired, revoked, or bound"):
        create_execution(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            task_id=task.id, agent_id=agent.id, requested_by=ctx["user_id"],
            idempotency_key=f"commercial-cross-client-{uuid.uuid4().hex}",
            client_runtime_authorization_id=grant.id,
        )



def test_provider_client_authorization_flag_comes_from_revalidated_grant_not_legacy_boolean():
    from types import SimpleNamespace
    from app.worker.processor import _provider_client_authorized_after_revalidation

    # The worker has already run current_execution_authorization_error before
    # constructing ExecutionRequest. A valid grant ID, not the legacy boolean,
    # is the only signal forwarded to the provider adapter.
    authorized = SimpleNamespace(
        data_class=DataClass.commercial,
        client_authorized=False,
        client_runtime_authorization_id="founder-approved-grant",
    )
    stale_boolean = SimpleNamespace(
        data_class=DataClass.commercial,
        client_authorized=True,
        client_runtime_authorization_id=None,
    )
    public = SimpleNamespace(
        data_class=DataClass.public,
        client_authorized=True,
        client_runtime_authorization_id="unexpected-grant",
    )
    assert _provider_client_authorized_after_revalidation(authorized) is True
    assert _provider_client_authorized_after_revalidation(stale_boolean) is False
    assert _provider_client_authorized_after_revalidation(public) is False


def test_sandbox_code_is_only_persisted_for_explicit_sandbox_runtime():
    from pathlib import Path
    service = Path("app/execution_service.py").read_text()
    schema = Path("app/schemas.py").read_text()
    assert 'sandbox_code: str | None = Field(default=None, min_length=1, max_length=20000)' in schema
    assert 'agent.runtime == "sandbox"' in service
    assert 'sandbox_code is accepted only for the sandbox runtime' in service
    assert 'sandbox_code=sandbox_code' in service


def test_sandbox_source_passes_data_protection_before_persistence():
    from pathlib import Path
    service = Path("app/execution_service.py").read_text()
    assert "normalized_sandbox_code, sandbox_report = sanitize_text(sandbox_code)" in service
    assert "Sandbox source contains data requiring redaction" in service
