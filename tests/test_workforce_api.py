from datetime import datetime, timedelta, timezone
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.models import Approval, ApprovalStatus, Membership, Organization, Role, User, Workspace, FounderAuthority, WorkspaceGrant, Agent, AgentVersion
from app.action_policy import workforce_capability_resource_id, workforce_member_activation_resource_id, agent_version_resource_id
from app.workforce_routes import router
from app.workforce_service import initialize_workforce
from app.agent_registry_service import ensure_initial_agent_version, create_agent_version, activate_agent_version
from app.config import settings
import app.domain_models  # noqa: F401 — register Revenue/Delivery tables before metadata.create_all
import app.workforce_models  # noqa: F401
import app.operations_models  # noqa: F401
import app.telephony.models  # noqa: F401
import uuid


@pytest.fixture()
def app_client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = factory()
    founder = User(email="founder@agency.test")
    operator = User(email="operator@agency.test")
    org = Organization(name="Workforce Test Agency")
    db.add_all([founder, operator, org]); db.flush()
    db.add_all([
        Membership(org_id=org.id, user_id=founder.id, role=Role.owner),
        Membership(org_id=org.id, user_id=operator.id, role=Role.operator),
        FounderAuthority(org_id=org.id, user_id=founder.id, active=True),
    ])
    workspace = Workspace(id="wf-test", org_id=org.id, name="Agency Workspace")
    db.add(workspace)
    db.flush()
    db.add_all([
        WorkspaceGrant(org_id=org.id, workspace_id=workspace.id, user_id=founder.id, granted_by=founder.id),
        WorkspaceGrant(org_id=org.id, workspace_id=workspace.id, user_id=operator.id, granted_by=founder.id),
    ])
    db.commit()
    identity={"user":founder, "principal":founder, "org":org, "workspace":workspace, "operator":operator}
    from app.main import app
    app.dependency_overrides.clear()
    def override_db():
        session=factory()
        try:
            set_rls_context(session, user_id=identity["principal"].id)
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db]=override_db
    app.dependency_overrides[get_principal]=lambda:Principal(user=identity["principal"])
    client=TestClient(app)
    client.identity=identity
    client.set_principal = lambda selected_user: identity.update(principal=selected_user)
    client.factory=factory
    raw_request = client.request

    def _create_test_approval(resource_id, payload):
        approval_db = factory()
        try:
            approval = Approval(
                org_id=org.id, workspace_id=workspace.id,
                action_type="security.permission.change", resource_id=resource_id,
                idempotency_key=f"workforce-approval-{uuid.uuid4().hex}",
                request_payload=payload, status=ApprovalStatus.approved,
                requested_by=founder.id, decided_by=founder.id,
            )
            approval_db.add(approval)
            approval_db.commit()
            return approval.id
        finally:
            approval_db.close()

    def _approval_for_workforce_request(method, url, kwargs):
        if method.upper() != "POST" or identity["principal"].id != founder.id:
            return
        path = str(url).split("?", 1)[0]
        parts = path.split("/")
        params = dict(kwargs.get("params") or {})
        workspace_id = params.get("workspace_id")
        if not workspace_id or params.get("approval_id"):
            return
        if path.endswith("/capabilities"):
            member_id = parts[-2]
            body = kwargs.get("json") or {}
            payload = {
                "operation": "configure", "member_id": member_id,
                "capability_key": body.get("capability_key"), "scope": body.get("scope", "workspace"),
                "allowed_data_classes": sorted(body.get("allowed_data_classes") or ["synthetic"]),
                "allowed_actions": sorted(body.get("allowed_actions") or []),
                "tool_allowlist": sorted(body.get("tool_allowlist") or []),
                "budget_minor": body.get("budget_minor", 0), "currency": body.get("currency", "INR"),
            }
            resource_id = workforce_capability_resource_id(
                workspace_id, member_id, payload["capability_key"], "configure",
            )
        elif path.endswith("/enable"):
            member_id, capability_id = parts[-4], parts[-2]
            approval_db = factory()
            try:
                from app.workforce_models import WorkforceCapability, WorkforceMember
                member = approval_db.query(WorkforceMember).filter_by(id=member_id).one()
                capability = approval_db.query(WorkforceCapability).filter_by(id=capability_id).one()
                payload = {
                    "operation": "enable", "member_id": member.id,
                    "capability_id": capability.id, "capability_key": capability.capability_key,
                    "scope": capability.scope,
                    "allowed_data_classes": sorted(capability.allowed_data_classes or []),
                    "allowed_actions": sorted(capability.allowed_actions or []),
                    "tool_allowlist": sorted(capability.tool_allowlist or []),
                    "budget_minor": capability.budget_minor, "currency": capability.currency,
                }
                resource_id = workforce_capability_resource_id(
                    workspace_id, member.id, capability.capability_key, "enable",
                )
            finally:
                approval_db.close()
        elif "/workforce/" in path and path.endswith("/activate"):
            member_id = parts[-2]
            approval_db = factory()
            try:
                from app.workforce_models import WorkforceCapability, WorkforceMember
                member = approval_db.query(WorkforceMember).filter_by(id=member_id).one()
                agent = approval_db.query(Agent).filter_by(id=member.agent_id).one()
                grants = approval_db.query(WorkforceCapability).filter_by(
                    org_id=org.id, workspace_id=workspace_id, member_id=member.id, enabled=True,
                ).all()
                eligible = [g for g in grants if agent.data_class.value in (g.allowed_data_classes or [])
                            and bool(set(g.allowed_actions or []) & {"task.execute", "research.execute", "report.generate"})
                            and not (g.tool_allowlist or [])]
                payload = {
                    "operation": "activate_member", "member_id": member.id,
                    "agent_id": agent.id, "runtime": agent.runtime,
                    "data_class": agent.data_class.value,
                    "capabilities": [
                        {"id": g.id, "capability_key": g.capability_key, "scope": g.scope,
                         "allowed_data_classes": sorted(g.allowed_data_classes or []),
                         "allowed_actions": sorted(g.allowed_actions or []),
                         "tool_allowlist": sorted(g.tool_allowlist or []),
                         "budget_minor": g.budget_minor, "currency": g.currency}
                        for g in sorted(eligible, key=lambda item: item.id)
                    ],
                }
                resource_id = workforce_member_activation_resource_id(workspace_id, member.id)
            finally:
                approval_db.close()
        else:
            return
        params["approval_id"] = _create_test_approval(resource_id, payload)
        kwargs["params"] = params

    def approved_request(method, url, **kwargs):
        _approval_for_workforce_request(method, url, kwargs)
        return raw_request(method, url, **kwargs)

    client.request = approved_request
    client.raw_request = raw_request
    yield client
    db.close(); Base.metadata.drop_all(engine); engine.dispose()


