import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.domain_models import Lead  # Register shared metadata dependencies.
from app.models import Artifact, Membership, Organization, Role, User, Workspace, WorkspaceGrant
from app.telephony.models import OutboxEvent


@pytest.fixture
def artifact_context(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'artifact-operations.db'}",
        connect_args={"check_same_thread": False},
    )
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:10]
    org = Organization(name=f"Artifact Org {suffix}")
    db.add(org)
    db.flush()
    workspace = Workspace(
        id=f"artifact-ws-{suffix}", org_id=org.id, name="Artifact Workspace"
    )
    db.add(workspace)
    db.flush()
    actor = User(email=f"artifact-actor-{suffix}@example.test")
    db.add(actor)
    db.flush()
    db.add_all([
        Membership(org_id=org.id, user_id=actor.id, role=Role.owner),
        WorkspaceGrant(
            org_id=org.id, workspace_id=workspace.id,
            user_id=actor.id, granted_by=actor.id,
        ),
    ])
    db.flush()
    artifact = Artifact(
        org_id=org.id,
        workspace_id=workspace.id,
        scope_type="workspace",
        scope_id=workspace.id,
        status="initiated",
        classification="synthetic",
        storage_provider="pending",
        original_filename="evidence.txt",
        media_type="text/plain",
        byte_size=0,
        created_by_principal="user:test",
    )
    db.add(artifact)
    db.commit()
    try:
        yield {
            "db": db,
            "org_id": org.id,
            "workspace_id": workspace.id,
            "artifact_id": artifact.id,
            "artifact": artifact,
            "actor_user_id": actor.id,
        }
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_enqueue_artifact_store_operation_is_durable_and_versioned(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    event = enqueue_artifact_operation(
        ctx["db"],
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"],
        operation="store",
        request_key="upload-1",
    )
    ctx["db"].commit()

    persisted = ctx["db"].query(OutboxEvent).filter_by(id=event.id).one()
    assert persisted.event_type == "artifact.store.requested"
    assert persisted.schema_version == 1
    assert persisted.aggregate_type == "artifact"
    assert persisted.aggregate_id == ctx["artifact_id"]
    assert persisted.org_id == ctx["org_id"]
    assert persisted.workspace_id == ctx["workspace_id"]
    assert persisted.status == "pending"
    assert persisted.payload == {
        "artifact_id": ctx["artifact_id"],
        "artifact_version": 1,
        "operation": "store",
    }


def test_artifact_operation_idempotency_returns_same_event(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    first = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="store", request_key="same-request",
    )
    second = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="store", request_key="same-request",
    )
    ctx["db"].commit()

    assert first.id == second.id
    assert ctx["db"].query(OutboxEvent).count() == 1


def test_artifact_operation_rejects_cross_workspace_reference(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    other = Workspace(
        id=f"other-{uuid.uuid4().hex[:10]}",
        org_id=ctx["org_id"],
        name="Other Workspace",
    )
    ctx["db"].add(other)
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=other.id,
            artifact_id=ctx["artifact_id"], operation="store", request_key="cross-scope",
        )
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_thread_scoped_artifacts_remain_blocked(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.scope_type = "thread"
    artifact.scope_id = "thread-without-canonical-owner"
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="store", request_key="thread-upload",
        )
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_delete_operation_respects_legal_hold(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    ctx["artifact"].legal_hold = True
    ctx["artifact"].status = "available"
    ctx["artifact"].object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    ctx["artifact"].object_version = "version-1"
    ctx["artifact"].sha256 = "a" * 64
    ctx["artifact"].scanner_sha256 = "a" * 64
    ctx["artifact"].scanner_byte_size = 1
    ctx["artifact"].byte_size = 1
    ctx["artifact"].scan_result = "clean"
    ctx["artifact"].scanner_name = "test-scanner"
    ctx["artifact"].scanner_version = "1"
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="retention-delete",
            approval_id="not-reached-legal-hold",
            actor_user_id=ctx["actor_user_id"],
        )
    assert ctx["db"].query(OutboxEvent).count() == 0



def test_scan_request_transitions_to_scanning_with_outbox_in_same_transaction(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-1"
    artifact.sha256 = "b" * 64
    artifact.byte_size = 10
    ctx["db"].commit()

    event = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-1",
    )

    assert artifact.status == "scanning"
    assert artifact.version == 2
    assert event.payload["artifact_version"] == 2
    ctx["db"].commit()

    ctx["db"].refresh(artifact)
    assert artifact.status == "scanning"
    assert ctx["db"].query(OutboxEvent).filter_by(id=event.id).one()


