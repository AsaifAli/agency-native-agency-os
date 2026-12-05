"""PostgreSQL proof for the artifact worker's lease-bound metadata capability."""

import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.artifact_operations import enqueue_artifact_operation
from app.artifact_worker import load_artifact_operation_context
from app.db import scoped_worker_workspace_session_factory
from app.models import Artifact, Organization, Workspace
from app.outbox_service import OutboxMessage
from app.telephony.models import OutboxEvent
from app.worker_service import claim_worker_maintenance_scope


ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
SUPERUSER_URL = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and SUPERUSER_URL and WORKER_URL),
    reason="Requires the dedicated admin and agency_os_worker PostgreSQL roles",
)


def test_worker_reads_artifact_metadata_only_through_exact_outbox_lease():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)

    suffix = uuid.uuid4().hex[:10]
    org = Organization(name=f"Artifact worker capability {suffix}")
    workspace_id = "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"
    cursor_id = "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzy"
    worker_id = f"artifact-worker-{suffix}"
    artifact_id = None
    event_id = None
    org_id = None
    capability = None
    scoped_factory = None

    try:
        with Admin() as db:
            db.add(org)
            db.flush()
            org_id = org.id
            workspace = Workspace(
                id=workspace_id,
                org_id=org.id,
                name=f"Artifact worker workspace {suffix}",
            )
            db.add(workspace)
            db.flush()
            artifact = Artifact(
                org_id=org.id,
                workspace_id=workspace.id,
                scope_type="workspace",
                scope_id=workspace.id,
                status="quarantined",
                classification="synthetic",
                storage_provider="private-test",
                object_key=f"{org.id}/{workspace.id}/pending",
                object_version="object-generation-1",
                original_filename="evidence.txt",
                media_type="text/plain",
                byte_size=128,
                sha256="a" * 64,
                created_by_principal="test:artifact-worker",
            )
            db.add(artifact)
            db.flush()
            artifact.object_key = f"{org.id}/{workspace.id}/{artifact.id}"
            event = enqueue_artifact_operation(
                db,
                org_id=org.id,
                workspace_id=workspace.id,
                artifact_id=artifact.id,
                operation="scan",
                request_key=f"scan-{suffix}",
            )
            event.status = "processing"
            event.attempts = 1
            event.claimed_by = worker_id
            event.lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
            artifact_id = artifact.id
            event_id = event.id
            db.commit()

        # The worker role has no direct artifact-table grant, even when it
        # supplies forged tenant GUCs and knows the exact artifact identifier.
        with Worker() as db:
            has_select = db.execute(text(
                "SELECT has_table_privilege(current_user, 'public.artifacts', 'SELECT')"
            )).scalar_one()
            assert has_select is False
            with pytest.raises(DBAPIError):
                db.execute(
                    text("SELECT id FROM public.artifacts WHERE id = :artifact_id"),
                    {"artifact_id": artifact_id},
                ).all()
            db.rollback()

        # The database chooses the only workspace after this high-water cursor.
        with Worker() as db:
            capability = claim_worker_maintenance_scope(
                db, worker_id=worker_id, after_workspace_id=cursor_id,
                lease_seconds=120,
            )
            db.commit()
        assert capability is not None
        assert capability.org_id == org_id
        assert capability.workspace_id == workspace_id

        scoped_factory = scoped_worker_workspace_session_factory(capability, Worker)
        message = OutboxMessage(
            id=event_id,
            org_id=org_id,
            workspace_id=workspace_id,
            event_type="artifact.scan.requested",
            schema_version=1,
            aggregate_type="artifact",
            aggregate_id=artifact_id,
            idempotency_key=f"artifact-op:{suffix}",
            payload={
                "artifact_id": artifact_id,
                "artifact_version": 2,
                "operation": "scan",
            },
            attempts=1,
        )

        with scoped_factory() as db:
            context = load_artifact_operation_context(db, message)
            db.commit()

        assert context.artifact_id == artifact_id
        assert context.operation == "scan"
        assert context.artifact_status == "scanning"
        assert context.object_key == f"{org_id}/{workspace_id}/{artifact_id}"
        assert context.object_version == "object-generation-1"
        assert context.sha256 == "a" * 64
        assert context.byte_size == 128
        assert context.outbox_event_id == event_id
        assert context.attempts == 1

        from app.artifact_worker import PostgresArtifactLifecycleRepository

        PostgresArtifactLifecycleRepository(scoped_factory).mark_scan_result(
            context,
            {
                "status": "clean",
                "scanner": "synthetic-test-scanner",
                "version": "1.0",
                "object_version": "object-generation-1",
                "sha256": "a" * 64,
                "byte_size": 128,
                "content_inspection_status": "inspected",
                "extracted_text": "sanitized synthetic artifact",
                "extracted_text_sha256": hashlib.sha256(b"sanitized synthetic artifact").hexdigest(),
                "redaction_counts": {},
                "content_parser": "utf8-text",
                "content_parser_version": "1",
            },
        )
        with Admin() as db:
            completed = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            assert completed.status == "available"
            assert completed.version == 3
            assert completed.scan_result == "clean"
            assert completed.scanner_sha256 == "a" * 64
            assert completed.scanner_byte_size == 128
            assert completed.content_inspection_status == "inspected"
            assert completed.extracted_text == "sanitized synthetic artifact"
            assert completed.extracted_text_sha256 == hashlib.sha256(
                b"sanitized synthetic artifact"
            ).hexdigest()
            assert completed.content_redaction_counts == {}
            scan_delivery = db.query(OutboxEvent).filter_by(id=event_id).one()
            assert scan_delivery.status == "published"
            assert scan_delivery.claimed_by is None
            assert scan_delivery.lease_expires_at is None
            db.rollback()

        # The delete completion RPC is separately bound to a new exact event
        # generation and verifies the same workspace capability.
        with Admin() as db:
            artifact = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            artifact.status = "deleting"
            artifact.version += 1
            delete_event = OutboxEvent(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type="artifact.delete.requested",
                schema_version=1,
                aggregate_type="artifact",
                aggregate_id=artifact_id,
                idempotency_key=f"artifact-delete:{suffix}",
                payload={
                    "artifact_id": artifact_id,
                    "artifact_version": artifact.version,
                    "operation": "delete",
                },
                status="processing",
                attempts=1,
                claimed_by=worker_id,
                lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            )
            db.add(delete_event)
            db.flush()
            delete_event_id = delete_event.id
            db.commit()

        # Once deletion is committed, neither a late legal hold nor a change
        # to the exact object generation may race the external delete.
        from sqlalchemy.exc import IntegrityError

        with Admin() as db:
            deleting = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            deleting.legal_hold = True
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        with Admin() as db:
            deleting = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            deleting.object_version = "replacement-generation"
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        delete_message = OutboxMessage(
            id=delete_event_id,
            org_id=org_id,
            workspace_id=workspace_id,
            event_type="artifact.delete.requested",
            schema_version=1,
            aggregate_type="artifact",
            aggregate_id=artifact_id,
            idempotency_key=f"artifact-delete:{suffix}",
            payload={
                "artifact_id": artifact_id,
                "artifact_version": 4,
                "operation": "delete",
            },
            attempts=1,
        )
        with scoped_factory() as db:
            delete_context = load_artifact_operation_context(db, delete_message)
            db.commit()
        PostgresArtifactLifecycleRepository(scoped_factory).mark_deleted(
            delete_context, "object-generation-1",
        )
        with Admin() as db:
            deleted = db.query(Artifact).filter_by(
                id=artifact_id, org_id=org_id, workspace_id=workspace_id,
            ).one()
            assert deleted.status == "deleted"
            assert deleted.version == 5
            assert deleted.content_inspection_status == "erased"
            assert deleted.extracted_text is None
            assert deleted.extracted_text_sha256 is None
            assert deleted.content_redaction_counts == {}
            delete_delivery = db.query(OutboxEvent).filter_by(id=delete_event_id).one()
            assert delete_delivery.status == "published"
            assert delete_delivery.claimed_by is None
            assert delete_delivery.lease_expires_at is None
            db.rollback()

        # A stale/reclaimed delivery must no longer be able to obtain metadata.
        with Admin() as db:
            row = db.query(OutboxEvent).filter_by(id=event_id).one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        with scoped_factory() as db:
            with pytest.raises(DBAPIError):
                load_artifact_operation_context(db, message)
            db.rollback()

    finally:
        if capability is not None and scoped_factory is not None:
            try:
                with scoped_factory() as db:
                    released = db.execute(text(
                        "SELECT agency_os_private.release_worker_maintenance_scope()"
                    )).scalar_one()
                    if released is True:
                        db.commit()
                    else:
                        db.rollback()
            except Exception:
                pass

        # Audit rows and their hash-chain records are append-only for normal
        # application/admin roles. This disposable CI database uses the
        # dedicated superuser URL to remove only this synthetic fixture.
        cleanup_engine = create_engine(SUPERUSER_URL, pool_pre_ping=True)
        try:
            with cleanup_engine.begin() as db:
                if artifact_id is not None and org_id is not None:
                    db.execute(text("""
                        DELETE FROM public.outbox_events
                        WHERE org_id = :org_id
                          AND workspace_id = :workspace_id
                          AND aggregate_type = 'artifact'
                          AND aggregate_id = :artifact_id
                    """), {
                        "org_id": org_id,
                        "workspace_id": workspace_id,
                        "artifact_id": artifact_id,
                    })
                if artifact_id is not None:
                    db.execute(text(
                        "DELETE FROM public.artifacts WHERE id = :artifact_id"
                    ), {"artifact_id": artifact_id})
                db.execute(text("""
                    DELETE FROM agency_os_private.worker_workspace_capabilities
                    WHERE workspace_id = :workspace_id AND worker_id = :worker_id
                """), {"workspace_id": workspace_id, "worker_id": worker_id})
                if org_id is not None:
                    db.execute(text("""
                        DELETE FROM agency_os_private.audit_event_chain_heads
                        WHERE org_id = :org_id
                    """), {"org_id": org_id})
                    db.execute(text("""
                        DELETE FROM agency_os_private.audit_event_chain
                        WHERE org_id = :org_id
                    """), {"org_id": org_id})
                    db.execute(text(
                        "DELETE FROM public.audit_events WHERE org_id = :org_id"
                    ), {"org_id": org_id})
                    db.execute(text(
                        "DELETE FROM public.workspaces WHERE id = :workspace_id"
                    ), {"workspace_id": workspace_id})
                    db.execute(text(
                        "DELETE FROM public.organizations WHERE id = :org_id"
                    ), {"org_id": org_id})
        finally:
            cleanup_engine.dispose()

        worker_engine.dispose()
        admin_engine.dispose()
