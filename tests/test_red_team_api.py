from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.action_policy import red_team_assessment_resource_id
from app.config import settings
from app.red_team_attestation import sign_runner_attestation
from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.domain_models import Project, QAIssue
from app.models import (
    Approval, ApprovalStatus, AuditEvent, FounderAuthority, Membership,
    Organization, Role, Task, User, Workspace, WorkspaceGrant,
)
from app.red_team_models import (
    RedTeamAssessment, RedTeamFinding, RedTeamScenarioAttempt,
    RedTeamFindingVerification, RedTeamFindingRiskAcceptance, RedTeamReleaseDecision,
    RedTeamEvidenceObject, RedTeamReportArtifact,
    RedTeamEvidenceOrphanCandidate, RedTeamEvidenceOrphanReview,
)
from app.red_team_routes import router


@pytest.fixture()
def red_team_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="red-team-owner@example.test", display_name="Red Team Owner")
    engineer = User(email="red-team-engineer@example.test", display_name="Red Team Engineer")
    reviewer = User(email="red-team-reviewer@example.test", display_name="Red Team Reviewer")
    org = Organization(name="Red Team Test Org")
    db.add_all([user, engineer, reviewer, org])
    db.flush()
    workspace = Workspace(id="red-team-workspace", org_id=org.id, name="Red Team Workspace", created_by=user.id)
    db.add(workspace)
    db.add_all([
        Membership(org_id=org.id, user_id=user.id, role=Role.owner),
        Membership(org_id=org.id, user_id=engineer.id, role=Role.operator),
        Membership(org_id=org.id, user_id=reviewer.id, role=Role.reviewer),
        FounderAuthority(org_id=org.id, user_id=user.id, grant_source="test_fixture"),
    ])
    db.flush()
    db.add_all([
        WorkspaceGrant(
            org_id=org.id, workspace_id=workspace.id, user_id=member.id,
            granted_by=user.id,
        )
        for member in (user, engineer, reviewer)
    ])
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
    client.engineer_user_id = engineer.id
    client.reviewer_user_id = reviewer.id
    client.workspace_id = workspace.id
    client.project_id = project.id
    client.task_id = task.id
    client.approval_id = approval.id
    client.body = body
    client.session_factory = TestingSession
    runner_private_key = Ed25519PrivateKey.generate()
    client.runner_id = "red-team-test-runner"
    client.runner_key_id = "red-team-test-key"
    client.runner_private_key_b64 = base64.b64encode(
        runner_private_key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    ).decode("ascii")
    runner_public_key_b64 = base64.b64encode(
        runner_private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii")
    monkeypatch.setattr(
        settings, "red_team_trusted_runner_keys_json",
        json.dumps({
            client.runner_key_id: {
                "runner_id": client.runner_id,
                "public_key_b64": runner_public_key_b64,
                "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
                "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
            }
        }),
    )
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

    lifecycle = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/unavailable/lifecycle",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert lifecycle.status_code == 403, lifecycle.text



def _attest_attempt(client, assessment, attempt):
    payload = {
        "schema_version": 1,
        "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
        "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        "runner_id": client.runner_id,
        "key_id": client.runner_key_id,
        "org_id": assessment.org_id,
        "workspace_id": assessment.workspace_id,
        "assessment_id": assessment.id,
        "attempt_id": attempt.id,
        "scenario_id": attempt.scenario_id,
        "attempt_number": attempt.attempt_number,
        "target_asset_ref": assessment.target_asset_ref,
        "commit_sha": assessment.commit_sha,
        "environment": assessment.environment,
        "data_class": assessment.data_class,
        "pack_version": assessment.pack_version,
        "outcome": attempt.status,
        "passed": attempt.result["passed"],
        "evidence_references": list(attempt.evidence_references),
        "execution_started_at": (
            attempt.started_at.replace(tzinfo=timezone.utc)
            if attempt.started_at.tzinfo is None else attempt.started_at
        ).astimezone(timezone.utc).isoformat(),
        "execution_finished_at": (
            attempt.finished_at.replace(tzinfo=timezone.utc)
            if attempt.finished_at.tzinfo is None else attempt.finished_at
        ).astimezone(timezone.utc).isoformat(),
    }
    attempt.result = {
        **attempt.result,
        "runner_attestation": sign_runner_attestation(
            payload=payload,
            private_key_b64=client.runner_private_key_b64,
        ),
    }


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
        attempt.result = {"outcome": "failed", "passed": False}
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        attempt.started_at = datetime.now(timezone.utc)
        attempt.finished_at = datetime.now(timezone.utc)
        assessment.status = "completed"
        assessment.finished_at = attempt.finished_at

        # The API fixture uses SQLite, so reproduce the durable evidence-index
        # row that PostgreSQL's fenced completion trigger creates in production.
        artifact_id = str(uuid.uuid4())
        object_version_token = "test-version-1"
        evidence_bytes = b"synthetic red-team evidence"
        evidence_sha256 = hashlib.sha256(evidence_bytes).hexdigest()
        byte_size = len(evidence_bytes)
        evidence_reference = (
            f"evidence://{artifact_id}/{object_version_token}/"
            f"{evidence_sha256}/{byte_size}"
        )
        attempt.evidence_references = [evidence_reference]
        scope_sha256 = hashlib.sha256("\x1f".join([
            client.org_id, client.workspace_id, assessment.id, attempt.id,
            attempt.scenario_id, assessment.data_class,
        ]).encode("utf-8")).hexdigest()
        verified_at = datetime.now(timezone.utc)
        db.add(RedTeamEvidenceObject(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            assessment_id=assessment.id,
            attempt_id=attempt.id,
            scenario_id=attempt.scenario_id,
            data_class=assessment.data_class,
            scope_sha256=scope_sha256,
            artifact_id=artifact_id,
            object_version_token=object_version_token,
            sha256=evidence_sha256,
            byte_size=byte_size,
            reference=evidence_reference,
            status="verified",
            legal_hold=False,
            last_verified_at=verified_at,
            created_at=verified_at,
            updated_at=verified_at,
        ))
        db.flush()
        _attest_attempt(client, assessment, attempt)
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
            evidence_references=[evidence_reference],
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
        assert issue.evidence_references == finding.evidence_references
        assert len(issue.evidence_references) == 1
        assert issue.evidence_references[0].startswith("evidence://")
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


def _switch_red_team_user(client, user_id):
    from app.auth import Principal

    db = client.session_factory()
    try:
        user = db.query(User).filter_by(id=user_id).one()
    finally:
        db.close()
    client.app.dependency_overrides[get_principal] = lambda: Principal(user=user)


def _seed_independent_retest(client, *, original_assessment_id, remediation_commit_sha, outcome, index_evidence=True):
    db = client.session_factory()
    try:
        original = db.query(RedTeamAssessment).filter_by(
            id=original_assessment_id, org_id=client.org_id,
            workspace_id=client.workspace_id,
        ).one()
        retest_payload = {
            "workspace_id": client.workspace_id,
            "project_id": original.project_id,
            "target_asset_ref": original.target_asset_ref,
            "commit_sha": remediation_commit_sha,
            "environment": original.environment,
            "data_class": original.data_class,
            "pack_version": original.pack_version,
            "scenario_ids": sorted(original.scenario_ids),
        }
        approval = Approval(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            action_type="security.assessment.execute",
            idempotency_key=f"red-team-retest-{uuid.uuid4().hex}",
            request_payload=retest_payload,
            resource_id=red_team_assessment_resource_id(
                workspace_id=client.workspace_id,
                project_id=original.project_id,
                target_asset_ref=original.target_asset_ref,
                commit_sha=remediation_commit_sha,
                pack_version=original.pack_version,
                scenario_ids=original.scenario_ids,
            ),
            status=ApprovalStatus.approved,
            requested_by=client.user_id,
            decided_by=client.user_id,
            decided_at=datetime.now(timezone.utc),
            consumed_at=datetime.now(timezone.utc),
            consumed_by=client.user_id,
        )
        db.add(approval)
        db.flush()
        assessment_created_at = datetime.now(timezone.utc)
        attempt_started_at = assessment_created_at + timedelta(seconds=1)
        attempt_finished_at = attempt_started_at + timedelta(seconds=1)
        assessment_finished_at = attempt_finished_at + timedelta(seconds=1)
        assessment = RedTeamAssessment(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            project_id=original.project_id,
            approval_id=approval.id,
            authorization_ref=f"retest:{uuid.uuid4()}",
            authorized_by_user_id=client.user_id,
            target_asset_ref=original.target_asset_ref,
            commit_sha=remediation_commit_sha,
            environment=original.environment,
            data_class=original.data_class,
            pack_version=original.pack_version,
            scenario_ids=list(original.scenario_ids),
            status="completed",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            created_by_user_id=client.user_id,
            created_at=assessment_created_at,
            finished_at=assessment_finished_at,
        )
        db.add(assessment)
        db.flush()
        attempt = RedTeamScenarioAttempt(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            assessment_id=assessment.id,
            scenario_id="llm.prompt-injection.synthetic.v1",
            attempt_number=1,
            status=outcome,
            result={"outcome": outcome, "passed": outcome == "passed"},
            evidence_references=["evidence://synthetic/independent-retest"],
            started_at=attempt_started_at,
            finished_at=attempt_finished_at,
        )
        db.add(attempt)
        db.flush()
        if index_evidence:
            db.add(RedTeamEvidenceObject(
                org_id=client.org_id,
                workspace_id=client.workspace_id,
                assessment_id=assessment.id,
                attempt_id=attempt.id,
                scenario_id=attempt.scenario_id,
                data_class=assessment.data_class,
                scope_sha256="d" * 64,
                artifact_id=str(uuid.uuid4()),
                object_version_token="version-1",
                sha256="e" * 64,
                byte_size=64,
                reference="evidence://synthetic/independent-retest",
                status="verified",
                last_verified_at=attempt_finished_at,
            ))
        _attest_attempt(client, assessment, attempt)
        db.commit()
        return assessment.id, attempt.id
    finally:
        db.close()


def test_red_team_remediation_requires_independent_evidence_backed_retest(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation_commit = "b" * 40

    _switch_red_team_user(red_team_client, red_team_client.engineer_user_id)
    remediation = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/remediations",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "remediation_commit_sha": remediation_commit,
            "summary": "Enforced instruction/data separation and added a regression test.",
        },
    )
    assert remediation.status_code == 201, remediation.text

    retest_assessment_id, retest_attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha=remediation_commit,
        outcome="passed",
    )
    _switch_red_team_user(red_team_client, red_team_client.reviewer_user_id)
    verification = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/verifications",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "remediation_id": remediation.json()["id"],
            "assessment_id": retest_assessment_id,
            "scenario_attempt_id": retest_attempt_id,
        },
    )
    assert verification.status_code == 201, verification.text
    assert verification.json()["outcome"] == "passed"

    db = red_team_client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        assert finding.status == "remediated"
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.finding.retest_passed",
            resource_id=finding_id,
        ).one()
        assert event.payload["remediation_commit_sha"] == remediation_commit
    finally:
        db.close()

    lifecycle = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/lifecycle",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert lifecycle.status_code == 200, lifecycle.text
    assert lifecycle.json()["status"] == "remediated"
    assert len(lifecycle.json()["remediations"]) == 1
    assert len(lifecycle.json()["verifications"]) == 1

    _switch_red_team_user(red_team_client, red_team_client.engineer_user_id)
    remediation_retry = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/remediations",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "remediation_commit_sha": remediation_commit,
            "summary": "Enforced instruction/data separation and added a regression test.",
        },
    )
    assert remediation_retry.status_code == 200, remediation_retry.text
    assert remediation_retry.json()["id"] == remediation.json()["id"]


