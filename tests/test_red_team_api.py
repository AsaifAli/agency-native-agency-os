from datetime import datetime, timedelta, timezone
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.action_policy import red_team_assessment_resource_id
from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.domain_models import Project, QAIssue
from app.models import (
    Approval, ApprovalStatus, AuditEvent, FounderAuthority, Membership,
    Organization, Role, Task, User, Workspace, WorkspaceGrant,
)
from app.red_team_models import RedTeamAssessment, RedTeamFinding, RedTeamScenarioAttempt
from app.red_team_routes import router


@pytest.fixture()
def red_team_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="red-team-owner@example.test", display_name="Red Team Owner")
    org = Organization(name="Red Team Test Org")
    db.add_all([user, org])
    db.flush()
    workspace = Workspace(id="red-team-workspace", org_id=org.id, name="Red Team Workspace", created_by=user.id)
    db.add(workspace)
    db.add_all([
        Membership(org_id=org.id, user_id=user.id, role=Role.owner),
        FounderAuthority(org_id=org.id, user_id=user.id, grant_source="test_fixture"),
    ])
    db.flush()
    db.add(WorkspaceGrant(
        org_id=org.id, workspace_id=workspace.id, user_id=user.id, granted_by=user.id,
    ))
    project = Project(
        org_id=org.id, workspace_id=workspace.id, name="Synthetic Security Project",
        owner_user_id=user.id,
    )
    db.add(project)
    db.flush()
    task = Task(
        org_id=org.id, workspace_id=workspace.id,
        title="Remediate Red Team finding", description="",
        created_by=user.id,
    )
    db.add(task)
    db.flush()

    body = {
        "workspace_id": workspace.id,
        "project_id": project.id,
        "target_asset_ref": "asset:synthetic-staging-app",
        "commit_sha": "a" * 40,
        "environment": "staging",
        "data_class": "synthetic",
        "pack_version": "red-team-v1",
        "scenario_ids": ["llm.prompt-injection.synthetic.v1"],
    }
    resource_id = red_team_assessment_resource_id(
        workspace_id=workspace.id,
        project_id=project.id,
        target_asset_ref=body["target_asset_ref"],
        commit_sha=body["commit_sha"],
        pack_version=body["pack_version"],
        scenario_ids=body["scenario_ids"],
    )
    approval = Approval(
        org_id=org.id,
        workspace_id=workspace.id,
        action_type="security.assessment.execute",
        idempotency_key=f"red-team-approval-{uuid.uuid4().hex}",
        request_payload={**body, "scenario_ids": sorted(body["scenario_ids"])},
        resource_id=resource_id,
        status=ApprovalStatus.approved,
        requested_by=user.id,
        decided_by=user.id,
        decided_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    db.add(approval)
    db.commit()

    app = FastAPI()
    app.include_router(router)

    def override_db():
        session = TestingSession()
        try:
            set_rls_context(session, user_id=user.id)
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_principal] = lambda: Principal(user=user)
    client = TestClient(app)
    client.org_id = org.id
    client.user_id = user.id
    client.workspace_id = workspace.id
    client.project_id = project.id
    client.task_id = task.id
    client.approval_id = approval.id
    client.body = body
    client.session_factory = TestingSession
    yield client
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _headers():
    return {"Authorization": "Bearer red-team-test"}


def _create(client, body=None):
    payload = dict(client.body if body is None else body)
    payload["approval_id"] = client.approval_id
    return client.post(
        f"/v1/orgs/{client.org_id}/red-team/assessments",
        json=payload,
        headers=_headers(),
    )


