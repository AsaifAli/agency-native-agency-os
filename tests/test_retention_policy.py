from datetime import datetime, timedelta, timezone
import hashlib

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Artifact, AuditEvent, Organization, Workspace, User
from app.security_models import AgentSession, MachineIdentity, ToolInvocation
from app.retention import purge_due_retention_data


def _database():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    import app.models  # noqa: F401
    import app.security_models  # noqa: F401
    Base.metadata.create_all(engine)
    return engine


def test_retention_scrubs_old_session_metadata_and_tool_payloads_but_keeps_tombstones():
    engine = _database()
    now = datetime.now(timezone.utc)
    try:
        with Session(engine, expire_on_commit=False) as db:
            org = Organization(name="Retention test")
            db.add(org)
            db.flush()
            workspace = Workspace(org_id=org.id, name="Synthetic workspace")
            db.add(workspace)
            db.flush()
            identity = MachineIdentity(
                org_id=org.id, workspace_id=workspace.id, name="Synthetic agent",
                subject_type="agent", subject_id="agent-1", token_hash="a" * 64,
                token_prefix="aos_mi_test", scopes=[], allowed_data_classes=["synthetic"],
                expires_at=now + timedelta(days=365),
            )
            # Machine identities require a creator FK; use a minimal user fixture.
            user = User(email="retention@example.test")
            db.add(user)
            db.flush()
            identity.created_by_user_id = user.id
            db.add(identity)
            db.flush()
            old_session = AgentSession(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                purpose="Sensitive client-specific session description", data_class="synthetic",
                status="closed", created_at=now - timedelta(days=100),
                last_seen_at=now - timedelta(days=100), expires_at=now - timedelta(days=99),
                ended_at=now - timedelta(days=91),
            )
            recent_session = AgentSession(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                purpose="Keep this recent description", data_class="synthetic",
                status="closed", created_at=now - timedelta(days=20),
                last_seen_at=now - timedelta(days=20), expires_at=now - timedelta(days=19),
                ended_at=now - timedelta(days=10),
            )
            held_session = AgentSession(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                purpose="Legal hold protected session", data_class="synthetic",
                status="closed", created_at=now - timedelta(days=100),
                last_seen_at=now - timedelta(days=100), expires_at=now - timedelta(days=99),
                ended_at=now - timedelta(days=91), legal_hold=True,
            )
            db.add_all([old_session, recent_session, held_session])
            db.flush()
            invocation = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                session_id=old_session.id, tool_key="revenue.lookup", tool_version="1",
                idempotency_key="retention-idempotency-key",
                request_hash="b" * 64, request_payload={"email": "client@example.test"},
                result={"lead_id": "lead-1"}, status="succeeded",
                created_at=now - timedelta(days=200), finished_at=now - timedelta(days=181),
            )
            recent_invocation = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                session_id=recent_session.id, tool_key="revenue.lookup", tool_version="1",
                idempotency_key="recent-idempotency-key",
                request_hash="c" * 64, request_payload={"query": "recent"},
                result={"lead_id": "lead-2"}, status="succeeded",
                created_at=now - timedelta(days=20), finished_at=now - timedelta(days=10),
            )
            held_invocation = ToolInvocation(
                org_id=org.id, workspace_id=workspace.id, machine_identity_id=identity.id,
                session_id=held_session.id, tool_key="revenue.lookup", tool_version="1",
                idempotency_key="held-idempotency-key", request_hash="d" * 64,
                request_payload={"held": "preserve"}, result={"held": True},
                status="succeeded", created_at=now - timedelta(days=200),
                finished_at=now - timedelta(days=181), legal_hold=True,
            )
            db.add_all([invocation, recent_invocation, held_invocation])
            db.flush()
            old_session_id, recent_session_id, held_session_id = old_session.id, recent_session.id, held_session.id
            invocation_id, recent_invocation_id, held_invocation_id = invocation.id, recent_invocation.id, held_invocation.id

            result = purge_due_retention_data(
                db,
                limit=10,
                agent_session_days=90,
                tool_invocation_payload_days=180,
                now=now,
            )
            assert result == {"agent_sessions_scrubbed": 1, "tool_payloads_purged": 1, "artifact_extracted_content_purged": 0}
            db.commit()

            old_session = db.get(AgentSession, old_session_id)
            recent_session = db.get(AgentSession, recent_session_id)
            held_session = db.get(AgentSession, held_session_id)
            assert old_session.purpose == "[retained metadata]"
            assert old_session.metadata_purged_at is not None
            assert recent_session.purpose == "Keep this recent description"
            assert recent_session.metadata_purged_at is None
            assert held_session.purpose == "Legal hold protected session"
            assert held_session.metadata_purged_at is None

            invocation = db.get(ToolInvocation, invocation_id)
            recent_invocation = db.get(ToolInvocation, recent_invocation_id)
            held_invocation = db.get(ToolInvocation, held_invocation_id)
            assert invocation.request_payload == {}
            assert invocation.result is None
            assert invocation.payload_purged_at is not None
            assert invocation.idempotency_key == "retention-idempotency-key"
            assert invocation.request_hash == "b" * 64
            assert invocation.status == "succeeded"
            assert recent_invocation.request_payload == {"query": "recent"}
            assert recent_invocation.result == {"lead_id": "lead-2"}
            assert recent_invocation.payload_purged_at is None
            assert held_invocation.request_payload == {"held": "preserve"}
            assert held_invocation.result == {"held": True}
            assert held_invocation.payload_purged_at is None

            events = db.query(AuditEvent).filter(
                AuditEvent.event_type.in_((
                    "agent_session.metadata_purged",
                    "tool.invocation.payload_purged",
                ))
            ).all()
            assert {event.event_type for event in events} == {
                "agent_session.metadata_purged",
                "tool.invocation.payload_purged",
            }
            assert all(
                event.payload["reason_code"] in {
                    "AGENT_SESSION_RETENTION_ELAPSED",
                    "TOOL_PAYLOAD_RETENTION_ELAPSED",
                }
                for event in events
            )
    finally:
        engine.dispose()