def test_delete_request_marks_artifact_unavailable_before_async_work(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "available"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-1"
    artifact.sha256 = "c" * 64
    artifact.scanner_sha256 = "c" * 64
    artifact.scanner_byte_size = 10
    artifact.byte_size = 10
    artifact.scan_result = "clean"
    artifact.scanner_name = "test-scanner"
    artifact.scanner_version = "1"
    ctx["db"].commit()

    from datetime import datetime, timezone
    from app.models import (
        Approval, ApprovalStatus, AuditEvent, FounderAuthority, Membership,
        Role, User, WorkspaceGrant,
    )

    actor = User(email=f"artifact-founder-{uuid.uuid4().hex}@example.test", active=True)
    ctx["db"].add(actor)
    ctx["db"].flush()
    ctx["db"].add(Membership(org_id=ctx["org_id"], user_id=actor.id, role=Role.operator))
    ctx["db"].add(FounderAuthority(org_id=ctx["org_id"], user_id=actor.id, active=True))
    ctx["db"].add(WorkspaceGrant(
        org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        user_id=actor.id, granted_by=actor.id,
    ))
    approval = Approval(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        action_type="resource.delete",
        idempotency_key=f"artifact-delete-approval-{uuid.uuid4().hex}",
        request_payload={
            "artifact_id": ctx["artifact_id"],
            "artifact_version": artifact.version,
            "object_version": artifact.object_version,
            "sha256": artifact.sha256,
            "operation": "delete",
        },
        resource_id=ctx["artifact_id"],
        status=ApprovalStatus.approved,
        requested_by=actor.id,
        decided_by=actor.id,
        decided_at=datetime.now(timezone.utc),
    )
    ctx["db"].add(approval)
    ctx["db"].commit()

    event = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-1",
        approval_id=approval.id, actor_user_id=actor.id,
    )

    assert artifact.status == "deleting"
    assert artifact.version == 2
    assert event.payload["artifact_version"] == 2
    ctx["db"].flush()
    ctx["db"].refresh(approval)
    assert approval.consumed_at is not None
    assert approval.consumed_by == actor.id
    audit_event = ctx["db"].query(AuditEvent).filter_by(
        org_id=ctx["org_id"], resource_id=ctx["artifact_id"],
        event_type="artifact.deletion_requested",
    ).one()
    assert audit_event.payload["approval_id"] == approval.id
    ctx["db"].commit()

    from fastapi import HTTPException
    unauthorized_actor = User(
        email=f"artifact-replay-no-grant-{uuid.uuid4().hex}@example.test",
        active=True,
    )
    ctx["db"].add(unauthorized_actor)
    ctx["db"].flush()
    ctx["db"].add(Membership(
        org_id=ctx["org_id"], user_id=unauthorized_actor.id, role=Role.operator,
    ))
    ctx["db"].commit()

    with pytest.raises(HTTPException) as denied:
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-1",
            actor_user_id=unauthorized_actor.id,
        )
    assert denied.value.status_code == 404
    assert ctx["db"].query(OutboxEvent).count() == 1


def test_scan_retry_returns_original_event_after_state_transition(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-1"
    artifact.sha256 = "d" * 64
    artifact.byte_size = 10
    ctx["db"].commit()

    first = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-retry",
    )
    ctx["db"].commit()
    second = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-retry",
    )

    assert first.id == second.id
    assert artifact.status == "scanning"
    assert artifact.version == 2
    assert ctx["db"].query(OutboxEvent).count() == 1


def test_scan_request_rejects_missing_exact_object_evidence_without_mutation(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.byte_size = 10
    # A mutable object key alone is insufficient: scanning must bind to an
    # immutable object generation and a content digest.
    artifact.object_version = None
    artifact.sha256 = None
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="versioned stored object"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-without-evidence",
        )

    ctx["db"].refresh(artifact)
    assert artifact.status == "quarantined"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_artifact_lifecycle_transition_rolls_back_with_outbox(artifact_context):
    from app.artifact_operations import enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-rollback"
    artifact.sha256 = "e" * 64
    artifact.byte_size = 10
    ctx["db"].commit()

    enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-rollback",
    )
    assert artifact.status == "scanning"
    assert artifact.version == 2

    ctx["db"].rollback()
    ctx["db"].refresh(artifact)
    assert artifact.status == "quarantined"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_store_rejects_second_distinct_request_key_for_same_artifact(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    first = enqueue_artifact_operation(
        ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
        artifact_id=ctx["artifact_id"], operation="store", request_key="upload-request-1",
    )
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="already has a store operation"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="store", request_key="upload-request-2",
        )

    assert ctx["db"].query(OutboxEvent).count() == 1
    assert ctx["db"].query(OutboxEvent).one().id == first.id