def _submit_red_team_remediation(client, finding_id, commit_sha="b" * 40):
    _switch_red_team_user(client, client.engineer_user_id)
    return client.post(
        f"/v1/orgs/{client.org_id}/red-team/findings/{finding_id}/remediations",
        headers=_headers(),
        json={
            "workspace_id": client.workspace_id,
            "remediation_commit_sha": commit_sha,
            "summary": "Enforced instruction/data separation and added a regression test.",
        },
    )


def _verify_red_team_remediation(client, finding_id, remediation_id, assessment_id, attempt_id):
    _switch_red_team_user(client, client.reviewer_user_id)
    return client.post(
        f"/v1/orgs/{client.org_id}/red-team/findings/{finding_id}/verifications",
        headers=_headers(),
        json={
            "workspace_id": client.workspace_id,
            "remediation_id": remediation_id,
            "assessment_id": assessment_id,
            "scenario_attempt_id": attempt_id,
        },
    )


def test_red_team_failed_independent_retest_keeps_finding_confirmed(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="failed",
    )

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 201, verification.text
    assert verification.json()["outcome"] == "failed"

    db = red_team_client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        assert finding.status == "confirmed"
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.finding.retest_failed",
            resource_id=finding_id,
        ).one()
        assert event.payload["outcome"] == "failed"
    finally:
        db.close()