def test_founder_initializes_full_chart_idempotently(app_client):
    i=app_client.identity
    r=app_client.post(f"/v1/orgs/{i['org'].id}/workforce/bootstrap",params={"workspace_id":i["workspace"].id})
    assert r.status_code==200, r.text
    assert r.json()["departments"]==16
    assert r.json()["department_heads"]==16
    assert r.json()["specialists"]==16
    assert r.json()["group_heads"]==5
    assert r.json()["teams"] >= 20
    assert r.json()["positions"] >= 80
    r2=app_client.post(f"/v1/orgs/{i['org'].id}/workforce/bootstrap",params={"workspace_id":i["workspace"].id})
    assert r2.status_code==200, r2.text
    listing=app_client.get(f"/v1/orgs/{i['org'].id}/workforce",params={"workspace_id":i["workspace"].id})
    assert listing.status_code==200
    keys={x["department_key"] for x in listing.json()["members"]}
    assert all(key in keys for key in [
        "marketing_brand","business_development_sales","market_research_intelligence",
        "solutions_consulting_strategy","finance_accounts","legal_risk_compliance",
        "ai_research_innovation","ai_engineering_development","automation_integration_engineering",
        "infrastructure_it_operations","pmo","delivery_implementation",
        "quality_assurance_security","client_success_support","hr_people_operations",
        "administration_procurement","office_founder","office_chief_of_staff",
        "office_executive_assistant","growth","strategy_commercial","technology",
        "delivery_quality","business_operations",
    ])
    assert len(listing.json()["positions"]) >= 80
    assert len([u for u in listing.json()["units"] if u["unit_type"] == "team"]) >= 20


def test_organization_owner_without_founder_grant_cannot_initialize(app_client):
    i=app_client.identity
    app_client.set_principal(i["operator"])
    # Operator membership is also insufficient; founder grant is separately checked.
    r=app_client.post(f"/v1/orgs/{i['org'].id}/workforce/bootstrap",params={"workspace_id":i["workspace"].id})
    assert r.status_code==403


def test_capabilities_start_disabled_and_require_founder(app_client):
    i=app_client.identity
    app_client.post(f"/v1/orgs/{i['org'].id}/workforce/bootstrap",params={"workspace_id":i["workspace"].id})
    listing=app_client.get(f"/v1/orgs/{i['org'].id}/workforce",params={"workspace_id":i["workspace"].id}).json()
    specialist=next(x for x in listing["members"] if x["department_key"]=="ai_engineering_development")
    r=app_client.post(f"/v1/orgs/{i['org'].id}/workforce/{specialist['id']}/capabilities",
        params={"workspace_id":i["workspace"].id},
        json={"capability_key":"research.internal","scope":"workspace","allowed_data_classes":["synthetic"],
              "allowed_actions":["research.execute"],"tool_allowlist":[],"budget_minor":0})
    assert r.status_code==201, r.text
    assert r.json()["enabled"] is False
    assert r.json()["allowed_data_classes"]==["synthetic"]


def test_workforce_list_is_workspace_scoped(app_client):
    i=app_client.identity
    r=app_client.get(f"/v1/orgs/{i['org'].id}/workforce",params={"workspace_id":"other"})
    assert r.status_code==404



def test_initialize_workforce_reuses_existing_founder_and_chief(app_client):
    i=app_client.identity
    db=app_client.factory()
    result=initialize_workforce(db,org_id=i["org"].id,workspace_id=i["workspace"].id)
    db.commit()
    result2=initialize_workforce(db,org_id=i["org"].id,workspace_id=i["workspace"].id)
    db.commit()
    assert result==result2
    db.close()



def test_founder_bootstrap_route_and_workspace_scoped_workforce_read(app_client):
    i=app_client.identity
    bootstrap=app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id":i["workspace"].id},
    )
    assert bootstrap.status_code==200, bootstrap.text
    assert bootstrap.json()["departments"]==16
    listing=app_client.get(
        f"/v1/orgs/{i['org'].id}/workforce",
        params={"workspace_id":i["workspace"].id},
    )
    assert listing.status_code==200
    assert len([m for m in listing.json()["members"] if m["department_key"].endswith("_head")])==16


def test_workforce_delegation_requires_downward_manager_relation_and_enabled_capability(app_client):
    from app.models import Task, Agent
    from app.workforce_models import WorkforceMember, WorkforceCapability
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    db = app_client.factory()
    try:
        chief = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="office_chief_of_staff",
        ).one()
        head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development_head",
        ).one()
        specialist = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        chief.status = "active"
        head.status = "active"
        head.autonomy_level = 2
        db.get(Agent, head.agent_id).enabled = True
        db.get(Agent, head.agent_id).enabled = True
        specialist.status = "active"
        agent = db.get(Agent, specialist.agent_id)
        agent.enabled = True
        db.add(WorkforceCapability(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            member_id=specialist.id, capability_key="internal.research",
            scope="self", allowed_data_classes=["synthetic"],
            allowed_actions=["research.execute"], tool_allowlist=[],
            budget_minor=0, currency="INR", enabled=True,
        ))
        task = Task(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            title="Parent task", description="Synthetic test",
            created_by=i["user"].id,
        )
        db.add(task)
        db.commit()
        task_id, chief_id, head_id, specialist_id = task.id, chief.id, head.id, specialist.id
    finally:
        db.close()

    wrong_direction = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/delegations",
        json={
            "workspace_id": i["workspace"].id, "parent_task_id": task_id,
            "child_title": "Wrong direction", "delegated_by_member_id": head_id,
            "assigned_to_member_id": chief_id,
        },
    )
    assert wrong_direction.status_code == 403

    accepted = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/delegations",
        json={
            "workspace_id": i["workspace"].id, "parent_task_id": task_id,
            "child_title": "Research task", "delegated_by_member_id": head_id,
            "assigned_to_member_id": specialist_id,
        },
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["review_status"] == "pending"