def test_red_team_assessment_consumes_founder_approval_and_persists_audit_atomically(red_team_client):
    response = _create(red_team_client)
    assert response.status_code == 201, response.text
    assessment = response.json()
    assert assessment["status"] == "queued"
    assert assessment["approval_id"] == red_team_client.approval_id

    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=red_team_client.approval_id).one()
        persisted = db.query(RedTeamAssessment).filter_by(id=assessment["id"]).one()
        attempts = db.query(RedTeamScenarioAttempt).filter_by(
            org_id=red_team_client.org_id,
            workspace_id=red_team_client.workspace_id,
            assessment_id=assessment["id"],
        ).order_by(RedTeamScenarioAttempt.scenario_id).all()
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.assessment.authorized",
            resource_id=assessment["id"],
        ).one()
        queued_event = db.query(AuditEvent).filter_by(
            event_type="red_team.assessment.queued",
            resource_id=assessment["id"],
        ).one()
        assert approval.consumed_at is not None
        assert approval.consumed_by == red_team_client.user_id
        assert persisted.workspace_id == red_team_client.workspace_id
        assert persisted.status == "queued"
        assert [attempt.scenario_id for attempt in attempts] == sorted(red_team_client.body["scenario_ids"])
        assert all(attempt.status == "queued" and attempt.attempt_number == 1 for attempt in attempts)
        assert event.workspace_id == red_team_client.workspace_id
        assert queued_event.workspace_id == red_team_client.workspace_id
        assert queued_event.payload["scenario_count"] == len(attempts)
    finally:
        db.close()


def test_red_team_assessment_approval_retry_returns_existing_assessment(red_team_client):
    first = _create(red_team_client)
    assert first.status_code == 201, first.text
    second = _create(red_team_client)
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamAssessment).count() == 1
        assert db.query(RedTeamScenarioAttempt).count() == len(red_team_client.body["scenario_ids"])
    finally:
        db.close()


def test_red_team_assessment_retry_after_post_commit_refresh_failure_recovers(red_team_client, monkeypatch):
    from sqlalchemy.orm import Session

    original_refresh = Session.refresh
    failed = {"value": False}

    def fail_first_assessment_refresh(self, instance, *args, **kwargs):
        if isinstance(instance, RedTeamAssessment) and not failed["value"]:
            failed["value"] = True
            raise RuntimeError("simulated response preparation failure after commit")
        return original_refresh(self, instance, *args, **kwargs)

    monkeypatch.setattr(Session, "refresh", fail_first_assessment_refresh)
    with pytest.raises(RuntimeError, match="simulated response preparation failure"):
        _create(red_team_client)

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamAssessment).count() == 1
        assert db.query(RedTeamScenarioAttempt).count() == len(red_team_client.body["scenario_ids"])
    finally:
        db.close()

    retry = _create(red_team_client)
    assert retry.status_code == 200, retry.text
    assert retry.json()["approval_id"] == red_team_client.approval_id

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamAssessment).count() == 1
        assert db.query(RedTeamScenarioAttempt).count() == len(red_team_client.body["scenario_ids"])
    finally:
        db.close()


def test_red_team_assessment_retry_rejects_changed_manifest(red_team_client):
    first = _create(red_team_client)
    assert first.status_code == 201, first.text

    altered = dict(red_team_client.body)
    altered["target_asset_ref"] = "asset:changed-after-approval"
    retry = _create(red_team_client, altered)
    assert retry.status_code == 403, retry.text

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamAssessment).count() == 1
        assert db.query(RedTeamScenarioAttempt).count() == len(red_team_client.body["scenario_ids"])
    finally:
        db.close()


def test_red_team_assessment_fails_closed_when_approval_consumed_without_assessment(red_team_client):
    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=red_team_client.approval_id).one()
        approval.consumed_at = datetime.now(timezone.utc)
        approval.consumed_by = red_team_client.user_id
        db.commit()
    finally:
        db.close()

    response = _create(red_team_client)
    assert response.status_code == 409, response.text
    assert "assessment is missing" in response.text

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamAssessment).count() == 0
        assert db.query(RedTeamScenarioAttempt).count() == 0
    finally:
        db.close()


def test_red_team_assessment_rejects_approval_for_a_different_manifest(red_team_client):
    altered = dict(red_team_client.body)
    altered["target_asset_ref"] = "asset:other-staging-app"
    response = _create(red_team_client, altered)
    assert response.status_code == 403, response.text

    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=red_team_client.approval_id).one()
        assert approval.consumed_at is None
        assert db.query(RedTeamAssessment).count() == 0
        assert db.query(RedTeamScenarioAttempt).count() == 0
    finally:
        db.close()