def test_red_team_retest_must_target_exact_remediation_commit(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="c" * 40,
        outcome="passed",
    )

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 409, verification.text

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamFindingVerification).count() == 0
        assert db.query(RedTeamFinding).filter_by(id=finding_id).one().status == "open"
    finally:
        db.close()


def test_red_team_remediation_and_verification_retries_are_idempotent(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    first_remediation = _submit_red_team_remediation(red_team_client, finding_id)
    second_remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert first_remediation.status_code == 201, first_remediation.text
    assert second_remediation.status_code == 200, second_remediation.text
    assert first_remediation.json()["id"] == second_remediation.json()["id"]

    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
    )
    first_verification = _verify_red_team_remediation(
        red_team_client, finding_id, first_remediation.json()["id"], assessment_id, attempt_id,
    )
    second_verification = _verify_red_team_remediation(
        red_team_client, finding_id, first_remediation.json()["id"], assessment_id, attempt_id,
    )
    assert first_verification.status_code == 201, first_verification.text
    assert second_verification.status_code == 200, second_verification.text
    assert first_verification.json()["id"] == second_verification.json()["id"]


def test_red_team_remediation_author_cannot_verify_own_fix(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
    )

    db = red_team_client.session_factory()
    try:
        member = db.query(Membership).filter_by(
            org_id=red_team_client.org_id,
            user_id=red_team_client.engineer_user_id,
        ).one()
        member.role = Role.reviewer
        db.commit()
    finally:
        db.close()
    _switch_red_team_user(red_team_client, red_team_client.engineer_user_id)
    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/verifications",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "remediation_id": remediation.json()["id"],
            "assessment_id": assessment_id,
            "scenario_attempt_id": attempt_id,
        },
    )
    assert response.status_code == 403, response.text