def test_workforce_delegation_rejects_assignee_without_enabled_capability(app_client):
    from app.models import Task, Agent
    from app.workforce_models import WorkforceMember
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    db = app_client.factory()
    try:
        head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development_head",
        ).one()
        specialist = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        head.status = "active"
        head.autonomy_level = 2
        db.get(Agent, head.agent_id).enabled = True
        specialist.status = "active"
        from app.models import Agent
        agent = db.get(Agent, specialist.agent_id)
        agent.enabled = True
        task = Task(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            title="Parent task", created_by=i["user"].id,
        )
        db.add(task)
        db.commit()
        task_id, head_id, specialist_id = task.id, head.id, specialist.id
    finally:
        db.close()

    denied = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/delegations",
        json={
            "workspace_id": i["workspace"].id, "parent_task_id": task_id,
            "child_title": "Should fail", "delegated_by_member_id": head_id,
            "assigned_to_member_id": specialist_id,
        },
    )
    assert denied.status_code == 403
    assert "enabled, data-eligible execution capability" in denied.text


def test_founder_can_enable_capability_activate_execute_and_pause_member(app_client, monkeypatch):
    from app.config import settings
    from app.execution_service import create_execution
    from app.models import Agent, DataClass, Task
    from app.workforce_models import WorkforceMember, WorkforceCapability

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    i = app_client.identity
    boot = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    assert boot.status_code == 200, boot.text

    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        agent = db.get(Agent, member.agent_id)
        if db.query(FounderAuthority).filter_by(
            org_id=i["org"].id, user_id=i["user"].id,
        ).one_or_none() is None:
            db.add(FounderAuthority(
                org_id=i["org"].id, user_id=i["user"].id,
                active=True, grant_source="test_fixture",
            ))
            db.flush()
        mock_version = create_agent_version(
            db,
            org_id=i["org"].id,
            workspace_id=i["workspace"].id,
            agent_id=agent.id,
            name=agent.name,
            department=agent.department,
            instructions=agent.instructions or "",
            runtime="mock",
            data_class=DataClass.synthetic,
            runtime_config={},
            change_reason="Use deterministic mock runtime in the test fixture",
            created_by=i["user"].id,
        )
        activate_agent_version(
            db,
            org_id=i["org"].id,
            workspace_id=i["workspace"].id,
            agent_id=agent.id,
            version_id=mock_version.id,
            actor_user_id=i["user"].id,
        )
        task = Task(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            title="Execute internal research", description="Synthetic-only",
            created_by=i["user"].id,
        )
        db.add(task)
        db.commit()
        member_id, agent_id, task_id = member.id, agent.id, task.id
    finally:
        db.close()

    created = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities",
        params={"workspace_id": i["workspace"].id},
        json={
            "capability_key": "research.internal",
            "scope": "self",
            "allowed_data_classes": ["synthetic"],
            "allowed_actions": ["research.execute", "task.execute"],
            "tool_allowlist": [],
            "budget_minor": 0,
            "currency": "INR",
        },
    )
    assert created.status_code == 201, created.text
    capability_id = created.json()["id"]
    assert created.json()["enabled"] is False

    enabled = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities/{capability_id}/enable",
        params={"workspace_id": i["workspace"].id},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True

    activated = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/activate",
        params={"workspace_id": i["workspace"].id},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"
    assert activated.json()["enabled"] is True

    db = app_client.factory()
    try:
        execution = create_execution(
            db, org_id=i["org"].id, workspace_id=i["workspace"].id,
            task_id=task_id, agent_id=agent_id, requested_by=i["user"].id,
            idempotency_key="workforce-active-member-execution",
        )
        db.commit()
        assert execution.status.value == "queued"
    finally:
        db.close()

    from app.machine_identity import (
        authenticate_machine_token, create_agent_session, issue_machine_credential,
    )
    from app.security_models import MachineIdentity
    secret, token_hash, token_prefix = issue_machine_credential()
    db = app_client.factory()
    try:
        identity = MachineIdentity(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            name="Pause lifecycle test", subject_type="agent", subject_id=agent_id,
            token_hash=token_hash, token_prefix=token_prefix,
            scopes=["sessions:create"], allowed_data_classes=["synthetic"],
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            created_by_user_id=i["user"].id,
        )
        db.add(identity)
        db.flush()
        principal = authenticate_machine_token(
            f"Bearer aos_mi_{identity.id}.{secret}", db
        )
        session = create_agent_session(
            db, principal, purpose="Pause lifecycle test",
            data_class="synthetic", ttl_seconds=300,
        )
        identity_id, session_id = identity.id, session.id
        db.commit()
    finally:
        db.close()

    paused = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/pause",
        params={"workspace_id": i["workspace"].id},
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"
    assert paused.json()["active_agent_sessions_cancelled"] == 1
    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(id=member_id).one()
        agent = db.get(Agent, agent_id)
        grant = db.query(WorkforceCapability).filter_by(id=capability_id).one()
        assert member.status == "paused"
        assert agent.enabled is False
        assert grant.enabled is False
        from app.security_models import AgentSession
        session = db.query(AgentSession).filter_by(id=session_id).one()
        assert session.status == "cancelled"
        assert session.ended_at is not None
        from fastapi import HTTPException
        from app.machine_identity import authenticate_machine_token
        with pytest.raises(HTTPException) as exc:
            authenticate_machine_token(
                f"Bearer aos_mi_{identity_id}.{secret}", db
            )
        assert exc.value.status_code == 401
    finally:
        db.close()


def test_founder_capability_enable_rejects_protected_or_unknown_actions(app_client):
    from app.workforce_models import WorkforceMember
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        member_id = member.id
    finally:
        db.close()
    created = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities",
        params={"workspace_id": i["workspace"].id},
        json={
            "capability_key": "invalid.protected",
            "allowed_data_classes": ["synthetic"],
            "allowed_actions": ["production.release"],
            "tool_allowlist": [],
        },
    )
    assert created.status_code == 201
    enabled = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities/{created.json()['id']}/enable",
        params={"workspace_id": i["workspace"].id},
    )
    assert enabled.status_code == 403