def test_scan_rejects_noncanonical_object_key_without_mutation(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = "another-org/another-workspace/another-artifact"
    artifact.object_version = "object-version-1"
    artifact.sha256 = "f" * 64
    artifact.byte_size = 10
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="canonical tenant-scoped object key"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="scan", request_key="scan-wrong-key",
        )

    ctx["db"].refresh(artifact)
    assert artifact.status == "quarantined"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_delete_rejects_noncanonical_object_key_without_mutation(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "available"
    artifact.object_key = "another-org/another-workspace/another-artifact"
    artifact.object_version = "object-version-1"
    artifact.sha256 = "1" * 64
    artifact.scanner_sha256 = "1" * 64
    artifact.scanner_byte_size = 10
    artifact.byte_size = 10
    artifact.scan_result = "clean"
    artifact.scanner_name = "test-scanner"
    artifact.scanner_version = "1"
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="canonical tenant-scoped object key"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-wrong-key",
            approval_id="not-reached-before-object-key-validation",
            actor_user_id=ctx["actor_user_id"],
        )

    ctx["db"].refresh(artifact)
    assert artifact.status == "available"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_delete_rejects_stored_artifact_without_object_version(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "quarantined"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = None
    artifact.sha256 = "2" * 64
    artifact.byte_size = 10
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="exact stored object version"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-no-version",
            approval_id="not-reached-before-version-validation",
            actor_user_id=ctx["actor_user_id"],
        )

    ctx["db"].refresh(artifact)
    assert artifact.status == "quarantined"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_delete_operation_requires_approved_founder_action_before_state_change(artifact_context):
    from app.artifact_operations import ArtifactOperationError, enqueue_artifact_operation

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "available"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-approval"
    artifact.sha256 = "e" * 64
    artifact.scanner_sha256 = "e" * 64
    artifact.scanner_byte_size = 10
    artifact.byte_size = 10
    artifact.scan_result = "clean"
    artifact.scanner_name = "test-scanner"
    artifact.scanner_version = "1"
    ctx["db"].commit()

    with pytest.raises(ArtifactOperationError, match="founder approval"):
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-no-approval",
            actor_user_id=ctx["actor_user_id"],
        )

    ctx["db"].refresh(artifact)
    assert artifact.status == "available"
    assert artifact.version == 1
    assert ctx["db"].query(OutboxEvent).count() == 0


def test_delete_operation_requires_exact_workspace_grant_even_with_founder_approval(artifact_context):
    from datetime import datetime, timezone

    from fastapi import HTTPException
    from app.artifact_operations import enqueue_artifact_operation
    from app.models import (
        Approval, ApprovalStatus, FounderAuthority, Membership, Role, User,
    )

    ctx = artifact_context
    artifact = ctx["artifact"]
    artifact.status = "available"
    artifact.object_key = f'{ctx["org_id"]}/{ctx["workspace_id"]}/{ctx["artifact_id"]}'
    artifact.object_version = "object-version-no-grant"
    artifact.sha256 = "f" * 64
    artifact.scanner_sha256 = "f" * 64
    artifact.scanner_byte_size = 10
    artifact.byte_size = 10
    artifact.scan_result = "clean"
    artifact.scanner_name = "test-scanner"
    artifact.scanner_version = "1"
    ctx["db"].commit()

    actor = User(email=f"artifact-no-grant-{uuid.uuid4().hex}@example.test", active=True)
    ctx["db"].add(actor)
    ctx["db"].flush()
    ctx["db"].add(Membership(org_id=ctx["org_id"], user_id=actor.id, role=Role.operator))
    ctx["db"].add(FounderAuthority(org_id=ctx["org_id"], user_id=actor.id, active=True))
    approval = Approval(
        org_id=ctx["org_id"],
        workspace_id=ctx["workspace_id"],
        action_type="resource.delete",
        idempotency_key=f"artifact-delete-no-grant-{uuid.uuid4().hex}",
        request_payload={
            "artifact_id": ctx["artifact_id"],
            "artifact_version": artifact.version,
            "object_version": artifact.object_version,
            "sha256": artifact.sha256,
            "operation": "delete",
        },
        resource_id=ctx["artifact_id"],
        status=ApprovalStatus.approved,
        requested_by=actor.id,
        decided_by=actor.id,
        decided_at=datetime.now(timezone.utc),
    )
    ctx["db"].add(approval)
    ctx["db"].commit()

    with pytest.raises(HTTPException) as denied:
        enqueue_artifact_operation(
            ctx["db"], org_id=ctx["org_id"], workspace_id=ctx["workspace_id"],
            artifact_id=ctx["artifact_id"], operation="delete", request_key="delete-no-grant",
            approval_id=approval.id, actor_user_id=actor.id,
        )

    assert denied.value.status_code == 404
    ctx["db"].refresh(artifact)
    ctx["db"].refresh(approval)
    assert artifact.status == "available"
    assert artifact.version == 1
    assert approval.consumed_at is None
    assert approval.consumed_by is None
    assert ctx["db"].query(OutboxEvent).count() == 0