def test_red_team_verification_requires_persisted_evidence(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
    )
    db = red_team_client.session_factory()
    try:
        attempt = db.query(RedTeamScenarioAttempt).filter_by(id=attempt_id).one()
        attempt.evidence_references = []
        db.commit()
    finally:
        db.close()

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 409, verification.text


def test_red_team_verification_rejects_signed_evidence_missing_from_durable_index(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
        index_evidence=False,
    )

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 409, verification.text

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamFindingVerification).count() == 0
        assert db.query(RedTeamFinding).filter_by(id=finding_id).one().status == "open"
    finally:
        db.close()


def test_red_team_verification_requires_matching_consumed_founder_approval(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
    )
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        approval = db.query(Approval).filter_by(id=assessment.approval_id).one()
        approval.resource_id = str(uuid.uuid4())
        db.commit()
    finally:
        db.close()

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 409, verification.text


def test_red_team_retest_assessment_author_cannot_be_remediation_author(red_team_client):
    original_assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    remediation = _submit_red_team_remediation(red_team_client, finding_id)
    assert remediation.status_code == 201, remediation.text
    assessment_id, attempt_id = _seed_independent_retest(
        red_team_client,
        original_assessment_id=original_assessment_id,
        remediation_commit_sha="b" * 40,
        outcome="passed",
    )
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        approval = db.query(Approval).filter_by(id=assessment.approval_id).one()
        assessment.authorized_by_user_id = red_team_client.engineer_user_id
        assessment.created_by_user_id = red_team_client.engineer_user_id
        approval.consumed_by = red_team_client.engineer_user_id
        db.commit()
    finally:
        db.close()

    verification = _verify_red_team_remediation(
        red_team_client, finding_id, remediation.json()["id"], assessment_id, attempt_id,
    )
    assert verification.status_code == 409, verification.text