def test_chief_of_staff_plan_creates_persisted_dependency_graph(app_client):
    from app.workforce_models import WorkforceMember, WorkforceCapability, OrchestrationPlan, Delegation, OrchestrationPlanDelegation
    from app.models import Agent, Task

    i = app_client.identity
    boot = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    assert boot.status_code == 200, boot.text
    db = app_client.factory()
    try:
        chief = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="office_chief_of_staff",
        ).one()
        chief.status = "active"
        chief.autonomy_level = 2
        db.get(Agent, chief.agent_id).enabled = True
        group_head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="technology",
        ).one()
        group_head.status = "active"
        group_head.autonomy_level = 2
        db.get(Agent, group_head.agent_id).enabled = True
        head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development_head",
        ).one()
        head.status = "active"
        head.autonomy_level = 2
        db.get(Agent, head.agent_id).enabled = True
        specialist = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        specialist.status = "active"
        db.get(Agent, specialist.agent_id).enabled = True
        for member in (group_head, head, specialist):
            db.add(WorkforceCapability(
                org_id=i["org"].id, workspace_id=i["workspace"].id,
                member_id=member.id, capability_key="internal.research",
                scope="self", allowed_data_classes=["synthetic"],
                allowed_actions=["research.execute"], tool_allowlist=[],
                budget_minor=0, currency="INR", enabled=True,
            ))
        db.commit()
        chief_id, group_head_id, head_id, specialist_id = (
            chief.id, group_head.id, head.id, specialist.id
        )
    finally:
        db.close()

    response = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plans",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Complete a synthetic QA review plan",
            "created_by_member_id": chief_id,
            "plan_title": "Synthetic QA plan",
            "tasks": [
                {
                    "workspace_id": i["workspace"].id,
                    "parent_task_id": "server-binds-root",
                    "child_title": "Prepare QA data",
                    "delegated_by_member_id": chief_id,
                    "assigned_to_member_id": group_head_id,
                    "review_required": False,
                },
                {
                    "workspace_id": i["workspace"].id,
                    "parent_task_id": "server-binds-root",
                    "child_title": "Run QA review",
                    "delegated_by_member_id": head_id,
                    "assigned_to_member_id": specialist_id,
                    "depends_on_ordinal": 1,
                    "review_required": True,
                },
            ],
        },
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["task_count"] == 2
    assert result["blocked_count"] == 1
    assert result["status"] == "in_progress"

    details = app_client.get(
        f"/v1/orgs/{i['org'].id}/workforce/plans/{result['id']}",
        params={"workspace_id": i["workspace"].id},
    )
    assert details.status_code == 200, details.text
    assert len(details.json()["tasks"]) == 2
    assert {task["status"] for task in details.json()["tasks"]} == {"ready", "blocked"}

    db = app_client.factory()
    try:
        plan = db.get(OrchestrationPlan, result["id"])
        links = db.query(OrchestrationPlanDelegation).filter_by(plan_id=plan.id).all()
        rows = [db.get(Delegation, link.delegation_id) for link in links]
        assert len(rows) == 2
        assert all(row.parent_task_id == plan.root_task_id for row in rows)
        assert sorted(row.sequence_no for row in rows) == [1, 2]
        chief = db.query(WorkforceMember).filter_by(id=chief_id).one()
        group_head = db.query(WorkforceMember).filter_by(id=group_head_id).one()
        head = db.query(WorkforceMember).filter_by(id=head_id).one()
        specialist = db.query(WorkforceMember).filter_by(id=specialist_id).one()
        assert group_head.manager_member_id == chief.id
        assert head.manager_member_id == group_head.id
        assert specialist.manager_member_id == head.id
    finally:
        db.close()

    cycle = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plans",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Reject a cyclic plan dependency",
            "created_by_member_id": chief_id,
            "tasks": [
                {
                    "workspace_id": i["workspace"].id,
                    "parent_task_id": "server-binds-root",
                    "child_title": "Task one",
                    "delegated_by_member_id": chief_id,
                    "assigned_to_member_id": group_head_id,
                    "depends_on_ordinal": 2,
                },
                {
                    "workspace_id": i["workspace"].id,
                    "parent_task_id": "server-binds-root",
                    "child_title": "Task two",
                    "delegated_by_member_id": head_id,
                    "assigned_to_member_id": specialist_id,
                },
            ],
        },
    )
    assert cycle.status_code == 422, cycle.text

    # Review cannot be passed before the delegated work reaches a terminal state.
    first_delegation_id = details.json()["tasks"][0]["delegation_id"]
    early_review = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/delegations/{first_delegation_id}/review",
        params={"workspace_id": i["workspace"].id, "decision": "waived"},
    )
    assert early_review.status_code == 409

    db = app_client.factory()
    try:
        blocked_row = db.get(Delegation, first_delegation_id)
        blocked_task = db.get(Task, blocked_row.child_task_id)
        blocked_row.status = "blocked"
        blocked_row.last_error_code = "AgentNotEnabled"
        blocked_task.status = "blocked"
        db.commit()
    finally:
        db.close()
    requeued = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/delegations/{first_delegation_id}/requeue",
        params={"workspace_id": i["workspace"].id},
    )
    assert requeued.status_code == 200, requeued.text
    assert requeued.json()["status"] == "ready"


def test_non_supervisor_cannot_create_plan(app_client):
    from app.workforce_models import WorkforceMember
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    db = app_client.factory()
    try:
        specialist = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        specialist.status = "active"
        db.commit()
        specialist_id = specialist.id
    finally:
        db.close()
    response = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plans",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Prepare an approved work plan",
            "created_by_member_id": specialist_id,
            "tasks": [{
                "workspace_id": i["workspace"].id,
                "parent_task_id": "ignored",
                "child_title": "Should not be assigned",
                "delegated_by_member_id": specialist_id,
                "assigned_to_member_id": specialist_id,
            }],
        },
    )
    assert response.status_code == 403

def _activate_plan_draft_chief(app_client):
    from app.models import Agent, DataClass
    from app.workforce_models import WorkforceMember, WorkforceCapability

    i = app_client.identity
    boot = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    assert boot.status_code == 200, boot.text
    db = app_client.factory()
    try:
        chief = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="office_chief_of_staff",
        ).one()
        chief.status = "active"
        chief.autonomy_level = 2
        agent = db.get(Agent, chief.agent_id)
        agent.enabled = True
        agent.runtime = "claude_managed_agents"
        agent.data_class = DataClass.synthetic
        capability = WorkforceCapability(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            member_id=chief.id, capability_key="plan.generate",
            scope="self", allowed_data_classes=["synthetic"],
            allowed_actions=["plan.generate"], tool_allowlist=[],
            budget_minor=0, currency="INR", enabled=True,
        )
        db.add(capability)
        db.commit()
        return chief.id
    finally:
        db.close()


