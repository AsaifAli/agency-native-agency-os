"""Machine credential issuance, authentication and session authorization primitives."""
from __future__ import annotations
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session
from app.db import get_db, set_rls_context
from app.audit import record_event
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.security_models import (
    AgentSession, MachineIdentity, ClientRuntimeAuthorization,
    MachineSessionCredential,
)

TOKEN_PREFIX = "aos_mi_"
ALLOWED_SUBJECT_TYPES = {"agent", "worker", "service"}
ALLOWED_DATA_CLASSES = {"synthetic", "public"}

@dataclass(frozen=True)
class MachinePrincipal:
    identity: MachineIdentity

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

def _as_utc(value: datetime) -> datetime:
    # SQLite drops timezone metadata for DateTime(timezone=True); normalize reads.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

def _token_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()

def issue_machine_credential() -> tuple[str, str, str]:
    """Return raw secret, one-way digest and non-secret display prefix."""
    secret = secrets.token_urlsafe(32)
    return secret, _token_digest(secret), TOKEN_PREFIX + secret[:8]

def _require_enabled_agent_subject(
    db: Session, identity: MachineIdentity, *, lock: bool = False
) -> None:
    """Reject credentials bound to a disabled Agent.

    Initial bearer authentication performs a read-only check. Authoritative
    session/tool transactions request the row lock after locking the identity,
    preserving the lifecycle lock order.
    """
    if identity.subject_type != "agent":
        return
    from app.models import Agent

    query = db.query(Agent).filter_by(
        id=identity.subject_id,
        org_id=identity.org_id,
        workspace_id=identity.workspace_id,
    )
    if lock:
        # A prior read may have populated this identity-map entry. Refresh it
        # under the row lock so a concurrent disable cannot be hidden by stale
        # ORM state in the current transaction.
        query = query.with_for_update().populate_existing()
    agent = query.first()
    if agent is None or not agent.enabled:
        raise HTTPException(401, "Agent machine identity is no longer active")


def _require_active_agent_workforce_member(db: Session, identity: MachineIdentity) -> None:
    """Require one active workforce owner before an agent can create a session."""
    if identity.subject_type != "agent":
        return
    from app.workforce_models import WorkforceMember

    members = (
        db.query(WorkforceMember)
        .filter_by(
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            agent_id=identity.subject_id,
        )
        .order_by(WorkforceMember.id.asc())
        .with_for_update()
        .populate_existing()
        .all()
    )
    if (
        len(members) != 1
        or members[0].status != "active"
        or members[0].is_founder_reserved
    ):
        raise HTTPException(403, "Agent has no single active workforce assignment")


def authenticate_machine_token(authorization: str | None, db: Session) -> MachinePrincipal:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Machine bearer token required")
    token = authorization.removeprefix("Bearer ").strip()
    if len(token) > 512 or not token.startswith(TOKEN_PREFIX) or "." not in token:
        raise HTTPException(401, "Invalid machine credential")
    identity_id, secret = token[len(TOKEN_PREFIX):].split(".", 1)
    if not identity_id or len(identity_id) > 36 or not secret or len(secret) > 256:
        raise HTTPException(401, "Invalid machine credential")
    set_rls_context(db, machine_identity_lookup_id=identity_id)
    identity = db.query(MachineIdentity).filter(MachineIdentity.id == identity_id).first()
    if identity is None or identity.revoked_at is not None:
        raise HTTPException(401, "Invalid or revoked machine credential")
    if _as_utc(identity.expires_at) <= _utcnow():
        raise HTTPException(401, "Machine credential expired")
    if not hmac.compare_digest(identity.token_hash, _token_digest(secret)):
        raise HTTPException(401, "Invalid machine credential")
    set_rls_context(db, machine_org_id=identity.org_id, machine_workspace_id=identity.workspace_id, machine_identity_lookup_id=identity.id)
    _require_enabled_agent_subject(db, identity)
    identity.last_used_at = _utcnow()
    return MachinePrincipal(identity=identity)