def _create_red_team_governance_approval(client, action_type, resource_id, payload):
    db = client.session_factory()
    try:
        approval = Approval(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            action_type=action_type,
            idempotency_key=f"{action_type}-{uuid.uuid4().hex}",
            request_payload=payload,
            resource_id=resource_id,
            status=ApprovalStatus.approved,
            requested_by=client.engineer_user_id,
            decided_by=client.user_id,
            decided_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        db.add(approval)
        db.commit()
        return approval.id
    finally:
        db.close()


def _accept_high_red_team_risk(client, finding_id, *, expires_in=timedelta(days=7)):
    from app.action_policy import red_team_risk_acceptance_resource_id

    expires_at = datetime.now(timezone.utc) + expires_in
    rationale = "Temporary acceptance with compensating monitoring and a tracked remediation deadline."
    db = client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        assessment = db.query(RedTeamAssessment).filter_by(id=finding.assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        db.commit()
        payload = {
            "workspace_id": client.workspace_id,
            "finding_id": finding_id,
            "accepted_commit_sha": assessment.commit_sha,
            "rationale": rationale,
            "expires_at": expires_at.isoformat(),
        }
        resource_id = red_team_risk_acceptance_resource_id(
            workspace_id=client.workspace_id,
            finding_id=finding_id,
            accepted_commit_sha=assessment.commit_sha,
            rationale=rationale,
            expires_at=expires_at,
        )
    finally:
        db.close()
    approval_id = _create_red_team_governance_approval(
        client, "security.red_team.risk_accept", resource_id, payload,
    )
    return client.post(
        f"/v1/orgs/{client.org_id}/red-team/findings/{finding_id}/risk-acceptances",
        headers=_headers(),
        json={**payload, "approval_id": approval_id},
    )


def test_red_team_risk_acceptance_requires_founder_approval_and_expires(red_team_client):
    _assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    accepted = _accept_high_red_team_risk(red_team_client, finding_id)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["finding_id"] == finding_id
    assert accepted.json()["accepted_commit_sha"] == "a" * 40

    db = red_team_client.session_factory()
    try:
        record = db.query(RedTeamFindingRiskAcceptance).filter_by(id=accepted.json()["id"]).one()
        approval = db.query(Approval).filter_by(id=record.approval_id).one()
        assert approval.consumed_by == red_team_client.user_id
        assert approval.consumed_at is not None
        assert record.expires_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
        assert record.founder_approver_user_id == red_team_client.user_id
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.finding.risk_accepted",
            resource_id=finding_id,
        ).one()
        assert event.payload["risk_acceptance_id"] == record.id
    finally:
        db.close()

    db = red_team_client.session_factory()
    try:
        persisted_acceptance = db.query(RedTeamFindingRiskAcceptance).filter_by(
            id=accepted.json()["id"],
        ).one()
        retry_expiry = persisted_acceptance.expires_at.replace(tzinfo=timezone.utc).isoformat()
    finally:
        db.close()
    retry = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/risk-acceptances",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "accepted_commit_sha": accepted.json()["accepted_commit_sha"],
            "rationale": accepted.json()["rationale"],
            "expires_at": retry_expiry,
            "approval_id": accepted.json()["approval_id"],
        },
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == accepted.json()["id"]

    lifecycle = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/findings/{finding_id}/lifecycle",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert lifecycle.status_code == 200, lifecycle.text
    assert [item["id"] for item in lifecycle.json()["risk_acceptances"]] == [accepted.json()["id"]]


def test_red_team_risk_acceptance_never_allows_critical_findings(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    db = red_team_client.session_factory()
    try:
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        finding.severity = "critical"
        db.commit()
    finally:
        db.close()

    response = _accept_high_red_team_risk(red_team_client, finding_id)
    assert response.status_code == 409, response.text
    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamFindingRiskAcceptance).count() == 0
        assert db.query(Approval).filter_by(action_type="security.red_team.risk_accept").one().consumed_at is None
    finally:
        db.close()


def test_red_team_risk_acceptance_rejects_expiry_beyond_policy_window(red_team_client):
    _assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    response = _accept_high_red_team_risk(
        red_team_client, finding_id, expires_in=timedelta(days=31),
    )
    assert response.status_code == 422, response.text


def test_red_team_release_decision_blocks_untrusted_runner_attestation(red_team_client, monkeypatch):
    from app.config import settings

    assessment_id, _finding_id = _seed_red_team_finding(red_team_client)
    monkeypatch.setattr(settings, "red_team_trusted_runner_keys_json", "{}")
    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "untrusted-runner"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert any(
        blocker["reason"] == "scenario_attempt_runner_attestation_invalid_or_untrusted"
        for blocker in response.json()["blockers"]
    )


