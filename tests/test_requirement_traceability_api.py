"""API and authorization regressions for Phase 3 requirement traceability."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.domain_models import Milestone, Project, ProjectRequirementRevision, QAIssue
from app.models import (
    AuditEvent, EvaluationRun, Membership, Organization, Role, Task, User,
    Workspace, WorkspaceGrant,
)
from app.requirement_routes import router


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="requirement-owner@example.test", display_name="Requirement Owner")
    org = Organization(name="Requirement Org")
    other_org = Organization(name="Other Requirement Org")
    db.add_all([user, org, other_org])
    db.flush()
    ws = Workspace(id="req-ws", org_id=org.id, name="Requirement Workspace")
    other_ws = Workspace(id="req-other-ws", org_id=other_org.id, name="Other Workspace")
    db.add_all([ws, other_ws])
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.owner))
    db.flush()
    db.add(WorkspaceGrant(org_id=org.id, workspace_id=ws.id, user_id=user.id, granted_by=user.id))
    project = Project(org_id=org.id, workspace_id=ws.id, name="Delivery Project", owner_user_id=user.id)
    other_project = Project(org_id=org.id, workspace_id=ws.id, name="Other Project", owner_user_id=user.id)
    db.add_all([project, other_project])
    db.flush()
    milestone = Milestone(org_id=org.id, workspace_id=ws.id, project_id=project.id, title="Build")
    other_milestone = Milestone(org_id=org.id, workspace_id=ws.id, project_id=other_project.id, title="Other")
    db.add_all([milestone, other_milestone])
    db.flush()
    task = Task(org_id=org.id, workspace_id=ws.id, milestone_id=milestone.id, title="Implement", description="", created_by=user.id)
    other_task = Task(org_id=org.id, workspace_id=ws.id, milestone_id=other_milestone.id, title="Foreign project task", description="", created_by=user.id)
    db.add_all([task, other_task])
    db.flush()
    evaluation = EvaluationRun(
        org_id=org.id, workspace_id=ws.id, task_id=task.id,
        pack_name="synthetic-regression", score=0.8, passed=True,
        metrics={}, gate_results={}, evidence_trust="self_reported", created_by=user.id,
    )
    db.add(evaluation)
    issue = QAIssue(
        org_id=org.id, workspace_id=ws.id, project_id=project.id, task_id=task.id,
        title="Regression defect", description="Synthetic QA defect", severity="major",
        reproducible_steps=[], expected_result="", actual_result="", evidence_references=[],
        created_by_user_id=user.id,
    )
    db.add_all([evaluation, issue])
    db.commit()

    app = FastAPI()
    app.include_router(router)
    principal = {"user": user}

    def override_db():
        session = TestingSession()
        try:
            set_rls_context(session, user_id=principal["user"].id)
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_principal] = lambda: Principal(user=principal["user"])
    tc = TestClient(app)
    tc.org_id, tc.ws_id = org.id, ws.id
    tc.project_id, tc.other_project_id = project.id, other_project.id
    tc.task_id, tc.other_task_id = task.id, other_task.id
    tc.evaluation_id, tc.qa_issue_id = evaluation.id, issue.id
    tc.session_factory = TestingSession
    yield tc
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def headers():
    return {"Authorization": "Bearer requirement-test"}


def create_requirement(client):
    return client.post(
        f"/v1/orgs/{client.org_id}/projects/{client.project_id}/requirements",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "requirement_key": "REQ-001",
            "title": "Workspace-scoped requirement registry",
            "description": "Persist the normative requirement.",
            "priority": "high",
            "category": "security",
            "acceptance_criteria": ["Only authorized workspace members can read it."],
            "change_reason": "Initial approved scope",
        },
    )


def test_create_list_detail_and_revision_history_are_audited(client):
    created = create_requirement(client)
    assert created.status_code == 201, created.text
    requirement = created.json()["requirement"]
    assert requirement["current_revision"] == 1
    requirement_id = requirement["id"]

    listed = client.get(
        f"/v1/orgs/{client.org_id}/projects/{client.project_id}/requirements",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["current_revision"]["revision_number"] == 1

    revised = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/revisions",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "title": "Workspace-scoped requirement registry v2",
            "description": "Updated normative scope.",
            "priority": "critical",
            "category": "security",
            "acceptance_criteria": ["Workspace isolation is tested.", "History is append-only."],
            "change_reason": "Added explicit isolation acceptance",
        },
    )
    assert revised.status_code == 201, revised.text
    assert revised.json()["revision"]["revision_number"] == 2
    detail = client.get(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    assert detail.status_code == 200, detail.text
    assert [r["revision_number"] for r in detail.json()["revisions"]] == [2, 1]
    assert detail.json()["requirement"]["status"] == "draft"

    db = client.session_factory()
    try:
        assert db.query(ProjectRequirementRevision).filter_by(requirement_id=requirement_id).count() == 2
        events = db.query(AuditEvent).filter_by(resource_type="project_requirement", resource_id=requirement_id).all()
        assert {event.event_type for event in events} >= {"requirement.created", "requirement.revised"}
    finally:
        db.close()


def test_requirement_task_qa_and_evaluation_links_enforce_project_scope(client):
    created = create_requirement(client)
    requirement_id = created.json()["requirement"]["id"]
    linked = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/tasks",
        headers=headers(), json={"workspace_id": client.ws_id, "task_id": client.task_id},
    )
    assert linked.status_code == 201, linked.text

    foreign = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/tasks",
        headers=headers(), json={"workspace_id": client.ws_id, "task_id": client.other_task_id},
    )
    assert foreign.status_code == 409

    qa = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/qa-issues",
        headers=headers(), json={"workspace_id": client.ws_id, "qa_issue_id": client.qa_issue_id},
    )
    assert qa.status_code == 201, qa.text

    evaluation = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/evaluations",
        headers=headers(), json={"workspace_id": client.ws_id, "evaluation_run_id": client.evaluation_id},
    )
    assert evaluation.status_code == 201, evaluation.text
    assert evaluation.json()["created_by_user_id"]
    assert evaluation.json()["id"]

    trace = client.get(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/traceability",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    assert trace.status_code == 200, trace.text
    summary = trace.json()["summary"]
    assert summary["implementation_linked"] is True
    assert summary["open_qa_issue_count"] == 1
    assert summary["evaluation_linked"] is True
    assert summary["verified"] is False


def test_duplicate_requirement_key_and_sensitive_content_are_rejected(client):
    first = create_requirement(client)
    assert first.status_code == 201, first.text
    duplicate = create_requirement(client)
    assert duplicate.status_code == 409
    secret = client.post(
        f"/v1/orgs/{client.org_id}/projects/{client.project_id}/requirements",
        headers=headers(),
        json={
            "workspace_id": client.ws_id, "requirement_key": "REQ-SECRET",
            "title": "Credential handling requirement",
            "description": "api_key=sk-or-v1-123456789012345678901234",
            "acceptance_criteria": ["Secrets must not be stored."],
            "change_reason": "Security review",
        },
    )
    assert secret.status_code == 422



def test_reader_cannot_create_or_revise_requirements(client):
    db = client.session_factory()
    try:
        membership = db.query(Membership).filter_by(org_id=client.org_id).one()
        membership.role = Role.reviewer
        db.commit()
    finally:
        db.close()

    response = create_requirement(client)
    assert response.status_code == 403


def test_org_membership_without_exact_workspace_grant_cannot_read_requirements(client):
    db = client.session_factory()
    try:
        user = db.query(User).filter_by(email="requirement-owner@example.test").one()
        ungranted = Workspace(
            org_id=client.org_id, name="Un-granted workspace", created_by=user.id,
        )
        db.add(ungranted)
        db.flush()
        ungranted_project = Project(
            org_id=client.org_id, workspace_id=ungranted.id,
            name="Un-granted project", owner_user_id=user.id,
        )
        db.add(ungranted_project)
        db.commit()
        workspace_id = ungranted.id
        project_id = ungranted_project.id
    finally:
        db.close()

    response = client.get(
        f"/v1/orgs/{client.org_id}/projects/{project_id}/requirements",
        headers=headers(), params={"workspace_id": workspace_id},
    )
    # The authorization helper deliberately hides missing grants as 404.
    assert response.status_code == 404


def test_qa_issue_from_another_project_cannot_be_linked(client):
    requirement_id = create_requirement(client).json()["requirement"]["id"]
    db = client.session_factory()
    try:
        user = db.query(User).first()
        issue = QAIssue(
            org_id=client.org_id, workspace_id=client.ws_id,
            project_id=client.other_project_id, task_id=client.other_task_id,
            title="Other project defect", description="Must remain isolated",
            severity="major", reproducible_steps=[], expected_result="",
            actual_result="", evidence_references=[], created_by_user_id=user.id,
        )
        db.add(issue)
        db.commit()
        issue_id = issue.id
    finally:
        db.close()

    response = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/qa-issues",
        headers=headers(), json={"workspace_id": client.ws_id, "qa_issue_id": issue_id},
    )
    assert response.status_code == 404


def test_evaluation_without_requirement_task_edge_cannot_be_linked(client):
    requirement_id = create_requirement(client).json()["requirement"]["id"]
    db = client.session_factory()
    try:
        user = db.query(User).first()
        evaluation = EvaluationRun(
            org_id=client.org_id, workspace_id=client.ws_id,
            task_id=client.other_task_id, pack_name="unlinked-task",
            score=0.5, passed=False, metrics={}, gate_results={},
            evidence_trust="self_reported", created_by=user.id,
        )
        db.add(evaluation)
        db.commit()
        evaluation_id = evaluation.id
    finally:
        db.close()

    response = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/evaluations",
        headers=headers(),
        json={"workspace_id": client.ws_id, "evaluation_run_id": evaluation_id},
    )
    assert response.status_code == 409


def test_task_link_with_evaluation_history_cannot_be_removed_and_failed_audit_rolls_back(client):
    requirement_id = create_requirement(client).json()["requirement"]["id"]
    linked = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/tasks",
        headers=headers(), json={"workspace_id": client.ws_id, "task_id": client.task_id},
    )
    assert linked.status_code == 201, linked.text
    evaluation = client.post(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/evaluations",
        headers=headers(), json={"workspace_id": client.ws_id, "evaluation_run_id": client.evaluation_id},
    )
    assert evaluation.status_code == 201, evaluation.text

    response = client.delete(
        f"/v1/orgs/{client.org_id}/requirements/{requirement_id}/tasks/{client.task_id}",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    assert response.status_code == 409

    db = client.session_factory()
    try:
        assert db.query(AuditEvent).filter_by(
            event_type="requirement.task_unlinked", resource_id=requirement_id,
        ).count() == 0
    finally:
        db.close()


def test_duplicate_requirement_create_does_not_leave_failed_audit_event(client):
    first = create_requirement(client)
    assert first.status_code == 201, first.text
    db = client.session_factory()
    try:
        before = db.query(AuditEvent).filter_by(event_type="requirement.created").count()
    finally:
        db.close()

    duplicate = create_requirement(client)
    assert duplicate.status_code == 409

    db = client.session_factory()
    try:
        after = db.query(AuditEvent).filter_by(event_type="requirement.created").count()
        assert after == before == 1
    finally:
        db.close()