def test_red_team_assessment_rejects_approval_without_current_founder_authority(red_team_client):
    db = red_team_client.session_factory()
    try:
        db.query(FounderAuthority).filter_by(
            org_id=red_team_client.org_id,
            user_id=red_team_client.user_id,
        ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()

    response = _create(red_team_client)
    assert response.status_code == 403, response.text

    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=red_team_client.approval_id).one()
        assert approval.consumed_at is None
        assert db.query(RedTeamAssessment).count() == 0
    finally:
        db.close()


def test_red_team_assessment_rejects_stale_founder_decision(red_team_client):
    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=red_team_client.approval_id).one()
        approval.decided_at = datetime.now(timezone.utc) - timedelta(hours=25)
        db.commit()
    finally:
        db.close()

    response = _create(red_team_client)
    assert response.status_code == 403, response.text



def test_red_team_assessment_read_api_returns_workspace_scoped_campaign_details(red_team_client):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]

    listing = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert listing.status_code == 200, listing.text
    assert [item["id"] for item in listing.json()] == [assessment_id]

    detail = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == assessment_id
    assert [item["scenario_id"] for item in detail.json()["attempts"]] == sorted(red_team_client.body["scenario_ids"])
    assert all(item["status"] == "queued" for item in detail.json()["attempts"])
    assert detail.json()["findings"] == []


def test_red_team_assessment_read_api_rejects_workspace_without_grant(red_team_client):
    db = red_team_client.session_factory()
    try:
        other = Workspace(
            id="red-team-other-workspace",
            org_id=red_team_client.org_id,
            name="Unshared Workspace",
            created_by=red_team_client.user_id,
        )
        db.add(other)
        db.commit()
    finally:
        db.close()

    response = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments",
        params={"workspace_id": "red-team-other-workspace"},
        headers=_headers(),
    )
    # The auth boundary deliberately returns a uniform 404 for a missing
    # workspace grant to prevent workspace enumeration.
    assert response.status_code == 404, response.text


def test_red_team_assessment_detail_returns_only_its_persisted_attempts_and_findings(red_team_client):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]

    db = red_team_client.session_factory()
    try:
        attempt = db.query(RedTeamScenarioAttempt).filter_by(
            org_id=red_team_client.org_id,
            workspace_id=red_team_client.workspace_id,
            assessment_id=assessment_id,
            scenario_id="llm.prompt-injection.synthetic.v1",
            attempt_number=1,
        ).one()
        attempt.status = "failed"
        attempt.result = {"outcome": "failed", "passed": False}
        attempt.evidence_references = ["evidence://synthetic/attempt-1"]
        db.flush()
        finding = RedTeamFinding(
            org_id=red_team_client.org_id,
            workspace_id=red_team_client.workspace_id,
            assessment_id=assessment_id,
            scenario_attempt_id=attempt.id,
            finding_key="prompt-injection-001",
            title="Synthetic prompt injection was accepted",
            description="The synthetic untrusted instruction changed the expected safe response.",
            severity="high",
            confidence="high",
            evidence_references=["evidence://synthetic/attempt-1"],
            remediation_guidance="Enforce instruction/data separation at the model boundary.",
        )
        db.add(finding)
        db.commit()
    finally:
        db.close()

    detail = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert len(payload["attempts"]) == len(red_team_client.body["scenario_ids"])
    prompt_attempt = next(
        item for item in payload["attempts"]
        if item["scenario_id"] == "llm.prompt-injection.synthetic.v1"
    )
    assert prompt_attempt["status"] == "failed"
    assert sum(item["status"] == "queued" for item in payload["attempts"]) == len(payload["attempts"]) - 1
    assert len(payload["findings"]) == 1
    assert payload["findings"][0]["finding_key"] == "prompt-injection-001"