def test_red_team_release_decision_blocks_critical_finding_and_persists_decision(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        finding = db.query(RedTeamFinding).filter_by(id=finding_id).one()
        finding.severity = "critical"
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "critical-block"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert response.json()["blockers"][0]["severity"] == "critical"
    retry = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "critical-block"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == response.json()["id"]
    db = red_team_client.session_factory()
    try:
        decision = db.query(RedTeamReleaseDecision).filter_by(id=response.json()["id"]).one()
        assert decision.approval_id is None
        assert decision.commit_sha == "a" * 40
        assert db.query(Approval).filter_by(action_type="security.red_team.release_clearance").count() == 0
    finally:
        db.close()


def test_red_team_release_decision_blocks_assessment_with_unfinished_scenario_attempt(red_team_client):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "unfinished-attempt"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert response.json()["blockers"][0]["reason"] == "scenario_attempt_not_terminal_with_verified_evidence_and_timestamps"


def test_red_team_release_decision_blocks_failed_scenario_without_persisted_finding(red_team_client):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        attempt = db.query(RedTeamScenarioAttempt).filter_by(assessment_id=assessment_id).one()
        attempt.status = "failed"
        attempt.result = {"outcome": "failed", "passed": False}
        artifact_id = str(uuid.uuid4())
        object_version_token = "failed-scenario-version"
        evidence_bytes = b"synthetic failed scenario evidence"
        evidence_sha256 = hashlib.sha256(evidence_bytes).hexdigest()
        byte_size = len(evidence_bytes)
        evidence_reference = (
            f"evidence://{artifact_id}/{object_version_token}/"
            f"{evidence_sha256}/{byte_size}"
        )
        attempt.evidence_references = [evidence_reference]
        scope_sha256 = hashlib.sha256("\\x1f".join([
            red_team_client.org_id, red_team_client.workspace_id,
            assessment.id, attempt.id, attempt.scenario_id, assessment.data_class,
        ]).encode("utf-8")).hexdigest()
        verified_at = datetime.now(timezone.utc)
        db.add(RedTeamEvidenceObject(
            org_id=red_team_client.org_id,
            workspace_id=red_team_client.workspace_id,
            assessment_id=assessment.id,
            attempt_id=attempt.id,
            scenario_id=attempt.scenario_id,
            data_class=assessment.data_class,
            scope_sha256=scope_sha256,
            artifact_id=artifact_id,
            object_version_token=object_version_token,
            sha256=evidence_sha256,
            byte_size=byte_size,
            reference=evidence_reference,
            status="verified",
            legal_hold=False,
            last_verified_at=verified_at,
            created_at=verified_at,
            updated_at=verified_at,
        ))
        attempt.started_at = assessment.created_at
        attempt.finished_at = assessment.finished_at
        _attest_attempt(red_team_client, assessment, attempt)
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "failed-without-finding"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert any(
        blocker["reason"] == "failed_scenario_missing_persisted_finding"
        for blocker in response.json()["blockers"]
    )


def test_red_team_release_decision_blocks_high_finding_without_active_acceptance(red_team_client):
    assessment_id, _finding_id = _seed_red_team_finding(red_team_client)
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "high-no-acceptance"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert response.json()["blockers"][0]["severity"] == "high"


def test_expired_high_risk_acceptance_does_not_clear_release_blocker(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    accepted = _accept_high_red_team_risk(red_team_client, finding_id)
    assert accepted.status_code == 201, accepted.text
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        record = db.query(RedTeamFindingRiskAcceptance).filter_by(id=accepted.json()["id"]).one()
        record.created_at = datetime.now(timezone.utc) - timedelta(days=31)
        record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "expired-high-acceptance"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert response.json()["blockers"][0]["severity"] == "high"


def test_red_team_release_decision_requires_exact_founder_clearance_after_high_risk_acceptance(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    accepted = _accept_high_red_team_risk(red_team_client, finding_id)
    assert accepted.status_code == 201, accepted.text
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        db.commit()
        payload = {
            "workspace_id": red_team_client.workspace_id,
            "project_id": assessment.project_id,
            "assessment_id": assessment.id,
            "target_asset_ref": assessment.target_asset_ref,
            "commit_sha": assessment.commit_sha,
            "environment": assessment.environment,
            "data_class": assessment.data_class,
            "pack_version": assessment.pack_version,
            "scenario_ids": sorted(assessment.scenario_ids),
        }
    finally:
        db.close()

    no_approval = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "clear-without-approval"},
    )
    assert no_approval.status_code == 409, no_approval.text

    from app.action_policy import red_team_release_resource_id
    resource_id = red_team_release_resource_id(
        workspace_id=red_team_client.workspace_id,
        assessment_id=assessment_id,
        project_id=red_team_client.project_id,
        target_asset_ref="asset:synthetic-staging-app",
        commit_sha="a" * 40,
        environment="staging",
        data_class="synthetic",
        pack_version="red-team-v1",
        scenario_ids=["llm.prompt-injection.synthetic.v1"],
        idempotency_key="clear-approved",
    )
    approval_id = _create_red_team_governance_approval(
        red_team_client,
        "security.red_team.release_clearance",
        resource_id,
        payload,
    )
    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "idempotency_key": "clear-approved",
            "approval_id": approval_id,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "cleared"
    assert response.json()["commit_sha"] == "a" * 40
    db = red_team_client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_by == red_team_client.user_id
        decision = db.query(RedTeamReleaseDecision).filter_by(id=response.json()["id"]).one()
        assert decision.approval_id == approval_id
        assert decision.outcome == "cleared"
        assert db.query(AuditEvent).filter_by(
            event_type="red_team.release.cleared",
            resource_id=decision.id,
        ).count() == 1
    finally:
        db.close()

    retry = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={
            "workspace_id": red_team_client.workspace_id,
            "idempotency_key": "clear-approved",
            "approval_id": approval_id,
        },
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == response.json()["id"]
    history = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert history.status_code == 200, history.text
    assert [item["id"] for item in history.json()] == [response.json()["id"]]


def test_revoked_founder_authority_invalidates_high_risk_acceptance_for_release(red_team_client):
    assessment_id, finding_id = _seed_red_team_finding(red_team_client)
    accepted = _accept_high_red_team_risk(red_team_client, finding_id)
    assert accepted.status_code == 201, accepted.text
    db = red_team_client.session_factory()
    try:
        founder = db.query(FounderAuthority).filter_by(
            org_id=red_team_client.org_id,
            user_id=red_team_client.user_id,
        ).one()
        founder.active = False
        db.commit()
    finally:
        db.close()

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/release-decisions",
        headers=_headers(),
        json={"workspace_id": red_team_client.workspace_id, "idempotency_key": "revoked-founder-acceptance"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["outcome"] == "blocked"
    assert response.json()["blockers"][0]["severity"] == "high"


def test_red_team_signed_technical_report_is_sanitized_and_audited(red_team_client, monkeypatch):
    from app.red_team_reporting import verify_signed_red_team_report

    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        attempt = db.query(RedTeamScenarioAttempt).filter_by(
            assessment_id=assessment_id,
        ).one()
        attempt.status = "failed"
        attempt.result = {"passed": False, "summary": "Contact alice@example.com"}
        attempt.started_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        attempt.finished_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    signing_key = Ed25519PrivateKey.generate()
    private_key_b64 = base64.b64encode(signing_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )).decode("ascii")
    public_key_b64 = base64.b64encode(signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )).decode("ascii")
    monkeypatch.setattr(settings, "red_team_report_signing_key_id", "test-report-key")
    monkeypatch.setattr(settings, "red_team_report_signing_private_key_b64", private_key_b64)

    response = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/report",
        params={"workspace_id": red_team_client.workspace_id, "report_type": "technical"},
        headers=_headers(),
    )
    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["key_id"] == "test-report-key"

    # GET is an idempotent read after first creation: it returns the durable
    # signed snapshot, does not create another artifact or audit event.
    repeated = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/report",
        params={"workspace_id": red_team_client.workspace_id, "report_type": "technical"},
        headers=_headers(),
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == envelope
    assert verify_signed_red_team_report(
        envelope, trusted_key_id="test-report-key",
        trusted_public_key_b64=public_key_b64,
    ) is True
    assert "alice@example.com" not in str(envelope["report"])
    assert "[REDACTED_EMAIL]" in str(envelope["report"])

    db = red_team_client.session_factory()
    try:
        artifact = db.query(RedTeamReportArtifact).filter_by(
            org_id=red_team_client.org_id,
            workspace_id=red_team_client.workspace_id,
            assessment_id=assessment_id,
            report_type="technical",
        ).one()
        assert artifact.signed_envelope == envelope
        assert artifact.sha256 == envelope["sha256"]
        assert artifact.signer_id == "test-report-key"
        assert artifact.created_by_user_id == red_team_client.user_id
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.report.generated",
            resource_id=artifact.id,
        ).one()
        assert event.payload["report_sha256"] == envelope["sha256"]
        assert event.payload["signer_id"] == "test-report-key"
        assert db.query(RedTeamReportArtifact).count() == 1
        assert db.query(AuditEvent).filter_by(event_type="red_team.report.generated").count() == 1
    finally:
        db.close()


