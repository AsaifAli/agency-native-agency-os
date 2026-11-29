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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import get_db
from app.machine_identity import authenticate_machine_token
from app.models import AuditEvent, Organization, User, Workspace
from app.outbox_observability_routes import router
from app.security_models import AgentSession, MachineIdentity, ToolInvocation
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
    other_identity_id = str(uuid.uuid4())
    workspace_id = f"monitor-ws-{suffix}"
    other_workspace_id = f"monitor-other-{suffix}"
    token_secret = uuid.uuid4().hex + uuid.uuid4().hex
    token = f"aos_mi_{identity_id}.{token_secret}"
    event_ids = []
    org_level_event_id = None

    try:
        with Admin() as db:
            founder = User(email=f"monitor-rls-{suffix}@test.local")
            org = Organization(name=f"Monitoring RLS {suffix}")
            other_org = Organization(name=f"Monitoring RLS Other {suffix}")
            db.add_all([founder, org, other_org])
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
            other_identity = MachineIdentity(
                id=other_identity_id,
                org_id=org.id,
                workspace_id=workspace.id,
                name="Unrelated same-workspace service identity",
                subject_type="service",
                subject_id=f"other-prometheus-{suffix}",
                token_hash=__import__("hashlib").sha256(
                    (token_secret + "-other").encode("utf-8")
                ).hexdigest(),
                token_prefix="aos_mi_other",
                scopes=["outbox:metrics:read"],
                allowed_data_classes=["synthetic"],
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                created_by_user_id=founder.id,
            )
            db.add_all([identity, other_identity])
            db.flush()

            session_a = AgentSession(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity.id,
                purpose="monitoring identity session",
                data_class="synthetic", status="active",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
            session_b = AgentSession(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=other_identity.id,
                purpose="unrelated same-workspace identity session",
                data_class="synthetic", status="active",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
            db.add_all([session_a, session_b])
            db.flush()
            invocation_a = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity.id, session_id=session_a.id,
                tool_key="test.synthetic", tool_version="1",
                idempotency_key=f"monitor-tool-a-{suffix}",
                request_hash="1" * 64, request_payload={"synthetic": True},
                result={"ok": True}, status="succeeded",
            )
            invocation_b = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=other_identity.id, session_id=session_b.id,
                tool_key="test.synthetic", tool_version="1",
                idempotency_key=f"monitor-tool-b-{suffix}",
                request_hash="2" * 64, request_payload={"synthetic": True},
                result={"ok": True}, status="succeeded",
            )
            # A malformed row cannot cross identity boundaries by pointing
            # at this identity's session while naming another identity.
            invocation_mismatch = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=other_identity.id, session_id=session_a.id,
                tool_key="test.synthetic", tool_version="1",
                idempotency_key=f"monitor-tool-mismatch-{suffix}",
                request_hash="3" * 64, request_payload={"synthetic": True},
                result={"ok": True}, status="succeeded",
            )
            db.add_all([invocation_a, invocation_b])
            db.flush()
            # The composite identity/session FK rejects cross-identity binding
            # before RLS can ever expose or hide the malformed invocation.
            with pytest.raises(IntegrityError):
                with db.begin_nested():
                    db.add(invocation_mismatch)
                    db.flush()
            session_a_id = session_a.id
            session_b_id = session_b.id
            invocation_a_id = invocation_a.id
            invocation_b_id = invocation_b.id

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
            org_level_event = OutboxEvent(
                org_id=org.id,
                workspace_id=None,
                event_type="monitoring.org_level.synthetic",
                schema_version=1,
                aggregate_type="monitoring_test",
                aggregate_id=str(uuid.uuid4()),
                idempotency_key=f"monitor-org-level-{suffix}",
                payload={"synthetic": True, "private": "org-level-payload"},
                status="published",
                attempts=1,
            )
            cross_org_event = OutboxEvent(
                org_id=other_org.id,
                workspace_id=None,
                event_type="monitoring.cross_org.synthetic",
                schema_version=1,
                aggregate_type="monitoring_test",
                aggregate_id=str(uuid.uuid4()),
                idempotency_key=f"monitor-cross-org-{suffix}",
                payload={"synthetic": True, "private": "cross-org-payload"},
                status="dead_letter",
                attempts=1,
            )
            db.add_all([
                target_event, neighbor_event, org_level_event, cross_org_event,
            ])
            db.flush()
            org_id = org.id
            event_ids = [
                target_event.id, neighbor_event.id,
                org_level_event.id, cross_org_event.id,
            ]
            org_level_event_id = org_level_event.id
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
            visible_identities = db.query(MachineIdentity.id).all()
            assert [row[0] for row in visible_identities] == [identity_id]
            visible_sessions = db.query(AgentSession.id).all()
            assert [row[0] for row in visible_sessions] == [session_a_id]
            visible_invocations = db.query(ToolInvocation.id).all()
            assert [row[0] for row in visible_invocations] == [invocation_a_id]
            assert session_a_id != session_b_id
            assert invocation_a_id != invocation_b_id
            # Organization-level rows are shared within the identity's org;
            # other workspace rows and every other organization's rows are hidden.
            assert {row.id for row in visible} == {event_ids[0], org_level_event_id}
            assert all(
                row.workspace_id in (None, workspace_id) for row in visible
            )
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
            stored_identity.revoked_at = datetime.now(timezone.utc)
            db.commit()

        revoked_response = client.get(
            f"/v1/monitoring/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert revoked_response.status_code == 401

    finally:
        # Synthetic test rows are removed through the privileged test role.
        if org_id is not None:
            with Admin() as db:
                if event_ids:
                    db.query(OutboxEvent).filter(
                        OutboxEvent.id.in_(event_ids)
                    ).delete(synchronize_session=False)
                db.commit()
            # The successful scrape emits append-only audit evidence. Retain
            # the synthetic organization/workspaces/user/identity rather than
            # bypassing the audit-chain retention contract during cleanup.
        app_engine.dispose()
        admin_engine.dispose()
