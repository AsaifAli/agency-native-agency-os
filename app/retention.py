"""Bounded workspace-scoped retention scrubbing for payloads and derived artifact text.

Identity, idempotency, source objects, scan evidence and audit records remain
durable. Descriptive payloads and extracted-text copies are scrubbed by policy.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, text
from sqlalchemy.orm import Session

from app.audit import record_event
from app.models import Artifact
from app.security_models import AgentSession, ToolInvocation


def purge_due_retention_data(
    db: Session,
    *,
    limit: int = 100,
    agent_session_days: int = 90,
    tool_invocation_payload_days: int = 180,
    artifact_extracted_text_days: int = 90,
    now: datetime | None = None,
) -> dict[str, int]:
    """Scrub old terminal-session descriptions and completed invocation payloads.

    The caller must provide a workspace-scoped worker or authorized human
    session. It never deletes source rows, idempotency keys, source object bytes,
    scan evidence or audit records. Artifact-derived text and its digest are
    cleared after the configured age from inspection, except under legal hold.
    Each table is independently bounded by limit.
    """
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if not 1 <= agent_session_days <= 3650:
        raise ValueError("agent_session_days must be between 1 and 3650")
    if not 1 <= tool_invocation_payload_days <= 3650:
        raise ValueError("tool_invocation_payload_days must be between 1 and 3650")
    if not 1 <= artifact_extracted_text_days <= 3650:
        raise ValueError("artifact_extracted_text_days must be between 1 and 3650")

    now = now or datetime.now(timezone.utc)
    session_cutoff = now - timedelta(days=agent_session_days)
    invocation_cutoff = now - timedelta(days=tool_invocation_payload_days)
    artifact_content_cutoff = now - timedelta(days=artifact_extracted_text_days)

    sessions = (
        db.query(AgentSession)
        .filter(
            AgentSession.status.in_(("cancelled", "expired", "closed")),
            AgentSession.ended_at.is_not(None),
            AgentSession.ended_at <= session_cutoff,
            AgentSession.metadata_purged_at.is_(None),
            AgentSession.legal_hold.is_(False),
        )
        .order_by(AgentSession.ended_at.asc(), AgentSession.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    for session in sessions:
        session.purpose = "[retained metadata]"
        session.metadata_purged_at = now
        record_event(
            db, session.org_id, None, "agent_session.metadata_purged",
            "agent_session", session.id, session.workspace_id,
            {
                "machine_identity_id": session.machine_identity_id,
                "reason_code": "AGENT_SESSION_RETENTION_ELAPSED",
            },
        )

    invocations = (
        db.query(ToolInvocation)
        .filter(
            ToolInvocation.finished_at.is_not(None),
            ToolInvocation.finished_at <= invocation_cutoff,
            ToolInvocation.payload_purged_at.is_(None),
            ToolInvocation.legal_hold.is_(False),
        )
        .order_by(ToolInvocation.finished_at.asc(), ToolInvocation.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    for invocation in invocations:
        invocation.request_payload = {}
        invocation.result = None
        invocation.payload_purged_at = now
        record_event(
            db, invocation.org_id, None, "tool.invocation.payload_purged",
            "tool_invocation", invocation.id, invocation.workspace_id,
            {
                "machine_identity_id": invocation.machine_identity_id,
                "session_id": invocation.session_id,
                "tool_key": invocation.tool_key,
                "reason_code": "TOOL_PAYLOAD_RETENTION_ELAPSED",
            },
        )

    if db.get_bind().dialect.name == "postgresql":
        # Artifact rows intentionally deny direct worker table access. The
        # SECURITY DEFINER RPC enforces one live workspace capability and
        # returns only the identifiers needed for audit records.
        purged_artifacts = db.execute(
            text("""
                SELECT artifact_id, org_id, workspace_id
                FROM agency_os_private.purge_expired_artifact_extracted_content(
                    :limit, :age_days
                )
            """),
            {"limit": limit, "age_days": artifact_extracted_text_days},
        ).mappings().all()
        for artifact in purged_artifacts:
            record_event(
                db, artifact["org_id"], None, "artifact.extracted_content.purged",
                "artifact", artifact["artifact_id"], artifact["workspace_id"],
                {"reason_code": "ARTIFACT_CONTENT_RETENTION_ELAPSED"},
            )
        artifact_count = len(purged_artifacts)
    else:
        artifacts = (
            db.query(Artifact)
            .filter(
                Artifact.content_inspected_at.is_not(None),
                or_(
                    Artifact.content_inspected_at <= artifact_content_cutoff,
                    and_(
                        Artifact.retention_until.is_not(None),
                        Artifact.retention_until <= now,
                    ),
                ),
                Artifact.legal_hold.is_(False),
                Artifact.content_inspection_status == "inspected",
                Artifact.extracted_text.is_not(None),
            )
            .order_by(Artifact.content_inspected_at.asc(), Artifact.id.asc())
            .with_for_update(skip_locked=True)
            .limit(limit)
            .all()
        )
        for artifact in artifacts:
            # Keep artifact identity, object bytes, scan evidence, retention date,
            # and lifecycle state. Only the derived text copy is erased.
            artifact.content_inspection_status = "erased"
            artifact.extracted_text = None
            artifact.extracted_text_sha256 = None
            artifact.content_redaction_counts = {}
            artifact.content_parser = None
            artifact.content_parser_version = None
            record_event(
                db, artifact.org_id, None, "artifact.extracted_content.purged",
                "artifact", artifact.id, artifact.workspace_id,
                {"reason_code": "ARTIFACT_CONTENT_RETENTION_ELAPSED"},
            )
        artifact_count = len(artifacts)

    if sessions or invocations or artifact_count:
        db.flush()
    return {
        "agent_sessions_scrubbed": len(sessions),
        "tool_payloads_purged": len(invocations),
        "artifact_extracted_content_purged": artifact_count,
    }