def test_plan_draft_queue_is_founder_only_and_idempotent(app_client, monkeypatch):
    from app.workforce_models import OrchestrationPlanDraft
    from app.models import Execution
    from app.auth import Principal, get_principal

    chief_id = _activate_plan_draft_chief(app_client)
    monkeypatch.setattr("app.workforce_routes.settings.claude_managed_agents_enabled", True)
    monkeypatch.setattr("app.workforce_routes.is_runtime_available", lambda runtime: True)
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda runtime: True)

    i = app_client.identity
    payload = {
        "workspace_id": i["workspace"].id,
        "objective": "Prepare a synthetic agency workflow modernization plan",
        "plan_title": "Workflow modernization",
        "idempotency_key": "plan-draft-idempotency-001",
    }
    first = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts", json=payload,
    )
    assert first.status_code == 202, first.text
    result = first.json()
    assert result["status"] == "queued"
    assert result["execution_id"]

    second = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts", json=payload,
    )
    assert second.status_code == 202, second.text
    assert second.json()["id"] == result["id"]
    assert second.json()["execution_id"] == result["execution_id"]

    db = app_client.factory()
    try:
        assert db.query(OrchestrationPlanDraft).count() == 1
        assert db.query(Execution).count() == 1
        draft = db.get(OrchestrationPlanDraft, result["id"])
        execution = db.get(Execution, result["execution_id"])
        assert draft.created_by_member_id == chief_id
        assert execution.request_metadata == {
            "purpose": "workforce.plan_draft",
            "plan_draft_id": draft.id,
            "schema_version": 1,
        }
    finally:
        db.close()

    app_client.set_principal(i["operator"])
    denied = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts", json={
            **payload, "idempotency_key": "plan-draft-idempotency-002",
        },
    )
    assert denied.status_code == 403


def test_plan_draft_rejects_personal_contact_data(app_client):
    i = app_client.identity
    response = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Prepare a plan and contact asaif@example.com about delivery",
            "plan_title": "Unsafe objective",
            "idempotency_key": "plan-draft-pii-guard-001",
        },
    )
    assert response.status_code == 422


def test_plan_draft_schema_rejects_forward_dependencies():
    from app.workforce_planning import PlanDraftOutputError, validate_plan_draft_output

    valid = {
        "schema_version": 1,
        "summary": "A staged synthetic delivery plan",
        "tasks": [
            {
                "title": "Prepare implementation outline",
                "description": "Define the implementation boundaries and acceptance tests.",
                "department_key": "solutions_consulting_strategy",
                "depends_on_ordinal": None,
                "acceptance_criteria": ["The outline contains testable milestones."],
                "review_required": True,
            },
            {
                "title": "Implement synthetic prototype",
                "description": "Build a bounded prototype using synthetic inputs.",
                "department_key": "ai_engineering_development",
                "depends_on_ordinal": 1,
                "acceptance_criteria": ["The prototype passes the stated tests."],
                "review_required": True,
            },
        ],
        "risks": [],
        "founder_decisions": [],
    }
    parsed = validate_plan_draft_output(__import__("json").dumps(valid))
    assert len(parsed["tasks"]) == 2
    valid["tasks"][0]["depends_on_ordinal"] = 2
    with pytest.raises(PlanDraftOutputError, match="schema_invalid"):
        validate_plan_draft_output(__import__("json").dumps(valid))

def test_chief_of_staff_draft_requires_founder_assignment_before_plan_creation(
    app_client, monkeypatch,
):
    import json
    from app.auth import Principal, get_principal
    from app.models import Agent, Execution, Task
    from app.workforce_models import (
        WorkforceMember, WorkforceCapability, OrchestrationPlan,
        OrchestrationPlanDraft, Delegation,
    )
    from app.worker_service import (
        claim_next_execution, start_execution, complete_execution,
    )

    chief_id = _activate_plan_draft_chief(app_client)
    i = app_client.identity
    monkeypatch.setattr("app.workforce_routes.settings.claude_managed_agents_enabled", True)
    monkeypatch.setattr("app.workforce_routes.is_runtime_available", lambda runtime: True)
    monkeypatch.setattr("app.execution_service.is_runtime_available", lambda runtime: True)

    db = app_client.factory()
    try:
        group_head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="technology",
        ).one()
        department_head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development_head",
        ).one()
        for member in (group_head, department_head):
            member.status = "active"
            member.autonomy_level = 2
            db.get(Agent, member.agent_id).enabled = True
        db.add(WorkforceCapability(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            member_id=department_head.id, capability_key="task.execute",
            scope="self", allowed_data_classes=["synthetic"],
            allowed_actions=["task.execute"], tool_allowlist=[],
            budget_minor=0, currency="INR", enabled=True,
        ))
        assert group_head.manager_member_id == chief_id
        assert department_head.manager_member_id == group_head.id
        group_head_id, department_head_id = group_head.id, department_head.id
        db.commit()
    finally:
        db.close()

    created = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Prepare a synthetic AI engineering delivery plan",
            "plan_title": "Synthetic AI delivery",
            "idempotency_key": "plan-draft-approve-flow-001",
        },
    )
    assert created.status_code == 202, created.text
    draft_id = created.json()["id"]
    execution_id = created.json()["execution_id"]

    db = app_client.factory()
    try:
        assert db.query(OrchestrationPlan).count() == 0
        draft = db.get(OrchestrationPlanDraft, draft_id)
        execution = db.get(Execution, execution_id)
        claimed = claim_next_execution(
            db, worker_id="synthetic-plan-review-worker", lease_seconds=30,
        )
        assert claimed is not None
        _, attempt = claimed
        db.commit()
        start_execution(
            db, execution_id=execution.id, attempt_id=attempt.id,
            worker_id="synthetic-plan-review-worker", lease_seconds=30,
        )
        db.commit()
        proposal = {
            "schema_version": 1,
            "summary": "A bounded synthetic AI engineering delivery plan",
            "tasks": [{
                "title": "Build the bounded AI prototype",
                "description": "Implement the synthetic prototype and its deterministic tests.",
                "department_key": "ai_engineering_development",
                "depends_on_ordinal": None,
                "acceptance_criteria": ["The prototype passes the synthetic regression suite."],
                "review_required": True,
            }],
            "risks": [],
            "founder_decisions": [],
        }
        complete_execution(
            db, execution_id=execution.id, attempt_id=attempt.id,
            worker_id="synthetic-plan-review-worker",
            result={
                "provider": "mock", "external_run_id": "synthetic-plan-run",
                "status": "succeeded", "detail": json.dumps(proposal),
            },
        )
        db.commit()
    finally:
        db.close()

    detail = app_client.get(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts/{draft_id}",
        params={"workspace_id": i["workspace"].id},
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "ready_for_review"
    assert detail.json()["suggested_plan"]["tasks"][0]["department_key"] == "ai_engineering_development"

    # A non-founder cannot approve the proposal even after a valid model response.
    app_client.set_principal(i["operator"])
    denied = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts/{draft_id}/approve",
        params={"workspace_id": i["workspace"].id},
        json={"assignments": [{
            "ordinal": 1,
            "delegated_by_member_id": group_head_id,
            "assigned_to_member_id": department_head_id,
            "review_required": True,
        }]},
    )
    assert denied.status_code == 403
    app_client.set_principal(i["user"])

    approved = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plan-drafts/{draft_id}/approve",
        params={"workspace_id": i["workspace"].id},
        json={"assignments": [{
            "ordinal": 1,
            "delegated_by_member_id": group_head_id,
            "assigned_to_member_id": department_head_id,
            "review_required": True,
        }]},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["task_count"] == 1
    assert approved.json()["draft_status"] == "approved"

    db = app_client.factory()
    try:
        saved_draft = db.get(OrchestrationPlanDraft, draft_id)
        assert saved_draft.status == "approved"
        assert db.query(OrchestrationPlan).count() == 1
        assert db.query(Delegation).count() == 1
        assert db.query(Task).filter(Task.title == "Build the bounded AI prototype").count() == 1
        assert saved_draft.approved_plan_id == approved.json()["id"]
    finally:
        db.close()


