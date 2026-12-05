"""Artifact metadata must be tenant-scoped before any upload surface exists."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import Artifact, Organization, Workspace
import app.operations_models  # noqa: F401


def test_artifact_metadata_is_workspace_and_scope_bound():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        artifact = Artifact(
            org_id=org.id,
            workspace_id=workspace.id,
            scope_type="workspace",
            scope_id=workspace.id,
            status="initiated",
            classification="synthetic",
            storage_provider="pending",
            object_key=None,
            original_filename="report.pdf",
            media_type="application/pdf",
            byte_size=0,
            sha256=None,
            created_by_principal="user:test",
        )
        db.add(artifact)
        db.commit()
        assert artifact.id
        assert artifact.status == "initiated"
    finally:
        db.close()
        engine.dispose()


def test_artifact_rejects_invalid_lifecycle_and_scope_values():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        db.add(Artifact(
            org_id=org.id, workspace_id=workspace.id,
            scope_type="global", scope_id="elsewhere", status="available",
            classification="synthetic", storage_provider="pending",
            original_filename="x", media_type="text/plain", byte_size=1,
            created_by_principal="user:test",
        ))
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()
        engine.dispose()


def test_artifact_is_in_required_tenant_rls_inventory():
    from app.db import REQUIRED_RLS_TABLES

    assert "artifacts" in REQUIRED_RLS_TABLES
    assert "artifacts" in Base.metadata.tables


def test_artifact_cannot_be_available_without_verified_clean_scan():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        db.add(Artifact(
            org_id=org.id, workspace_id=workspace.id,
            scope_type="workspace", scope_id=workspace.id, status="available",
            classification="synthetic", storage_provider="test",
            object_key="opaque/key", original_filename="report.pdf",
            media_type="application/pdf", byte_size=100, sha256="a" * 64,
            created_by_principal="user:test",
        ))
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()
        engine.dispose()


def test_artifact_records_exact_scan_evidence_and_deletion_controls():
    """Availability and deletion must be bound to immutable evidence and holds."""
    from app.models import Artifact

    columns = Artifact.__table__.columns
    assert "object_version" in columns
    assert "scanner_sha256" in columns
    assert "scanner_byte_size" in columns
    assert "version" in columns
    assert "legal_hold" in columns
    assert columns["legal_hold"].nullable is False


def test_artifact_version_and_legal_hold_defaults_are_safe():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        artifact = Artifact(
            org_id=org.id, workspace_id=workspace.id,
            scope_type="workspace", scope_id=workspace.id,
            status="initiated", classification="synthetic",
            storage_provider="pending", original_filename="report.pdf",
            media_type="application/pdf", byte_size=0,
            created_by_principal="user:test",
        )
        db.add(artifact)
        db.flush()
        assert artifact.version == 1
        assert artifact.legal_hold is False
    finally:
        db.close()
        engine.dispose()


def test_artifact_availability_binds_scanner_evidence_to_exact_object():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    digest = "a" * 64
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        artifact = Artifact(
            org_id=org.id, workspace_id=workspace.id,
            scope_type="workspace", scope_id=workspace.id,
            status="available", classification="synthetic",
            storage_provider="test", object_key="opaque/object",
            object_version="generation-1", original_filename="report.pdf",
            media_type="application/pdf", byte_size=100, sha256=digest,
            created_by_principal="user:test", scanner_name="test-scanner",
            scanner_version="1.0", scanner_sha256=digest,
            scanner_byte_size=100, scan_result="clean",
        )
        db.add(artifact)
        db.commit()

        artifact.scanner_byte_size = 99
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()
        engine.dispose()


def test_artifact_cannot_be_available_when_scanner_evidence_is_null():
    """SQL CHECK constraints must reject NULL evidence, not treat it as valid."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        org = Organization(name="Org")
        db.add(org)
        db.flush()
        workspace = Workspace(org_id=org.id, name="Workspace")
        db.add(workspace)
        db.flush()
        db.add(Artifact(
            org_id=org.id, workspace_id=workspace.id,
            scope_type="workspace", scope_id=workspace.id,
            status="available", classification="synthetic",
            storage_provider="test", object_key="opaque/object",
            object_version="generation-1", original_filename="report.pdf",
            media_type="application/pdf", byte_size=100, sha256="a" * 64,
            created_by_principal="user:test", scanner_name="test-scanner",
            scanner_version="1.0", scan_result="clean",
            scanner_sha256=None, scanner_byte_size=None,
        ))
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()
        engine.dispose()


def test_artifact_evidence_migration_rejects_null_scanner_evidence():
    """The database constraint must explicitly reject NULL evidence for available rows."""
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "z9d4f6a8b0c2_artifact_scan_evidence.py"
    ).read_text(encoding="utf-8")
    assert 'down_revision = ("z8b2d4f6a1c3", "f0a1b2c3d4e5")' in migration
    constraint_start = migration.index('"ck_artifacts_available_requires_exact_scan_evidence"')
    constraint = migration[constraint_start:]
    assert "object_version IS NOT NULL" in constraint
    assert "scanner_sha256 IS NOT NULL" in constraint
    assert "scanner_byte_size IS NOT NULL" in constraint
    assert "scanner_sha256 = sha256" in constraint
    assert "scanner_byte_size = byte_size" in constraint
    assert "Unsafe downgrade refused" in migration

def test_base_metadata_registers_task_milestone_target_when_models_are_imported():
    assert "milestones" in Base.metadata.tables
    assert "tasks" in Base.metadata.tables
    assert "fk_tasks_milestone_scope" in {
        constraint.name
        for constraint in Base.metadata.tables["tasks"].foreign_key_constraints
    }



def test_artifact_content_inspection_metadata_is_present_and_bounded():
    columns = Artifact.__table__.columns
    for name in (
        "content_inspection_status", "extracted_text", "extracted_text_sha256",
        "content_redaction_counts", "content_parser", "content_parser_version",
        "content_inspected_at",
    ):
        assert name in columns
    assert columns["content_inspection_status"].nullable is False
