"""PostgreSQL RLS integration proof for workspace-bound outbox monitoring.

The test uses the dedicated migrator and application roles configured by CI.
SQLite tests cannot establish PostgreSQL row-level security behavior.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import get_db, set_rls_context
from app.machine_identity import authenticate_machine_token
from app.models import AuditEvent, Organization, User, Workspace
from app.outbox_observability_routes import router
from app.security_models import MachineIdentity
from app.telephony.models import OutboxEvent


ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL),
    reason="Requires dedicated PostgreSQL migrator and agency_os_app role URLs",
)


def test_monitoring_metrics_are_workspace_scoped_under_postgres_rls():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, autoflush=False, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)

    suffix = uuid.uuid4().hex[:10]
    org_id = None
    identity_id = str(uuid.uuid4())
    workspace_id = f"monitor-ws-{suffix}"
    other_workspace_id = f"monitor-other-{suffix}"
    token_secret = uuid.uuid4().hex + uuid.uuid4().hex
    token = f"aos_mi_{identity_id}.{token_secret}"
    event_ids = []

    try:
        with Admin() as db:
            founder = User(email=f"monitor-rls-{suffix}@test.local")
            org = Organization(name=f"Monitoring RLS {suffix}")
            db.add_all([founder, org])
            db.flush()
            workspace = Workspace(
                id=workspace_id, org_id=org.id, name="Monitoring target",
            )
            other_workspace = Workspace(
                id=other_workspace_id, org_id=org.id, name="Monitoring neighbor",
            )
            db.add_all([workspace, other_workspace])
            db.flush()

            identity = MachineIdentity(
                id=identity_id,
                org_id=org.id,
                workspace_id=workspace.id,
                name="PostgreSQL monitoring integration",
                subject_type="service",
                subject_id="prometheus-postgres-test",
                token_hash=__import__("hashlib").sha256(
                    token_secret.encode("utf-8")
                ).hexdigest(),
                token_prefix="aos_mi_test",
                scopes=["outbox:metrics:read"],
                allowed_data_classes=["synthetic"],
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                created_by_user_id=founder.id,
            )
            db.add(identity)

            target_event = OutboxEvent(
                org_id=org.id,
                workspace_id=workspace.id,
                event_type="monitoring.synthetic",
                schema_version=1,
                aggregate_type="monitoring_test",
                aggregate_id=str(uuid.uuid4()),
                idempotency_key=f"monitor-target-{suffix}",
                payload={"synthetic": True, "private": "target-payload"},
                status="pending",
                attempts=0,
            )
            neighbor_event = OutboxEvent(
                org_id=org.id,
                workspace_id=other_workspace.id,
                event_type="monitoring.synthetic",
                schema_version=1,
                aggregate_type="monitoring_test",
                aggregate_id=str(uuid.uuid4()),
                idempotency_key=f"monitor-neighbor-{suffix}",
                payload={"synthetic": True, "private": "neighbor-payload"},
                status="dead_letter",
                attempts=1,
            )
            db.add_all([target_event, neighbor_event])
            db.flush()
            org_id = org.id
            event_ids = [target_event.id, neighbor_event.id]
            db.commit()

        # Exercise the actual route using the restricted application DB role.
        app = FastAPI()
        app.include_router(router)

        def override_db():
            session = App()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        client = TestClient(app)
        response = client.get(
            f"/v1/monitoring/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200, response.text
        assert 'agency_os_outbox_events{status="pending"} 1' in response.text
        assert 'agency_os_outbox_events{status="dead_letter"} 0' in response.text
        assert "target-payload" not in response.text
        assert "neighbor-payload" not in response.text
        assert f"monitor-neighbor-{suffix}" not in response.text

        # Independently prove the database policy filters rows even when the
        # application query does not add an org/workspace WHERE clause.
        with App() as db:
            principal = authenticate_machine_token(f"Bearer {token}", db)
            visible = db.query(OutboxEvent).all()
            assert principal.identity.id == identity_id
            assert len(visible) == 1
            assert visible[0].workspace_id == workspace_id
            assert visible[0].id == event_ids[0]
            db.rollback()

        # A successful scrape must leave its audit record in the same workspace.
        with Admin() as db:
            audit = db.query(AuditEvent).filter_by(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type="machine_identity.metrics_scraped",
                resource_id=identity_id,
            ).one()
            assert audit.actor_user_id is None
            stored_identity = db.get(MachineIdentity, identity_id)
            assert stored_identity.last_used_at is not None

    finally:
        # Synthetic test rows are removed through the privileged test role.
        if org_id is not None:
            with Admin() as db:
                db.query(AuditEvent).filter(
                    AuditEvent.org_id == org_id,
                    AuditEvent.event_type == "machine_identity.metrics_scraped",
                    AuditEvent.resource_id == identity_id,
                ).delete(synchronize_session=False)
                if event_ids:
                    db.query(OutboxEvent).filter(
                        OutboxEvent.id.in_(event_ids)
                    ).delete(synchronize_session=False)
                db.query(MachineIdentity).filter_by(id=identity_id).delete(
                    synchronize_session=False
                )
                db.query(Workspace).filter(
                    Workspace.id.in_([workspace_id, other_workspace_id])
                ).delete(synchronize_session=False)
                db.query(User).filter(
                    User.email == f"monitor-rls-{suffix}@test.local"
                ).delete(synchronize_session=False)
                db.query(Organization).filter_by(id=org_id).delete(
                    synchronize_session=False
                )
                db.commit()
        app_engine.dispose()
        admin_engine.dispose()