def test_plan_read_api_rejects_other_workspace(app_client):
    i = app_client.identity
    response = app_client.get(
        f"/v1/orgs/{i['org'].id}/workforce/plans",
        params={"workspace_id": "other-workspace"},
    )
    assert response.status_code == 404


def test_supervisor_plan_cannot_delegate_outside_its_reporting_tree(app_client):
    from app.workforce_models import WorkforceMember, WorkforceCapability
    from app.models import Agent

    i = app_client.identity
    boot = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    assert boot.status_code == 200, boot.text
    db = app_client.factory()
    try:
        technology = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="technology",
        ).one()
        growth = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="growth",
        ).one()
        marketing_head = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="marketing_brand_head",
        ).one()
        for member in (technology, growth, marketing_head):
            member.status = "active"
            member.autonomy_level = 2
            db.get(Agent, member.agent_id).enabled = True
        db.add(WorkforceCapability(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            member_id=marketing_head.id, capability_key="internal.research",
            scope="self", allowed_data_classes=["synthetic"],
            allowed_actions=["research.execute"], tool_allowlist=[],
            budget_minor=0, currency="INR", enabled=True,
        ))
        assert growth.manager_member_id != technology.id
        assert marketing_head.manager_member_id == growth.id
        technology_id, growth_id, marketing_head_id = (
            technology.id, growth.id, marketing_head.id
        )
        db.commit()
    finally:
        db.close()

    response = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plans",
        json={
            "workspace_id": i["workspace"].id,
            "objective": "Reject delegation outside this supervisor's authority",
            "created_by_member_id": technology_id,
            "tasks": [{
                "workspace_id": i["workspace"].id,
                "parent_task_id": "server-owned-root",
                "child_title": "Marketing research task",
                "delegated_by_member_id": growth_id,
                "assigned_to_member_id": marketing_head_id,
            }],
        },
    )
    assert response.status_code == 403
    assert "outside the plan creator's reporting tree" in response.text


def test_non_founder_cannot_refresh_orchestration_plan(app_client):
    i = app_client.identity
    app_client.app.dependency_overrides[get_principal] = (
        lambda: Principal(user=i["operator"])
    )
    response = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/plans/not-a-plan/refresh",
        params={"workspace_id": i["workspace"].id},
    )
    assert response.status_code == 403



def test_skill_catalog_api_is_authenticated_and_tool_free(app_client):
    identity = app_client.identity
    response = app_client.get(f"/v1/orgs/{identity['org'].id}/skills")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["skills"]) == 31
    assert any(skill["name"] == "ai-red-team-assessment" for skill in payload["skills"])
    assert all(skill["enabled"] is False for skill in payload["skills"])
    assert all(skill["allowed_tools"] == [] for skill in payload["skills"])

    detail = app_client.get(
        f"/v1/orgs/{identity['org'].id}/skills/test-driven-development"
    )
    assert detail.status_code == 200, detail.text
    assert "red-green-refactor" in detail.json()["content"]
    assert detail.json()["sources"]

    missing = app_client.get(
        f"/v1/orgs/{identity['org'].id}/skills/not-a-real-skill"
    )
    assert missing.status_code == 404


def test_founder_can_enable_exact_registered_tool_grant(app_client, monkeypatch):
    from app.config import settings
    from app.models import Agent, DataClass
    from app.workforce_models import WorkforceMember

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    i = app_client.identity
    boot = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    assert boot.status_code == 200, boot.text
    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        agent = db.get(Agent, member.agent_id)
        agent.runtime = "mock"
        agent.data_class = DataClass.synthetic
        db.commit()
        member_id = member.id
    finally:
        db.close()
    created = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities",
        params={"workspace_id": i["workspace"].id},
        json={
            "capability_key": "system.health.read",
            "scope": "self",
            "allowed_data_classes": ["synthetic"],
            "allowed_actions": ["task.execute"],
            "tool_allowlist": ["system.health.read"],
            "budget_minor": 0,
            "currency": "INR",
        },
    )
    assert created.status_code == 201, created.text
    enabled = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities/{created.json()['id']}/enable",
        params={"workspace_id": i["workspace"].id},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True


def test_founder_cannot_enable_tool_grant_with_insufficient_scope(app_client, monkeypatch):
    from app.config import settings
    from app.models import Agent, DataClass
    from app.workforce_models import WorkforceMember

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            department_key="business_development_sales",
        ).one()
        agent = db.get(Agent, member.agent_id)
        agent.runtime = "mock"
        agent.data_class = DataClass.synthetic
        db.commit()
        member_id = member.id
    finally:
        db.close()
    created = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities",
        params={"workspace_id": i["workspace"].id},
        json={
            "capability_key": "lead.research.capture",
            "scope": "self",
            "allowed_data_classes": ["public"],
            "allowed_actions": ["research.execute"],
            "tool_allowlist": ["revenue.lead.research.capture"],
            "budget_minor": 0,
            "currency": "INR",
        },
    )
    assert created.status_code == 201, created.text
    enabled = app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/{member_id}/capabilities/{created.json()['id']}/enable",
        params={"workspace_id": i["workspace"].id},
    )
    assert enabled.status_code == 403


