"""End-to-end synthetic Red Team worker acceptance on isolated PostgreSQL roles.

This test exercises the real API-independent persisted assessment records, the
least-privilege worker login, transaction-scoped workspace lease, database
attempt claim/completion RPCs, private evidence adapter and evidence index.
It never registers a production runner or contacts an external target.
"""
import os
import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.action_policy import red_team_assessment_resource_id
from app.auth import Principal, get_principal
from app.artifact_storage import InMemoryPrivateObjectStorage
from app.config import settings
from app.db import (
    get_db, scoped_worker_workspace_session_factory, set_rls_context,
    verify_postgres_role,
)
from app.domain_models import Project
from app.models import (
    Approval, ApprovalStatus, FounderAuthority, Membership, Organization,
    Role, User, Workspace, WorkspaceGrant,
)
from app.red_team_routes import router
from app.red_team_engine import list_scenarios
from app.red_team_attestation import (
    red_team_attempt_attestation_context,
    trusted_runner_keys_from_json,
    verify_runner_attestation,
)
from app.red_team_evidence import verify_red_team_evidence_reference
from app.red_team_evidence_orphan_worker import reconcile_orphan_inventory_page
from app.red_team_models import (
    RedTeamAssessment,
    RedTeamEvidenceObject,
    RedTeamEvidenceOrphanCandidate,
    RedTeamEvidenceInventoryScan,
    RedTeamFinding,
    RedTeamScenarioAttempt,
)
from app.red_team_synthetic import (
    SyntheticSecurityTarget,
    build_synthetic_scenario_runners,
)
from app.worker.red_team_processor import process_one_red_team_attempt
from app.worker_service import claim_worker_maintenance_scope


ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and WORKER_URL),
    reason="Set admin and worker PostgreSQL URLs for live Red Team worker acceptance",
)