def test_retention_scrubs_expired_extracted_artifact_text_but_preserves_legal_hold_and_original_artifact():
    engine = _database()
    now = datetime.now(timezone.utc)
    content = "Synthetic extracted text containing a test email user@example.test"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    try:
        with Session(engine, expire_on_commit=False) as db:
            org = Organization(name="Artifact retention test")
            db.add(org)
            db.flush()
            workspace = Workspace(org_id=org.id, name="Synthetic workspace")
            db.add(workspace)
            db.flush()

            expired = Artifact(
                org_id=org.id,
                workspace_id=workspace.id,
                scope_type="workspace",
                scope_id=workspace.id,
                status="rejected",
                classification="synthetic",
                storage_provider="pending",
                original_filename="synthetic.txt",
                media_type="text/plain",
                byte_size=10,
                created_by_principal="test:retention",
                content_inspection_status="inspected",
                extracted_text=content,
                extracted_text_sha256=digest,
                content_redaction_counts={"EMAIL": 1},
                content_parser="utf8",
                content_parser_version="1",
                content_inspected_at=now - timedelta(days=91),
            )
            recent = Artifact(
                org_id=org.id,
                workspace_id=workspace.id,
                scope_type="workspace",
                scope_id=workspace.id,
                status="rejected",
                classification="synthetic",
                storage_provider="pending",
                original_filename="recent.txt",
                media_type="text/plain",
                byte_size=10,
                created_by_principal="test:retention",
                content_inspection_status="inspected",
                extracted_text="Recent text",
                extracted_text_sha256=hashlib.sha256(b"Recent text").hexdigest(),
                content_redaction_counts={},
                content_parser="utf8",
                content_parser_version="1",
                content_inspected_at=now - timedelta(days=30),
            )
            short_retention = Artifact(
                org_id=org.id,
                workspace_id=workspace.id,
                scope_type="workspace",
                scope_id=workspace.id,
                status="rejected",
                classification="synthetic",
                storage_provider="pending",
                original_filename="short-retention.txt",
                media_type="text/plain",
                byte_size=10,
                created_by_principal="test:retention",
                retention_until=now - timedelta(days=1),
                content_inspection_status="inspected",
                extracted_text="Early expiry text",
                extracted_text_sha256=hashlib.sha256(b"Early expiry text").hexdigest(),
                content_redaction_counts={},
                content_parser="utf8",
                content_parser_version="1",
                content_inspected_at=now - timedelta(days=30),
            )
            held = Artifact(
                org_id=org.id,
                workspace_id=workspace.id,
                scope_type="workspace",
                scope_id=workspace.id,
                status="rejected",
                classification="synthetic",
                storage_provider="pending",
                original_filename="held.txt",
                media_type="text/plain",
                byte_size=10,
                created_by_principal="test:retention",
                legal_hold=True,
                content_inspection_status="inspected",
                extracted_text="Legal hold text",
                extracted_text_sha256=hashlib.sha256(b"Legal hold text").hexdigest(),
                content_redaction_counts={},
                content_parser="utf8",
                content_parser_version="1",
                content_inspected_at=now - timedelta(days=91),
            )
            db.add_all([expired, held, recent, short_retention])
            db.flush()
            expired_id, held_id, recent_id, short_retention_id = expired.id, held.id, recent.id, short_retention.id

            result = purge_due_retention_data(db, limit=10, now=now)
            assert result["artifact_extracted_content_purged"] == 2
            db.commit()

            expired = db.get(Artifact, expired_id)
            held = db.get(Artifact, held_id)
            recent = db.get(Artifact, recent_id)
            short_retention = db.get(Artifact, short_retention_id)
            assert expired.content_inspection_status == "erased"
            assert expired.extracted_text is None
            assert expired.extracted_text_sha256 is None
            assert expired.content_redaction_counts == {}
            assert expired.content_parser is None
            assert expired.content_parser_version is None
            # Retention scrubbing is not physical object deletion or a lifecycle transition.
            assert expired.status == "rejected"
            assert expired.content_inspected_at.date() == (now - timedelta(days=91)).date()
            assert held.content_inspection_status == "inspected"
            assert held.extracted_text == "Legal hold text"
            assert recent.content_inspection_status == "inspected"
            assert recent.extracted_text == "Recent text"
            assert short_retention.content_inspection_status == "erased"
            assert short_retention.extracted_text is None

            event = db.query(AuditEvent).filter_by(
                event_type="artifact.extracted_content.purged",
                resource_id=expired_id,
            ).one()
            assert event.payload == {"reason_code": "ARTIFACT_CONTENT_RETENTION_ELAPSED"}
    finally:
        engine.dispose()