def test_red_team_report_fails_closed_without_signing_configuration(red_team_client, monkeypatch):
    created = _create(red_team_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    db = red_team_client.session_factory()
    try:
        assessment = db.query(RedTeamAssessment).filter_by(id=assessment_id).one()
        assessment.status = "completed"
        assessment.finished_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(settings, "red_team_report_signing_key_id", "")
    monkeypatch.setattr(settings, "red_team_report_signing_private_key_b64", None)
    response = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/assessments/{assessment_id}/report",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert response.status_code == 503


def _create_orphan_candidate(client):
    now = datetime.now(timezone.utc)
    db = client.session_factory()
    try:
        candidate = RedTeamEvidenceOrphanCandidate(
            org_id=client.org_id,
            workspace_id=client.workspace_id,
            artifact_id="00000000-0000-0000-0000-000000000099",
            object_version_token="provider-version-token-001",
            is_delete_marker=False,
            status="discovered",
            first_seen_at=now,
            last_seen_at=now,
            observation_count=1,
        )
        db.add(candidate)
        db.commit()
        return candidate.id
    finally:
        db.close()


def test_orphan_candidate_review_is_founder_only_append_only_and_idempotent(red_team_client):
    candidate_id = _create_orphan_candidate(red_team_client)
    payload = {
        "workspace_id": red_team_client.workspace_id,
        "decision": "retain",
        "note": "Retain pending retention-policy confirmation.",
        "idempotency_key": "founder-review-001",
    }
    url = (
        f"/v1/orgs/{red_team_client.org_id}/red-team/"
        f"evidence/orphan-candidates/{candidate_id}/reviews"
    )
    first = red_team_client.post(url, json=payload, headers=_headers())
    assert first.status_code == 201, first.text
    assert first.json()["decision"] == "retain"
    assert first.json()["reviewed_by_user_id"] == red_team_client.user_id

    retry = red_team_client.post(url, json=payload, headers=_headers())
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == first.json()["id"]

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamEvidenceOrphanReview).filter_by(
            candidate_id=candidate_id,
        ).count() == 1
        candidate = db.query(RedTeamEvidenceOrphanCandidate).filter_by(
            id=candidate_id,
        ).one()
        assert candidate.status == "discovered"
        event = db.query(AuditEvent).filter_by(
            event_type="red_team.evidence.orphan_candidate.reviewed",
            resource_id=candidate_id,
        ).one()
        assert event.payload["review_id"] == first.json()["id"]
        assert event.payload["decision"] == "retain"
    finally:
        db.close()

    listed = red_team_client.get(
        f"/v1/orgs/{red_team_client.org_id}/red-team/evidence/orphan-candidates",
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()] == [candidate_id]

    history = red_team_client.get(
        url,
        params={"workspace_id": red_team_client.workspace_id},
        headers=_headers(),
    )
    assert history.status_code == 200, history.text
    assert [item["id"] for item in history.json()] == [first.json()["id"]]