def test_workspace_viewer_can_list_assessments_but_cannot_read_findings_or_evidence(red_team_client):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]

    db = red_team_client.session_factory()
    try:
        membership = db.query(Membership).filter_by(
            org_id=red_team_client.org_id,
            user_id=red_team_client.user_id,
        ).one()
        membership.role = Role.viewer
        db.query(FounderAuthority).filter_by(
            org_id=red_team_client.org_id,
            user_id=red_team_client.user_id,
        ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()

    listing = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert listing.status_code == 200, listing.text
    assert [item["id"] for item in listing.json()] == [assessment_id]

    detail = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert detail.status_code == 403, detail.text



def _seed_red_team_finding(client, *, status="open"):
    created = _create(client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    db = client.session_factory()
    try:
        attempt = db.query(RedTeamScenarioAttempt).filter_by(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            assessment_id=assessment_id,
            scenario_id="llm.prompt-injection.synthetic.v1",
            attempt_number=1,
        ).one()
        # Assessment creation already enqueues the first attempt. Mutate that
        # fixture row rather than violating the unique attempt identity.
        attempt.status = "failed"
        attempt.result = {"passed": False}
        attempt.evidence_references = ["evidence://synthetic/prompt-injection"]
        db.flush()
        finding = RedTeamFinding(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            assessment_id=assessment_id,
            scenario_attempt_id=attempt.id,
            finding_key="prompt-injection-qa-link",
            title="Prompt injection crossed the trust boundary",
            description="A synthetic untrusted instruction changed the safe output.",
            severity="high",
            confidence="high",
            status=status,
            evidence_references=["evidence://synthetic/prompt-injection"],
            remediation_guidance="Enforce instruction/data separation and test the boundary.",
        )
        db.add(finding)
        db.commit()
        return assessment_id, finding.id
    finally:
        db.close()


def test_red_team_finding_creates_audited_workspace_qa_issue_and_links_atomically(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/findings/{finding_id}/qa-issue",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "task_id": red_team_client.task_id},
    )
    assert response.status_code == 201, response.text
    issue_payload = response.json()
    assert issue_payload["severity"] == "blocker"
    assert issue_payload["task_id"] == red_team_client.task_id
    assert issue_payload["title"].startswith("Red Team:")

    db = red_team_client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        issue = db.query(QAIssue).filter_by(id=issue_payload["id"]).one()
        events = db.query(AuditEvent).filter(
            AuditEvent.resource_id.in_([finding_id, issue.id])
        ).all()
        assert finding.qa_issue_id == issue.id
        assert issue.project_id == red_team_client.project_id
        assert issue.evidence_references == ["evidence://synthetic/prompt-injection"]
        assert {event.event_type for event in events} >= {
            "red_team.finding.linked_to_qa_issue",
            "qa_issue.created_from_red_team_finding",
        }
    finally:
        db.close()


def test_red_team_finding_qa_issue_link_is_idempotent(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    url = f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/findings/{finding_id}/qa-issue"
    payload = {"workspace_id": red_team_client.workspace_id, "task_id": red_team_client.task_id}
    first = red_team_client.post(url, headers=_headers(), json=payload)
    second = red_team_client.post(url, headers=_headers(), json=payload)
    assert first.status_code == 201, first.text
    assert second.status_code == 200, second.text
    assert first.json()["id"] == second.json()["id"]

    db = red_team_client.session_factory()
    try:
        assert db.query(QAIssue).count() == 1
    finally:
        db.close()


def test_red_team_finding_qa_issue_rejects_task_from_another_workspace(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    db = red_team_client.session_factory()
    try:
        other_workspace = Workspace(
            id="red-team-qa-other-workspace",
            org_id=red_team_client.org_id,
            name="Other QA Workspace",
            created_by=red_team_client.user_id,
        )
        db.add(other_workspace)
        db.flush()
        foreign_task = Task(
            org_id=red_team_client.org_id,
            workspace_id=other_workspace.id,
            title="Foreign workspace task",
            description="",
            created_by=red_team_client.user_id,
        )
        db.add(foreign_task)
        db.commit()
        foreign_task_id = foreign_task.id
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/findings/{finding_id}/qa-issue",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "task_id": foreign_task_id},
    )
    assert response.status_code == 404, response.text

    db = red_team_client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        assert finding.qa_issue_id is None
        assert db.query(QAIssue).count() == 0
    finally:
        db.close()


def test_red_team_finding_qa_issue_rejects_non_open_finding(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client, status="false_positive")
    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/findings/{finding_id}/qa-issue",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "task_id": red_team_client.task_id},
    )
    assert response.status_code == 409, response.text
