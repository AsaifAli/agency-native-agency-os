import hashlib
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.domain_models import Lead  # Register shared metadata dependencies.
from app.models import Organization, Workspace, Artifact, User
from app.telephony.models import OutboxEvent


class FakePrivateStorage:
    def __init__(self):
        self.objects = {}
        self.deleted = []

    def put_private(self, *, org_id, workspace_id, artifact_id, content, sha256, byte_size):
        from app.artifact_storage import PrivateObjectReceipt
        assert hashlib.sha256(content).hexdigest() == sha256
        version = f"version-{len(self.objects) + 1}"
        key = f"{org_id}/{workspace_id}/{artifact_id}"
        self.objects[version] = (key, content)
        return PrivateObjectReceipt(key, version, sha256, byte_size)

    def delete_private(self, *, org_id, workspace_id, artifact_id, object_version):
        self.deleted.append(object_version)
        self.objects.pop(object_version, None)
        return True


@pytest.fixture
def upload_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'artifact-upload.db'}")
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    db = Session()
    suffix = uuid.uuid4().hex[:10]
    org = Organization(name=f"Upload Org {suffix}")
    db.add(org)
    db.flush()
    workspace = Workspace(id=f"upload-ws-{suffix}", org_id=org.id, name="Upload Workspace")
    actor = User(email=f"upload-actor-{suffix}@example.test")
    db.add_all([workspace, actor])
    db.commit()
    try:
        yield db, org.id, workspace.id, actor.id
    finally:
        db.rollback()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def inspected(content=b"hello artifact"):
    return SimpleNamespace(
        filename="evidence.txt",
        media_type="text/plain",
        byte_size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        content=content,
    )


def test_upload_persists_quarantined_artifact_and_scan_outbox_atomically(upload_db):
    from app.artifact_upload_service import persist_uploaded_artifact

    db, org_id, workspace_id, actor_id = upload_db
    storage = FakePrivateStorage()
    artifact = persist_uploaded_artifact(
        db, org_id=org_id, workspace_id=workspace_id,
        actor_user_id=actor_id, classification="synthetic",
        request_key="upload-request-0001", upload=inspected(), storage=storage,
    )

    assert artifact.status == "scanning"
    assert artifact.storage_provider == "s3"
    assert artifact.object_version == "version-1"
    assert artifact.sha256 == hashlib.sha256(b"hello artifact").hexdigest()
    event = db.query(OutboxEvent).filter_by(
        event_type="artifact.scan.requested", aggregate_id=artifact.id,
    ).one()
    assert event.payload == {
        "artifact_id": artifact.id, "artifact_version": artifact.version, "operation": "scan",
    }
    assert len(storage.objects) == 1


def test_upload_idempotency_returns_same_artifact_without_second_object_write(upload_db):
    from app.artifact_upload_service import persist_uploaded_artifact

    db, org_id, workspace_id, actor_id = upload_db
    storage = FakePrivateStorage()
    args = dict(
        org_id=org_id, workspace_id=workspace_id, actor_user_id=actor_id,
        classification="synthetic", request_key="upload-request-0002",
        upload=inspected(), storage=storage,
    )
    first = persist_uploaded_artifact(db, **args)
    second = persist_uploaded_artifact(db, **args)

    assert first.id == second.id
    assert len(storage.objects) == 1
    assert db.query(Artifact).count() == 1
    assert db.query(OutboxEvent).filter_by(event_type="artifact.scan.requested").count() == 1


def test_upload_idempotency_rejects_different_content_for_same_request_key(upload_db):
    from app.artifact_upload_service import ArtifactUploadConflict, persist_uploaded_artifact

    db, org_id, workspace_id, actor_id = upload_db
    storage = FakePrivateStorage()
    base = dict(
        org_id=org_id, workspace_id=workspace_id, actor_user_id=actor_id,
        classification="synthetic", request_key="upload-request-0003", storage=storage,
    )
    persist_uploaded_artifact(db, upload=inspected(b"first"), **base)
    with pytest.raises(ArtifactUploadConflict, match="different upload"):
        persist_uploaded_artifact(db, upload=inspected(b"second"), **base)
    assert len(storage.objects) == 1



def test_upload_classification_is_server_assigned_and_environment_gated():
    from app.artifact_upload_service import (
        ArtifactUploadConflict,
        resolve_artifact_upload_classification,
    )

    assert resolve_artifact_upload_classification(app_env="development") == "synthetic"
    assert resolve_artifact_upload_classification(app_env="test") == "synthetic"
    for environment in ("staging", "production", "unknown"):
        with pytest.raises(ArtifactUploadConflict, match="trusted classification policy"):
            resolve_artifact_upload_classification(app_env=environment)


def test_upload_service_rejects_caller_selected_non_synthetic_classification(upload_db):
    from app.artifact_upload_service import ArtifactUploadConflict, persist_uploaded_artifact

    db, org_id, workspace_id, actor_id = upload_db
    storage = FakePrivateStorage()
    for classification in ("public", "commercial", "confidential", "regulated"):
        with pytest.raises(ArtifactUploadConflict, match="server-assigned synthetic"):
            persist_uploaded_artifact(
                db,
                org_id=org_id,
                workspace_id=workspace_id,
                actor_user_id=actor_id,
                classification=classification,
                request_key=f"upload-class-{classification}",
                upload=inspected(),
                storage=storage,
            )
    assert storage.objects == {}