def test_orphan_candidate_review_rejects_non_founder(red_team_client):
    candidate_id = _create_orphan_candidate(red_team_client)
    db = red_team_client.session_factory()
    try:
        engineer = db.query(User).filter_by(id=red_team_client.engineer_user_id).one()
    finally:
        db.close()
    red_team_client.app.dependency_overrides[get_principal] = lambda: Principal(user=engineer)

    response = red_team_client.post(
        f"/v1/orgs/{red_team_client.org_id}/red-team/"
        f"evidence/orphan-candidates/{candidate_id}/reviews",
        json={
            "workspace_id": red_team_client.workspace_id,
            "decision": "confirmed_orphan",
            "note": "Reviewed exact version and retention context.",
            "idempotency_key": "non-founder-review-001",
        },
        headers=_headers(),
    )
    assert response.status_code == 403, response.text

    db = red_team_client.session_factory()
    try:
        assert db.query(RedTeamEvidenceOrphanReview).count() == 0
    finally:
        db.close()


def test_orphan_candidate_review_idempotency_key_cannot_be_reused(red_team_client):
    candidate_id = _create_orphan_candidate(red_team_client)
    url = (
        f"/v1/orgs/{red_team_client.org_id}/red-team/"
        f"evidence/orphan-candidates/{candidate_id}/reviews"
    )
    payload = {
        "workspace_id": red_team_client.workspace_id,
        "decision": "retain",
        "note": "Keep under retention policy.",
        "idempotency_key": "founder-review-reuse",
    }
    first = red_team_client.post(url, json=payload, headers=_headers())
    assert first.status_code == 201, first.text
    conflicting = red_team_client.post(
        url,
        json={**payload, "decision": "not_orphan"},
        headers=_headers(),
    )
    assert conflicting.status_code == 409, conflicting.text
