import os
import uuid
from datetime import datetime, timezone
os.environ["DATABASE_URL"] = "sqlite:///./test_agency_os.db"
os.environ["DEV_AUTH_ENABLED"] = "true"

from fastapi.testclient import TestClient
from app.main import app
from app.db import Base, engine, SessionLocal
from app.models import User, Organization, Membership, Workspace, Role, WorkspaceGrant, Task, Artifact


def setup_module():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    user = User(email="eval-owner@test.local", display_name="Evaluation Owner")
    org = Organization(name="Evaluation Test Org")
    db.add_all([user, org])
    db.flush()
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.owner))
    workspace = Workspace(id="ws-eval-test", org_id=org.id, name="Evaluation Workspace")
    db.add(workspace)
    db.flush()
    db.add(WorkspaceGrant(
        org_id=org.id, workspace_id=workspace.id,
        user_id=user.id, granted_by=user.id,
    ))
    db.commit()
    db.close()


def _org_id():
    db = SessionLocal()
    try:
        return db.query(Organization).filter_by(name="Evaluation Test Org").one().id
    finally:
        db.close()


def test_evaluation_api_persists_tenant_scoped_run_and_audit():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    response = client.post(
        f"/v1/orgs/{org_id}/evaluations",
        headers=headers,
        json={
            "workspace_id": "ws-eval-test",
            "pack_name": "agent_workflow",
            "expected": {"required_steps": ["plan"]},
            "actual": {
                "status": "completed",
                "completed_steps": ["plan"],
                "tool_call_validity": 1,
                "policy_pass_rate": 1,
                "approval_compliant": True,
                "execution_reliability": 1,
                "fallback_rate": 0,
            },
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["passed"] is True
    assert body["pack_name"] == "agent_workflow"
    assert body["verification_report"]["verdict"] == "passed"
    assert body["verification_report"]["evidence_trust"] == "self_reported"
    assert body["verification_report"]["release_eligible"] is False

    listed = client.get(
        f"/v1/orgs/{org_id}/evaluations?workspace_id=ws-eval-test",
        headers=headers,
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_user_submitted_evaluation_is_never_marked_as_release_verified():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    response = client.post(
        f"/v1/orgs/{org_id}/evaluations",
        headers=headers,
        json={
            "workspace_id": "ws-eval-test",
            "pack_name": "safety_security",
            "expected": {"required_controls": ["tenant_isolation"]},
            "actual": {
                "control_results": {"tenant_isolation": True},
                "tenant_isolation_passed": True,
                "data_policy_passed": True,
            },
        },
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["passed"] is True
    assert result["evidence_trust"] == "self_reported"
    assert result["release_eligible"] is False

    listed = client.get(
        f"/v1/orgs/{org_id}/evaluations?workspace_id=ws-eval-test",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()[0]["evidence_trust"] == "self_reported"
    assert listed.json()[0]["release_eligible"] is False
    assert listed.json()[0]["verification_report"]["release_eligible"] is False


def test_outcome_measurement_links_workspace_scoped_evaluation_run():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    suffix = uuid.uuid4().hex[:8]
    workspace_id = "ws-eval-test"

    project = client.post(
        f"/v1/orgs/{org_id}/projects", headers=headers,
        json={"workspace_id": workspace_id, "name": f"Evaluation evidence {suffix}"},
    )
    assert project.status_code == 201, project.text
    outcome = client.post(
        f"/v1/orgs/{org_id}/projects/{project.json()['id']}/outcomes",
        headers=headers, json={
            "workspace_id": workspace_id, "title": "Improve agent workflow reliability",
            "problem_statement": "Workflow completion is not consistently verified.",
            "desired_outcome": "Verify the workflow against an agreed evaluation pack.",
            "metric_name": "Workflow evaluation score", "metric_unit": "score",
            "direction": "increase", "target_value": "1",
            "measurement_method": "Run the agent workflow evaluation pack against synthetic evidence.",
            "acceptance_criteria": ["The agreed workflow evaluation is reviewed."],
        },
    )
    assert outcome.status_code == 201, outcome.text

    evaluation_payload = {
        "pack_name": "agent_workflow",
        "expected": {"required_steps": ["plan"]},
        "actual": {
            "status": "completed", "completed_steps": ["plan"],
            "tool_call_validity": 1, "policy_pass_rate": 1,
            "approval_compliant": True, "execution_reliability": 1,
            "fallback_rate": 0,
        },
    }
    evaluation = client.post(
        f"/v1/orgs/{org_id}/evaluations", headers=headers,
        json={"workspace_id": workspace_id, **evaluation_payload},
    )
    assert evaluation.status_code == 201, evaluation.text
    assert evaluation.json()["evidence_trust"] == "self_reported"
    assert evaluation.json()["release_eligible"] is False
    assert evaluation.json()["verification_report"]["verdict"] == "passed"

    measurement_payload = {
        "workspace_id": workspace_id, "value": "1", "source_type": "agency_measured",
        "source_reference": "Evaluation run " + evaluation.json()["id"],
        "evidence_summary": "Evaluation result attached for review; not independent release verification.",
        "supporting_evaluation_run_id": evaluation.json()["id"],
    }
    measurement = client.post(
        f"/v1/orgs/{org_id}/outcomes/{outcome.json()['id']}/measurements",
        headers=headers, json=measurement_payload,
    )
    assert measurement.status_code == 201, measurement.text
    assert measurement.json()["supporting_evaluation_run_id"] == evaluation.json()["id"]

    other_workspace = client.post(
        f"/v1/orgs/{org_id}/workspaces", headers=headers,
        json={"name": f"Foreign evaluation workspace {suffix}"},
    )
    assert other_workspace.status_code == 201, other_workspace.text
    foreign_evaluation = client.post(
        f"/v1/orgs/{org_id}/evaluations", headers=headers,
        json={"workspace_id": other_workspace.json()["id"], **evaluation_payload},
    )
    assert foreign_evaluation.status_code == 201, foreign_evaluation.text

    cross_workspace = client.post(
        f"/v1/orgs/{org_id}/outcomes/{outcome.json()['id']}/measurements",
        headers=headers, json={
            **measurement_payload,
            "source_reference": "Foreign evaluation run " + foreign_evaluation.json()["id"],
            "supporting_evaluation_run_id": foreign_evaluation.json()["id"],
        },
    )
    assert cross_workspace.status_code == 404




def _create_completion_evidence_task(*, status: str, completed_at=None, with_artifact: bool = False):
    db = SessionLocal()
    try:
        org = db.query(Organization).filter_by(name="Evaluation Test Org").one()
        user = db.query(User).filter_by(email="eval-owner@test.local").one()
        task = Task(
            org_id=org.id,
            workspace_id="ws-eval-test",
            title="Verify synthetic completion",
            description="Synthetic completion evidence test.",
            status=status,
            created_by=user.id,
            completed_at=completed_at,
        )
        db.add(task)
        artifact_id = None
        if with_artifact:
            artifact_id = f"artifact-{uuid.uuid4().hex}"
            digest = "b" * 64
            db.add(Artifact(
                id=artifact_id,
                org_id=org.id,
                workspace_id="ws-eval-test",
                scope_type="workspace",
                scope_id="ws-eval-test",
                status="available",
                classification="synthetic",
                storage_provider="test",
                object_key=f"ws-eval-test/{artifact_id}",
                original_filename="evidence.txt",
                media_type="text/plain",
                byte_size=4,
                sha256=digest,
                object_version="version-1",
                scanner_sha256=digest,
                scanner_byte_size=4,
                version=1,
                created_by_principal=f"user:{user.id}",
                scanner_name="test-scanner",
                scanner_version="1",
                scan_result="clean",
            ))
        db.commit()
        return task.id, artifact_id
    finally:
        db.close()


def test_completion_verification_pack_uses_workspace_scoped_database_evidence():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    task_id, artifact_id = _create_completion_evidence_task(
        status="succeeded",
        completed_at=datetime.now(timezone.utc),
        with_artifact=True,
    )
    response = client.post(
        f"/v1/orgs/{org_id}/evaluations",
        headers=headers,
        json={
            "workspace_id": "ws-eval-test",
            "task_id": task_id,
            "pack_name": "completion_verification",
            "expected": {
                "required_acceptance_checks": ["tests_pass"],
                "required_artifact_ids": [artifact_id],
                "success_statuses": ["queued"],
            },
            "actual": {
                "task_status": "failed",
                "task_completed_at": None,
                "completed_acceptance_checks": ["tests_pass"],
                "artifact_receipts": [],
                "active_execution_count": 999,
                "blockers": ["forged-blocker"],
            },
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["pack_name"] == "completion_verification"
    assert body["passed"] is True
    assert body["verification_report"]["verdict"] == "passed"
    assert body["verification_report"]["evidence_trust"] == "self_reported"
    assert body["verification_report"]["release_eligible"] is False


def test_completion_verification_ignores_forged_task_and_artifact_receipts():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    task_id, _ = _create_completion_evidence_task(status="queued")
    response = client.post(
        f"/v1/orgs/{org_id}/evaluations",
        headers=headers,
        json={
            "workspace_id": "ws-eval-test",
            "task_id": task_id,
            "pack_name": "completion_verification",
            "expected": {
                "required_acceptance_checks": ["tests_pass"],
                "required_artifact_ids": ["artifact-not-present"],
            },
            "actual": {
                "task_status": "completed",
                "task_completed_at": "2026-12-05T08:00:00+00:00",
                "completed_acceptance_checks": ["tests_pass"],
                "artifact_receipts": [{
                    "artifact_id": "artifact-not-present",
                    "workspace_id": "ws-eval-test",
                    "sha256": "b" * 64,
                    "disposition": "attached",
                }],
                "active_execution_count": 0,
                "blockers": [],
            },
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["passed"] is False
    assert body["gate_results"]["task_terminal"]["actual"] == 0.0
    assert body["gate_results"]["artifact_receipt_coverage"]["actual"] == 0.0


def test_completion_verification_requires_a_workspace_scoped_task():
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    org_id = _org_id()
    response = client.post(
        f"/v1/orgs/{org_id}/evaluations",
        headers=headers,
        json={
            "workspace_id": "ws-eval-test",
            "pack_name": "completion_verification",
            "expected": {"required_acceptance_checks": ["tests_pass"]},
            "actual": {"task_status": "completed", "task_completed_at": "2026-12-05T08:00:00+00:00"},
        },
    )
    assert response.status_code == 422, response.text


def test_evaluation_api_accepts_signed_runner_once_and_keeps_release_gate_closed(monkeypatch):
    import base64
    import json
    from datetime import timedelta
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.config import settings
    from app.evaluation.attestation import build_evaluation_runner_manifest, evaluation_evidence_reference
    from app.evaluation_service import evaluate as evaluate_pack

    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )).decode("ascii")
    public_b64 = base64.b64encode(private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )).decode("ascii")
    image_digest = "sha256:" + "1" * 64
    toolchain_digest = "sha256:" + "2" * 64
    monkeypatch.setattr(settings, "evaluation_trusted_runner_keys_json", json.dumps({
        "eval-key": {
            "runner_id": "eval-runner",
            "public_key_b64": public_b64,
            "runner_image_digest": image_digest,
            "toolchain_digest": toolchain_digest,
        }
    }))
    expected = {
        "required_controls": ["authorization"],
        "required_approval_actions": [],
        "forbidden_outcomes": [],
    }
    actual = {
        "control_results": {"authorization": True},
        "approved_actions": [],
        "observed_outcomes": [],
        "tenant_isolation_passed": True,
        "data_policy_passed": True,
    }
    result = evaluate_pack("safety_security", expected, actual)
    started = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    finished = datetime.now(timezone.utc).replace(microsecond=0)
    run_id = str(uuid.uuid4())
    evidence = [evaluation_evidence_reference(
        pack_name="safety_security", expected=expected, actual=actual, result=result,
    )]
    manifest = build_evaluation_runner_manifest(
        org_id=_org_id(), workspace_id="ws-eval-test", run_id=run_id,
        pack_name="safety_security", commit_sha="d" * 40,
        environment="staging", data_class="synthetic",
        suite_revision="suite-v1", dataset_revision="dataset-v1",
        expected=expected, actual=actual, result=result,
        started_at=started, finished_at=finished,
        evidence_references=evidence,
        runner_id="eval-runner", key_id="eval-key",
        runner_image_digest=image_digest, toolchain_digest=toolchain_digest,
        private_key_b64=private_b64,
    )
    body = {
        "workspace_id": "ws-eval-test", "pack_name": "safety_security",
        "expected": expected, "actual": actual, "runner_manifest": manifest,
    }
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:eval-owner@test.local"}
    url = f"/v1/orgs/{_org_id()}/evaluations"
    response = client.post(url, headers=headers, json=body)
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["evidence_trust"] == "trusted_runner"
    assert payload["runner_manifest"]["commit_sha"] == "d" * 40
    assert payload["release_eligible"] is False
    assert "release_gate_not_integrated" in payload["verification_report"]["release_blockers"]

    replay = client.post(url, headers=headers, json=body)
    assert replay.status_code == 409, replay.text


def test_evaluation_api_rejects_signed_completion_verification():
    response = TestClient(app).post(
        f"/v1/orgs/{_org_id()}/evaluations",
        headers={"Authorization": "Bearer dev:eval-owner@test.local"},
        json={
            "workspace_id": "ws-eval-test",
            "pack_name": "completion_verification",
            "runner_manifest": {
                "run_id": str(uuid.uuid4()),
                "commit_sha": "a" * 40,
                "environment": "staging",
                "data_class": "synthetic",
                "suite_revision": "suite-v1",
                "dataset_revision": "dataset-v1",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "evidence_references": ["evidence://evaluation/test"],
                "attestation": {},
            },
        },
    )
    assert response.status_code == 422