def test_specialist_catalog_and_team_blueprints_are_workspace_scoped(app_client):
    i = app_client.identity
    base = f"/v1/orgs/{i['org'].id}/workforce"
    specialists = app_client.get(f"{base}/specialists", params={"workspace_id": i["workspace"].id})
    assert specialists.status_code == 200, specialists.text
    payload = specialists.json()
    ids = {item["specialist_key"] for item in payload["specialists"]}
    assert {"multi_agent_architect", "database_reliability_engineer", "privacy_engineer",
            "ai_code_security_auditor", "ui_finish_gate_reviewer", "discovery_coach"} <= ids
    assert all(item["runtime_owner"] == "claude" for item in payload["specialists"])
    assert all(item["status"] == "catalogued" for item in payload["specialists"])
    assert all(item["default_enabled"] is False for item in payload["specialists"])
    assert all("mission" not in item and "responsibilities" not in item for item in payload["specialists"])
    from agents.specialists.catalog import SPECIALIST_PROFILES
    assert {item["specialist_key"] for item in SPECIALIST_PROFILES} == ids
    assert all(item["review_gate"] for item in SPECIALIST_PROFILES)

    blueprints = app_client.get(f"{base}/blueprints", params={"workspace_id": i["workspace"].id})
    assert blueprints.status_code == 200, blueprints.text
    assert blueprints.json()["schema_version"] == 1
    runs = blueprints.json()["blueprints"]
    assert {"client_onboarding_delivery", "enterprise_feature_delivery",
            "marketing_campaign", "incident_response"} <= {item["slug"] for item in runs}
    for blueprint in runs:
        assert blueprint["groups"]
        assert all(group["activation"] in {"always", "phase", "as_needed", "post_fix"}
                   for group in blueprint["groups"])
        assert all(task["review_required"] is True
                   for group in blueprint["groups"] for task in group["tasks"])
        assert all(task["specialist_key"] in ids
                   for group in blueprint["groups"] for task in group["tasks"])


def test_specialist_and_blueprint_catalogs_reject_inaccessible_workspace(app_client):
    i = app_client.identity
    base = f"/v1/orgs/{i['org'].id}/workforce"
    for suffix in ("specialists", "blueprints"):
        response = app_client.get(f"{base}/{suffix}", params={"workspace_id": "not-granted"})
        assert response.status_code == 404


def test_operator_can_read_catalog_but_cannot_change_founder_authority(app_client):
    i = app_client.identity
    app_client.set_principal(i["operator"])
    base = f"/v1/orgs/{i['org'].id}/workforce"
    response = app_client.get(f"{base}/specialists", params={"workspace_id": i["workspace"].id})
    assert response.status_code == 200
    # The catalogue exposes no activation or grant mutation endpoint.
    assert not any("/specialists/activate" in path for path in app_client.app.openapi()["paths"])


def test_workforce_capability_configuration_rejects_missing_approval(app_client):
    i = app_client.identity
    app_client.post(
        f"/v1/orgs/{i['org'].id}/workforce/bootstrap",
        params={"workspace_id": i["workspace"].id},
    )
    listing = app_client.get(
        f"/v1/orgs/{i['org'].id}/workforce",
        params={"workspace_id": i["workspace"].id},
    ).json()
    specialist = next(
        item for item in listing["members"]
        if item["department_key"] == "ai_engineering_development"
    )
    response = app_client.raw_request(
        "POST",
        f"/v1/orgs/{i['org'].id}/workforce/{specialist['id']}/capabilities",
        params={"workspace_id": i["workspace"].id},
        json={
            "capability_key": "research.unapproved",
            "scope": "workspace",
            "allowed_data_classes": ["synthetic"],
            "allowed_actions": ["research.execute"],
            "tool_allowlist": [],
            "budget_minor": 0,
            "currency": "INR",
        },
    )
    assert response.status_code == 422
    db = app_client.factory()
    try:
        from app.workforce_models import WorkforceCapability
        assert db.query(WorkforceCapability).filter_by(
            org_id=i["org"].id, workspace_id=i["workspace"].id,
            member_id=specialist["id"], capability_key="research.unapproved",
        ).count() == 0
    finally:
        db.close()