def test_postgres_worker_executes_persisted_synthetic_assessment_end_to_end(monkeypatch):
    admin_url = make_url(ADMIN_URL)
    worker_url = make_url(WORKER_URL)
    assert admin_url.get_backend_name() == "postgresql"
    assert worker_url.get_backend_name() == "postgresql"
    assert admin_url.database == "agency_os_worker_test"
    assert worker_url.database == "agency_os_worker_test"

    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(
        WORKER_URL, pool_size=1, max_overflow=0, pool_pre_ping=True,
    )
    Admin = sessionmaker(bind=admin_engine, autoflush=False, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, autoflush=False, expire_on_commit=False)
    verify_postgres_role(
        worker_engine, expected_bypassrls=False, require_rls=True,
        expected_role="agency_os_worker",
    )

    now = datetime.now(timezone.utc)
    suffix = uuid4().hex
    worker_id = f"red-team-acceptance-{suffix[:20]}"
    user = User(
        email=f"red-team-acceptance-{suffix}@test.local",
        display_name="Synthetic Red Team Acceptance",
    )
    org = Organization(name=f"Synthetic Red Team Acceptance {suffix}")
    scenarios = list_scenarios()
    scenario_ids = sorted(item.id for item in scenarios)
    target_asset_ref = "synthetic://postgres-acceptance-target"
    commit_sha = "c" * 40
    pack_version = "red-team-v1"

    with Admin() as db:
        db.add_all([user, org])
        db.flush()
        workspace = Workspace(
            id=str(uuid4()), org_id=org.id,
            name=f"Synthetic acceptance {suffix}", created_by=user.id,
        )
        db.add(workspace)
        db.flush()
        db.add_all([
            Membership(org_id=org.id, user_id=user.id, role=Role.owner),
            FounderAuthority(
                org_id=org.id, user_id=user.id, grant_source="test_fixture",
            ),
            WorkspaceGrant(
                org_id=org.id, workspace_id=workspace.id,
                user_id=user.id, granted_by=user.id,
            ),
        ])
        project = Project(
            org_id=org.id, workspace_id=workspace.id,
            name="Synthetic Red Team acceptance target",
            owner_user_id=user.id,
        )
        db.add(project)
        db.flush()

        request_payload = {
            "workspace_id": workspace.id,
            "project_id": project.id,
            "target_asset_ref": target_asset_ref,
            "commit_sha": commit_sha,
            "environment": "staging",
            "data_class": "synthetic",
            "pack_version": pack_version,
            "scenario_ids": scenario_ids,
        }
        approval = Approval(
            org_id=org.id,
            workspace_id=workspace.id,
            action_type="security.assessment.execute",
            idempotency_key=f"red-team-acceptance-{suffix}",
            request_payload=request_payload,
            resource_id=red_team_assessment_resource_id(
                workspace_id=workspace.id,
                project_id=project.id,
                target_asset_ref=target_asset_ref,
                commit_sha=commit_sha,
                pack_version=pack_version,
                scenario_ids=scenario_ids,
            ),
            status=ApprovalStatus.approved,
            requested_by=user.id,
            decided_by=user.id,
            decided_at=now - timedelta(minutes=1),
        )
        db.add(approval)
        db.commit()
        workspace_id = workspace.id
        org_id = org.id
        project_id = project.id
        approval_id = approval.id

        app = FastAPI()
        app.include_router(router)

        def override_db():
            session = Admin()
            try:
                set_rls_context(session, user_id=user.id)
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_principal] = lambda: Principal(user=user)
        api = TestClient(app)
        response = api.post(
            f"/v1/orgs/{org_id}/red-team/assessments",
            headers={"Authorization": "Bearer synthetic-red-team-test"},
            json={**request_payload, "approval_id": approval_id},
        )
        assert response.status_code == 201, response.text
        assessment_id = response.json()["id"]

        db.expire_all()
        consumed = db.query(Approval).filter_by(id=approval_id).one()
        assert consumed.consumed_at is not None
        assert consumed.consumed_by == user.id
        ordered_workspace_ids = [
            row[0] for row in db.query(Workspace.id).order_by(Workspace.id).all()
        ]
        target_index = ordered_workspace_ids.index(workspace_id)
        after_workspace_id = (
            ordered_workspace_ids[target_index - 1] if target_index else None
        )

    # Keep the runner registry explicitly injected and synthetic. Use a
    # per-test ephemeral Ed25519 identity so persisted attempts exercise the
    # same trust verification required by release clearance. No live scanner
    # or production runner is enabled.
    private = Ed25519PrivateKey.generate()
    private_bytes = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    registry = {
        "postgres-acceptance-key": {
            "runner_id": "postgres-acceptance-runner",
            "public_key_b64": base64.b64encode(public_bytes).decode("ascii"),
            "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        },
    }
    monkeypatch.setattr(settings, "red_team_runner_id", "postgres-acceptance-runner")
    monkeypatch.setattr(settings, "red_team_runner_key_id", "postgres-acceptance-key")
    monkeypatch.setattr(settings, "red_team_runner_image_digest", "sha256:1111111111111111111111111111111111111111111111111111111111111111")
    monkeypatch.setattr(settings, "red_team_toolchain_digest", "sha256:2222222222222222222222222222222222222222222222222222222222222222")
    monkeypatch.setattr(
        settings, "red_team_runner_private_key_b64",
        base64.b64encode(private_bytes).decode("ascii"),
    )
    monkeypatch.setattr(
        settings, "red_team_trusted_runner_keys_json", json.dumps(registry),
    )

    capability = None
    scoped_factory = None
    storage = InMemoryPrivateObjectStorage()
    runners = build_synthetic_scenario_runners(SyntheticSecurityTarget())
    try:
        with Worker() as claim_db:
            capability = claim_worker_maintenance_scope(
                claim_db,
                worker_id=worker_id,
                after_workspace_id=after_workspace_id,
                lease_seconds=180,
            )
            claim_db.commit()
        assert capability is not None
        assert capability.org_id == org_id
        assert capability.workspace_id == workspace_id
        scoped_factory = scoped_worker_workspace_session_factory(
            capability, Worker,
        )

        for _ in scenarios:
            assert process_one_red_team_attempt(
                session_factory=scoped_factory,
                worker_id=worker_id,
                lease_seconds=120,
                scenario_runners=runners,
                evidence_storage=storage,
                synthetic_only=True,
            ) is True

        assert process_one_red_team_attempt(
            session_factory=scoped_factory,
            worker_id=worker_id,
            lease_seconds=120,
            scenario_runners=runners,
            evidence_storage=storage,
            synthetic_only=True,
        ) is False

        # A synthetic provider object without an evidence-index row must be
        # recorded as a candidate; indexed versions must remain excluded.
        orphan_artifact_id = str(uuid4())
        orphan_content = b"synthetic orphan inventory fixture"
        orphan_receipt = storage.put_private(
            org_id=org_id,
            workspace_id=workspace_id,
            artifact_id=orphan_artifact_id,
            content=orphan_content,
            sha256=hashlib.sha256(orphan_content).hexdigest(),
            byte_size=len(orphan_content),
        )
        inventory_result = reconcile_orphan_inventory_page(
            scoped_session_factory=scoped_factory,
            storage=storage,
            org_id=org_id,
            workspace_id=workspace_id,
            limit=100,
        )
        assert inventory_result["complete"] is True
        assert inventory_result["observed"] == len(scenarios) + 1

        # A completed workspace inventory is refreshed after 24 hours so
        # later provider-side drift and reappearing versions are observable.
        with Admin() as db:
            db.execute(text("""
                UPDATE public.red_team_evidence_inventory_scans
                SET completed_at = clock_timestamp() - interval '25 hours'
                WHERE org_id = :org_id AND workspace_id = :workspace_id
            """), {"org_id": org_id, "workspace_id": workspace_id})
            db.commit()
        rescan_result = reconcile_orphan_inventory_page(
            scoped_session_factory=scoped_factory,
            storage=storage,
            org_id=org_id,
            workspace_id=workspace_id,
            limit=100,
        )
        assert rescan_result["complete"] is True
        assert rescan_result["observed"] == len(scenarios) + 1

        with Admin() as db:
            persisted_assessment = db.query(RedTeamAssessment).filter_by(
                id=assessment_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            attempts = db.query(RedTeamScenarioAttempt).filter_by(
                org_id=org_id, workspace_id=workspace_id,
                assessment_id=assessment_id,
            ).order_by(RedTeamScenarioAttempt.scenario_id).all()
            findings = db.query(RedTeamFinding).filter_by(
                org_id=org_id, workspace_id=workspace_id,
                assessment_id=assessment_id,
            ).all()
            evidence_rows = db.query(RedTeamEvidenceObject).filter_by(
                org_id=org_id, workspace_id=workspace_id,
                assessment_id=assessment_id,
            ).all()

            assert persisted_assessment.project_id == project_id
            assert persisted_assessment.status == "completed"
            assert persisted_assessment.finished_at is not None
            assert [item.scenario_id for item in attempts] == scenario_ids
            assert all(item.status == "passed" for item in attempts)
            trusted_keys = trusted_runner_keys_from_json(settings.red_team_trusted_runner_keys_json)
            attestation_failures = []
            for item in attempts:
                expected_context = red_team_attempt_attestation_context(
                    persisted_assessment, item,
                )
                attestation = item.result.get("runner_attestation")
                verified = verify_runner_attestation(
                    attestation,
                    expected_context=expected_context,
                    trusted_runner_keys=trusted_keys,
                    attempt_started_at=item.started_at,
                    attempt_finished_at=item.finished_at,
                )
                if (
                    item.result.get("outcome") != "passed"
                    or item.result.get("passed") is not True
                    or not verified
                ):
                    payload = (
                        attestation.get("payload")
                        if isinstance(attestation, dict)
                        else None
                    )
                    attestation_failures.append({
                        "attempt_id": item.id,
                        "scenario_id": item.scenario_id,
                        "status": item.status,
                        "outcome": item.result.get("outcome"),
                        "passed": item.result.get("passed"),
                        "verified": verified,
                        "payload": payload,
                        "expected_context": expected_context,
                        "attempt_started_at": str(item.started_at),
                        "attempt_finished_at": str(item.finished_at),
                    })
            assert not attestation_failures, (
                "Persisted Red Team runner attestation verification failed: "
                f"{attestation_failures!r}"
            )
            assert all(len(item.evidence_references) == 1 for item in attempts)
            assert findings == []
            assert len(evidence_rows) == len(scenarios)
            assert all(item.status == "verified" for item in evidence_rows)
            all_orphan_candidates = db.query(RedTeamEvidenceOrphanCandidate).filter_by(
                org_id=org_id, workspace_id=workspace_id,
            ).all()
            orphan_candidates = [
                item for item in all_orphan_candidates
                if item.artifact_id == orphan_artifact_id
            ]
            inventory_scan = db.query(RedTeamEvidenceInventoryScan).filter_by(
                org_id=org_id, workspace_id=workspace_id,
            ).one()
            assert len(all_orphan_candidates) == 1  # indexed evidence versions were excluded
            assert len(orphan_candidates) == 1
            assert orphan_candidates[0].object_version_token == orphan_receipt.object_version
            assert orphan_candidates[0].observation_count == 2
            assert orphan_candidates[0].status == "discovered"
            assert inventory_scan.status == "complete"
            assert inventory_scan.page_count == 1
            assert inventory_scan.version_count == len(scenarios) + 1
            restart_events = db.execute(text("""
                SELECT count(*) FROM public.audit_events
                WHERE org_id = :org_id AND workspace_id = :workspace_id
                  AND event_type = 'red_team.evidence.inventory_scan.restarted'
            """), {"org_id": org_id, "workspace_id": workspace_id}).scalar_one()
            assert restart_events == 1

            indexed_by_reference = {item.reference: item for item in evidence_rows}
            for attempt in attempts:
                reference = attempt.evidence_references[0]
                indexed = indexed_by_reference[reference]
                assert indexed.attempt_id == attempt.id
                assert indexed.scenario_id == attempt.scenario_id
                verified = verify_red_team_evidence_reference(
                    storage,
                    org_id=org_id,
                    workspace_id=workspace_id,
                    assessment_id=assessment_id,
                    attempt_id=attempt.id,
                    scenario_id=attempt.scenario_id,
                    data_class="synthetic",
                    reference=reference,
                )
                assert verified["target_type"] == "synthetic_fixture"
    finally:
        if capability is not None and scoped_factory is not None:
            with scoped_factory() as release_db:
                released = release_db.execute(text(
                    "SELECT agency_os_private.release_worker_maintenance_scope()"
                )).scalar_one()
                release_db.commit()
            assert released is True
        worker_engine.dispose()
        admin_engine.dispose()