def get_machine_principal(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> MachinePrincipal:
    return authenticate_machine_token(authorization, db)

def _lock_active_identity(db: Session, principal: MachinePrincipal) -> MachineIdentity:
    identity = db.query(MachineIdentity).filter_by(
        id=principal.identity.id,
        org_id=principal.identity.org_id,
        workspace_id=principal.identity.workspace_id,
    ).with_for_update().populate_existing().first()
    if identity is None or identity.revoked_at is not None or _as_utc(identity.expires_at) <= _utcnow():
        raise HTTPException(401, "Machine credential is no longer active")
    _require_enabled_agent_subject(db, identity, lock=True)
    # populate_existing() refreshes authoritative state and overwrites the
    # unflushed timestamp set during token authentication. Record use again
    # after that refresh so the successful protected operation is persisted.
    identity.last_used_at = _utcnow()
    return identity

def create_agent_session(
    db: Session, principal: MachinePrincipal, *, purpose: str, data_class: str,
    ttl_seconds: int, client_runtime_authorization_id: str | None = None,
) -> AgentSession:
    """Create a bounded session; commercial access requires a live client grant."""
    identity = _lock_active_identity(db, principal)
    _require_active_agent_workforce_member(db, identity)
    now = _utcnow()
    identity_expiry = _as_utc(identity.expires_at)
    if "sessions:create" not in identity.scopes:
        raise HTTPException(403, "Machine identity cannot create sessions")
    grant = None
    client_id = None
    if data_class == "commercial":
        if not client_runtime_authorization_id or identity.subject_type != "agent":
            raise HTTPException(403, "Commercial sessions require a founder-approved client runtime authorization")
        grant = (
            db.query(ClientRuntimeAuthorization)
            .filter_by(
                id=client_runtime_authorization_id, org_id=identity.org_id,
                workspace_id=identity.workspace_id, machine_identity_id=identity.id,
                runtime="claude_managed_agents", data_class="commercial", revoked_at=None,
            )
            .with_for_update().populate_existing().first()
        )
        if grant is None or _as_utc(grant.expires_at) <= now:
            raise HTTPException(403, "Client runtime authorization is missing, expired, or revoked")
        from app.models import Agent
        agent = db.query(Agent).filter_by(
            id=identity.subject_id, org_id=identity.org_id,
            workspace_id=identity.workspace_id, enabled=True,
            runtime="claude_managed_agents",
        ).with_for_update().populate_existing().first()
        if agent is None:
            raise HTTPException(403, "Commercial runtime authorization requires an enabled Claude Managed Agents agent")
        client_id = grant.client_id
    elif data_class in ALLOWED_DATA_CLASSES:
        if client_runtime_authorization_id:
            raise HTTPException(422, "Client runtime authorization cannot be attached to a non-commercial session")
        if data_class not in identity.allowed_data_classes:
            raise HTTPException(403, "Data class is outside the machine identity grant")
    else:
        raise HTTPException(422, "Unsupported data class")
    if not 60 <= ttl_seconds <= 86400:
        raise HTTPException(422, "Session TTL must be between 60 and 86400 seconds")
    if not purpose or len(purpose.strip()) > 240:
        raise HTTPException(422, "A session purpose of at most 240 characters is required")
    try:
        safe_purpose, _ = sanitize_text(purpose.strip())
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Session purpose blocked by data-protection policy") from exc
    if not safe_purpose:
        raise HTTPException(422, "Session purpose is empty after data protection")
    if grant is not None:
        # The founder-approved purpose is authoritative; caller text cannot broaden it.
        safe_purpose = grant.purpose
    expires_at = min(now + timedelta(seconds=ttl_seconds), identity_expiry)
    if grant is not None:
        expires_at = min(expires_at, _as_utc(grant.expires_at))
    if expires_at <= now:
        raise HTTPException(401, "Machine credential or client authorization is expired")
    session = AgentSession(
        org_id=identity.org_id, workspace_id=identity.workspace_id,
        machine_identity_id=identity.id, purpose=safe_purpose,
        client_id=client_id,
        client_runtime_authorization_id=grant.id if grant is not None else None,
        data_class=data_class, status="active", created_at=now,
        last_seen_at=now, expires_at=expires_at,
    )
    db.add(session)
    db.flush()
    return session


def authorize_tool_session(db: Session, principal: MachinePrincipal, *, session_id: str, tool_key: str, data_class: str) -> AgentSession:
    """Revalidate identity, session and client grant on every tool invocation.

    Lock order is identity -> client grant -> session. Grant revocation uses
    grant -> sessions, so acquiring the grant before the session prevents a
    tool call and revocation from deadlocking while they invalidate each other.
    """
    identity = _lock_active_identity(db, principal)
    now = _utcnow()
    candidate = db.query(AgentSession).filter_by(
        id=session_id, org_id=identity.org_id,
        workspace_id=identity.workspace_id, machine_identity_id=identity.id,
    ).populate_existing().first()
    if candidate is None:
        raise HTTPException(404, "Session not found")
    candidate_binding = (
        candidate.data_class, candidate.client_id,
        candidate.client_runtime_authorization_id,
    )

    grant = None
    if candidate.data_class == "commercial":
        # Lock the grant before the session to match the revocation transaction.
        grant = db.query(ClientRuntimeAuthorization).filter_by(
            id=candidate.client_runtime_authorization_id,
            org_id=identity.org_id, workspace_id=identity.workspace_id,
            client_id=candidate.client_id, machine_identity_id=identity.id,
            runtime="claude_managed_agents", data_class="commercial", revoked_at=None,
        ).with_for_update().populate_existing().first()

    session = db.query(AgentSession).filter_by(
        id=session_id, org_id=identity.org_id,
        workspace_id=identity.workspace_id, machine_identity_id=identity.id,
    ).with_for_update().populate_existing().first()
    if session is None:
        raise HTTPException(404, "Session not found")
    if candidate_binding != (
        session.data_class, session.client_id,
        session.client_runtime_authorization_id,
    ):
        raise HTTPException(409, "Session authorization binding changed; create a new session")
    if session.status != "active" or _as_utc(session.expires_at) <= now:
        raise HTTPException(409, "Session is not active")
    if data_class != session.data_class:
        raise HTTPException(403, "Tool data class is outside the session grant")
    if data_class == "commercial":
        if (
            grant is None or grant.id != session.client_runtime_authorization_id
            or grant.client_id != session.client_id
            or _as_utc(grant.expires_at) <= now
            or session.client_id is None
            or _as_utc(session.expires_at) > _as_utc(grant.expires_at)
        ):
            raise HTTPException(403, "Client runtime authorization is missing, expired, or revoked")
    elif data_class in ALLOWED_DATA_CLASSES:
        if session.client_runtime_authorization_id is not None or session.client_id is not None:
            raise HTTPException(403, "Client-bound session cannot be reused outside its commercial scope")
        if data_class not in identity.allowed_data_classes:
            raise HTTPException(403, "Tool data class is outside the machine identity grant")
    else:
        raise HTTPException(422, "Unsupported data class")
    if not isinstance(tool_key, str) or not re.fullmatch(r"[a-z0-9_.-]{1,100}", tool_key):
        raise HTTPException(422, "Invalid tool key")
    if "tools:invoke" not in identity.scopes or f"tool:{tool_key}" not in identity.scopes:
        raise HTTPException(403, "Tool is not granted to this machine identity")
    session.last_seen_at = now
    identity.last_used_at = now
    return session


def expire_due_agent_sessions(db: Session, *, limit: int = 100) -> int:
    """Expire a bounded batch of sessions and audit each transition.

    Caller owns the transaction. Row locks make concurrent worker sweeps safe.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    now = _utcnow()
    rows = (
        db.query(AgentSession)
        .filter(AgentSession.status == "active", AgentSession.expires_at <= now)
        .order_by(AgentSession.expires_at.asc(), AgentSession.id.asc())
        .with_for_update(skip_locked=True)
        .populate_existing()
        .limit(limit)
        .all()
    )
    session_ids = [session.id for session in rows]
    credentials_by_session: dict[str, list[MachineSessionCredential]] = {}
    if session_ids:
        session_scopes = {
            session.id: (session.org_id, session.workspace_id)
            for session in rows
        }
        credentials = (
            db.query(MachineSessionCredential)
            .filter(MachineSessionCredential.session_id.in_(session_ids))
            .order_by(
                MachineSessionCredential.session_id.asc(),
                MachineSessionCredential.credential_version.asc(),
                MachineSessionCredential.id.asc(),
            )
            .with_for_update()
            .all()
        )
        for credential in credentials:
            if session_scopes.get(credential.session_id) != (
                credential.org_id, credential.workspace_id,
            ):
                continue
            credentials_by_session.setdefault(credential.session_id, []).append(credential)

    for session in rows:
        session.status = "expired"
        session.ended_at = now
        revoked_credentials = 0
        cleanup_queued = 0
        cleanup_manual_review = 0
        for credential in credentials_by_session.get(session.id, []):
            if credential.revoked_at is None:
                credential.revoked_at = now
                credential.revocation_reason = "agent_session_expired"
                revoked_credentials += 1
            # Repair a partially completed local transition without claiming
            # that provider-side archival has already happened.
            if credential.provider_credential_status == "active":
                if credential.provider_vault_id and credential.provider_credential_id:
                    credential.provider_credential_status = "delete_pending"
                    cleanup_queued += 1
                else:
                    credential.provider_credential_status = "failed"
                    credential.provider_cleanup_manual_review_at = now
                    credential.provider_cleanup_last_error_code = "PROVIDER_REFERENCE_INCOMPLETE"
                    cleanup_manual_review += 1
        record_event(
            db, session.org_id, None, "agent_session.expired",
            "agent_session", session.id, session.workspace_id,
            {
                "machine_identity_id": session.machine_identity_id,
                "reason_code": "SESSION_TTL_EXPIRED",
                "session_credentials_revoked": revoked_credentials,
                "provider_cleanup_queued": cleanup_queued,
                "provider_cleanup_manual_review": cleanup_manual_review,
            },
        )
    if rows:
        db.flush()
    return len(rows)