def test_agent_version_activation_and_rollback_require_exact_founder_approval(app_client, monkeypatch):
    client = app_client
    identity = client.identity
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)

    db = client.factory()
    try:
        agent = Agent(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            name="Versioned Test Agent",
            department="Engineering",
            instructions="Original instructions.",
            runtime="mock",
            data_class="synthetic",
            enabled=True,
        )
        db.add(agent)
        db.flush()
        version_one = ensure_initial_agent_version(
            db, agent, created_by=identity["principal"].id,
        )
        db.commit()
        agent_id = agent.id
        version_one_id = version_one.id
        version_one_hash = version_one.config_sha256
    finally:
        db.close()

    base_url = f"/v1/orgs/{identity['org'].id}/agents/{agent_id}/versions"
    created = client.post(
        base_url,
        params={"workspace_id": identity["workspace"].id},
        json={
            "name": "Version Two",
            "department": "Solutions",
            "instructions": "Updated instructions.",
            "runtime": "mock",
            "data_class": "synthetic",
            "runtime_config": {},
            "change_reason": "Improve execution instructions",
        },
    )
    assert created.status_code == 201, created.text
    draft = created.json()
    assert draft["version_number"] == 2
    assert draft["is_active"] is False

    client.set_principal(identity["operator"])
    hidden_versions = client.get(
        base_url, params={"workspace_id": identity["workspace"].id},
    )
    assert hidden_versions.status_code == 403
    client.set_principal(identity["user"])

    def create_approval(resource_id, payload):
        approval_db = client.factory()
        try:
            approval = Approval(
                org_id=identity["org"].id,
                workspace_id=identity["workspace"].id,
                action_type="security.permission.change",
                resource_id=resource_id,
                idempotency_key=f"agent-version-approval-{uuid.uuid4().hex}",
                request_payload=payload,
                status=ApprovalStatus.approved,
                requested_by=identity["principal"].id,
                decided_by=identity["principal"].id,
            )
            approval_db.add(approval)
            approval_db.commit()
            return approval.id
        finally:
            approval_db.close()

    activation_payload = {
        "operation": "activate",
        "agent_id": agent_id,
        "version_id": draft["id"],
        "config_sha256": draft["config_sha256"],
    }
    activation_approval = create_approval(
        agent_version_resource_id(
            identity["workspace"].id, agent_id, draft["id"], "activate",
        ),
        activation_payload,
    )
    activated = client.post(
        f"{base_url}/{draft['id']}/activate",
        params={"workspace_id": identity["workspace"].id},
        json={"approval_id": activation_approval},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["is_active"] is True

    rollback_reason = "Restore the original tested configuration"
    rollback_payload = {
        "operation": "rollback",
        "agent_id": agent_id,
        "source_version_id": version_one_id,
        "source_config_sha256": version_one_hash,
        "change_reason": rollback_reason,
    }
    rollback_approval = create_approval(
        agent_version_resource_id(
            identity["workspace"].id, agent_id, version_one_id, "rollback",
        ),
        rollback_payload,
    )
    rolled_back = client.post(
        f"{base_url}/{version_one_id}/rollback",
        params={"workspace_id": identity["workspace"].id},
        json={"approval_id": rollback_approval, "change_reason": rollback_reason},
    )
    assert rolled_back.status_code == 200, rolled_back.text
    assert rolled_back.json()["version_number"] == 3
    assert rolled_back.json()["config_sha256"] == version_one_hash
    assert rolled_back.json()["is_active"] is True

    verify_db = client.factory()
    try:
        versions = verify_db.query(AgentVersion).filter_by(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            agent_id=agent_id,
        ).order_by(AgentVersion.version_number).all()
        assert [version.version_number for version in versions] == [1, 2, 3]
        agent = verify_db.query(Agent).filter_by(id=agent_id).one()
        assert agent.current_version_id == versions[2].id
        assert agent.instructions == "Original instructions."
    finally:
        verify_db.close()


def test_agent_lifecycle_locks_follow_tool_gateway_order(app_client, monkeypatch):
    """Workforce lifecycle locks identities, Agent, sessions, member, then grants."""
    from sqlalchemy.orm import Query
    from app.security_models import AgentSession, MachineIdentity
    from app.workforce_models import WorkforceCapability, WorkforceMember
    from app.workforce_routes import _lock_agent_lifecycle_rows

    identity = app_client.identity
    bootstrap = app_client.post(
        f"/v1/orgs/{identity['org'].id}/workforce/bootstrap",
        params={"workspace_id": identity["workspace"].id},
    )
    assert bootstrap.status_code == 200, bootstrap.text

    db = app_client.factory()
    try:
        member = db.query(WorkforceMember).filter_by(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            department_key="ai_engineering_development",
        ).one()
        agent = db.query(Agent).filter_by(id=member.agent_id).one()
        machine_identity = MachineIdentity(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            name="Lifecycle lock-order test identity",
            subject_type="agent",
            subject_id=agent.id,
            token_hash="a" * 64,
            token_prefix="aos_mi_test",
            scopes=["sessions:create", "tools:invoke"],
            allowed_data_classes=["synthetic"],
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            created_by_user_id=identity["user"].id,
        )
        db.add(machine_identity)
        db.flush()
        session = AgentSession(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            machine_identity_id=machine_identity.id,
            purpose="Lifecycle lock-order regression",
            data_class="synthetic",
            status="active",
            created_at=datetime.now(timezone.utc),
            last_seen_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
        )
        capability = WorkforceCapability(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            member_id=member.id,
            capability_key="lifecycle.lock.order",
            scope="workspace",
            allowed_data_classes=["synthetic"],
            allowed_actions=["task.execute"],
            tool_allowlist=["system.health.read"],
            budget_minor=0,
            currency="INR",
            enabled=True,
        )
        db.add_all([session, capability])
        db.commit()

        locked_entities = []
        original = Query.with_for_update

        def record_lock(query, *args, **kwargs):
            locked_entities.append(query.column_descriptions[0]["entity"])
            return original(query, *args, **kwargs)

        monkeypatch.setattr(Query, "with_for_update", record_lock)
        locked_member, locked_agent, identities, sessions, capabilities = (
            _lock_agent_lifecycle_rows(
                db, identity["org"].id, identity["workspace"].id, member.id,
            )
        )

        assert locked_member.id == member.id
        assert locked_agent.id == agent.id
        assert [row.id for row in identities] == [machine_identity.id]
        assert [row.id for row in sessions] == [session.id]
        assert [row.id for row in capabilities] == [capability.id]
        assert locked_entities == [
            MachineIdentity, Agent, AgentSession, WorkforceMember, WorkforceCapability,
        ]
    finally:
        db.close()


def test_founder_can_assign_and_unassign_workspace_position_without_enabling_member(app_client):
    from app.workforce_models import WorkforceMember, WorkforcePosition

    client = app_client
    identity = client.identity
    db = client.factory()
    try:
        initialize_workforce(
            db, org_id=identity["org"].id, workspace_id=identity["workspace"].id,
        )
        position = db.query(WorkforcePosition).filter_by(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            department_key="ai_engineering_development",
            assigned_member_id=None,
        ).filter(WorkforcePosition.autonomy_ceiling >= 1).first()
        member = db.query(WorkforceMember).filter_by(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
            department_key="ai_engineering_development",
            member_type="agent",
        ).first()
        assert position is not None and member is not None
        position_id, member_id = position.id, member.id
        db.commit()
    finally:
        db.close()

    response = client.put(
        f"/v1/orgs/{identity['org'].id}/workforce/positions/{position_id}/assignment",
        params={"workspace_id": identity["workspace"].id},
        json={"member_id": member_id},
    )
    assert response.status_code == 200
    assert response.json()["assigned_member_id"] == member_id
    assert response.json()["capabilities_changed"] is False

    db = client.factory()
    try:
        persisted_member = db.query(WorkforceMember).filter_by(id=member_id).one()
        assert persisted_member.status == "planned"
        assert db.query(WorkforcePosition).filter_by(id=position_id).one().assigned_member_id == member_id
    finally:
        db.close()

    response = client.put(
        f"/v1/orgs/{identity['org'].id}/workforce/positions/{position_id}/assignment",
        params={"workspace_id": identity["workspace"].id},
        json={"member_id": None},
    )
    assert response.status_code == 200
    assert response.json()["assigned_member_id"] is None


def test_operator_cannot_assign_workforce_position(app_client):
    from app.workforce_models import WorkforcePosition

    client = app_client
    identity = client.identity
    db = client.factory()
    try:
        initialize_workforce(
            db, org_id=identity["org"].id, workspace_id=identity["workspace"].id,
        )
        position = db.query(WorkforcePosition).filter_by(
            org_id=identity["org"].id,
            workspace_id=identity["workspace"].id,
        ).first()
        position_id = position.id
        db.commit()
    finally:
        db.close()

    client.set_principal(identity["operator"])
    response = client.put(
        f"/v1/orgs/{identity['org'].id}/workforce/positions/{position_id}/assignment",
        params={"workspace_id": identity["workspace"].id},
        json={"member_id": None},
    )
    assert response.status_code == 403

