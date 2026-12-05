"""Founder-governed machine identity and machine-session API."""
from datetime import datetime, timedelta, timezone
from pydantic import BaseModel, Field, field_validator, model_validator
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import Principal, get_principal, require_founder_authority, require_workspace_access_from_context
from app.action_policy import (
    require_approved_action, machine_identity_provision_resource_id,
    machine_identity_revocation_resource_id, client_runtime_authorization_resource_id,
)
from app.audit import record_event
from app.db import get_db
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.machine_identity import (
    ALLOWED_DATA_CLASSES, ALLOWED_SUBJECT_TYPES, MachinePrincipal,
    create_agent_session, get_machine_principal, issue_machine_credential,
)
from app.models import Agent, Workspace
from app.domain_models import Client
from app.security_models import AgentSession, MachineIdentity, MachineSessionCredential, ClientRuntimeAuthorization
from app.session_credentials import MCPVaultCapacityError, issue_session_credential

router = APIRouter(tags=["machine-security"])


def _utc_datetime(value: datetime) -> datetime:
    """Normalize database timestamps (SQLite may return naive values) before comparisons."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class MachineIdentityCreate(BaseModel):
    workspace_id: str
    name: str = Field(min_length=2, max_length=160)
    subject_type: str
    subject_id: str = Field(min_length=1, max_length=36)
    scopes: list[str] = Field(default_factory=list, max_length=40)
    allowed_data_classes: list[str] = Field(default_factory=lambda: ["synthetic"], min_length=1, max_length=5)
    ttl_days: int = Field(default=30, ge=1, le=90)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Machine identity name must contain at least two non-space characters")
        return value

    @field_validator("subject_type")
    @classmethod
    def validate_subject_type(cls, value):
        if value not in ALLOWED_SUBJECT_TYPES:
            raise ValueError("Unsupported machine identity subject type")
        return value

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, values):
        import re
        allowed = {"sessions:create", "tools:invoke", "outbox:metrics:read"}
        if any(not isinstance(v, str) or not v or len(v) > 120 for v in values):
            raise ValueError("Invalid machine identity scope")
        if len(set(values)) != len(values) or any(
            v not in allowed and not re.fullmatch(r"tool:[a-z0-9_.-]{1,100}", v)
            for v in values
        ):
            raise ValueError("Unsupported or duplicate machine identity scope")
        return values

    @field_validator("allowed_data_classes")
    @classmethod
    def validate_data_classes(cls, values):
        if len(set(values)) != len(values) or any(v not in {"synthetic", "public"} for v in values):
            raise ValueError("Only synthetic and public data grants are currently enabled")
        return values

    @model_validator(mode="after")
    def validate_monitoring_identity(self):
        if "outbox:metrics:read" in self.scopes:
            if (
                self.subject_type != "service"
                or set(self.scopes) != {"outbox:metrics:read"}
                or self.ttl_days > 7
                or self.allowed_data_classes != ["synthetic"]
            ):
                raise ValueError(
                    "Monitoring identities must be service-only, synthetic-only, "
                    "have no other scopes, and expire within seven days"
                )
        return self


class MachineSessionCreate(BaseModel):
    purpose: str = Field(min_length=2, max_length=240)
    data_class: str = "synthetic"
    client_runtime_authorization_id: str | None = None
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)


class MachineSessionCredentialCreate(BaseModel):
    ttl_seconds: int = Field(default=900, ge=60, le=3600)


@router.post("/v1/orgs/{org_id}/machine-identities", status_code=201)
def create_machine_identity(
    org_id: str,
    body: MachineIdentityCreate,
    approval_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, body.workspace_id, db)
    if body.subject_type == "agent":
        subject = db.query(Agent).filter_by(id=body.subject_id, org_id=org_id, workspace_id=body.workspace_id).first()
        if subject is None:
            raise HTTPException(404, "Agent not found")
        if not subject.enabled:
            raise HTTPException(409, "Agent must be enabled before provisioning a machine identity")
    expected_payload = {
        "operation": "create",
        "name": body.name,
        "subject_type": body.subject_type,
        "subject_id": body.subject_id,
        "scopes": sorted(body.scopes),
        "allowed_data_classes": sorted(body.allowed_data_classes),
        "ttl_days": body.ttl_days,
    }
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id,
        workspace_id=body.workspace_id, action_type="security.permission.change",
        resource_id=machine_identity_provision_resource_id(
            body.workspace_id, body.subject_type, body.subject_id, body.name,
        ), actor_user_id=principal.user.id,
        expected_request_payload=expected_payload,
    )
    raw_secret, digest, _ = issue_machine_credential()
    identity = MachineIdentity(
        org_id=org_id, workspace_id=body.workspace_id, name=body.name.strip(),
        subject_type=body.subject_type, subject_id=body.subject_id,
        token_hash=digest, token_prefix="pending",
        scopes=body.scopes, allowed_data_classes=body.allowed_data_classes,
        expires_at=datetime.now(timezone.utc) + timedelta(days=body.ttl_days),
        created_by_user_id=principal.user.id,
    )
    db.add(identity)
    db.flush()
    identity.token_prefix = f"aos_mi_{identity.id}."
    record_event(
        db, org_id, principal.user.id, "machine_identity.created",
        "machine_identity", identity.id, body.workspace_id,
        {"subject_type": identity.subject_type, "scopes": identity.scopes,
         "allowed_data_classes": identity.allowed_data_classes, "token_prefix": identity.token_prefix},
    )
    db.commit()
    return {
        "id": identity.id, "name": identity.name, "workspace_id": identity.workspace_id,
        "subject_type": identity.subject_type, "subject_id": identity.subject_id,
        "scopes": identity.scopes, "allowed_data_classes": identity.allowed_data_classes,
        "expires_at": identity.expires_at, "token": f"aos_mi_{identity.id}.{raw_secret}",
        "warning": "The credential is shown once. Store it in a secret manager; it cannot be retrieved again.",
    }


@router.post("/v1/orgs/{org_id}/machine-identities/{identity_id}/revoke")
def revoke_machine_identity(
    org_id: str, identity_id: str, workspace_id: str, approval_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, workspace_id, db)
    identity = db.query(MachineIdentity).filter_by(
        id=identity_id, org_id=org_id, workspace_id=workspace_id
    ).with_for_update().first()
    if identity is None:
        raise HTTPException(404, "Machine identity not found")
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id,
        workspace_id=workspace_id, action_type="security.permission.change",
        resource_id=machine_identity_revocation_resource_id(identity.id),
        actor_user_id=principal.user.id,
        expected_request_payload={"operation": "revoke", "machine_identity_id": identity.id},
    )
    now = datetime.now(timezone.utc)
    if identity.revoked_at is None:
        identity.revoked_at = now

    # Revoke identity-bound client grants before sessions, matching the
    # authorization path's identity -> grant -> session lock order.
    client_grants = (
        db.query(ClientRuntimeAuthorization)
        .filter_by(
            org_id=org_id, workspace_id=workspace_id,
            machine_identity_id=identity.id, revoked_at=None,
        )
        .order_by(ClientRuntimeAuthorization.id.asc())
        .with_for_update()
        .all()
    )
    for grant in client_grants:
        grant.revoked_at = now
        grant.revoked_by_user_id = principal.user.id
        grant.revocation_reason = "machine_identity_revoked"

    # Lock sessions before their child credentials. This matches the session
    # lifecycle's identity -> grant -> session -> credential ordering and makes
    # a repeated revoke repair credentials left by an interrupted attempt.
    sessions = (
        db.query(AgentSession)
        .filter_by(
            org_id=org_id, workspace_id=workspace_id,
            machine_identity_id=identity.id,
        )
        .order_by(AgentSession.id.asc())
        .with_for_update()
        .all()
    )
    session_ids = [session.id for session in sessions]
    cancelled_sessions = 0
    for session in sessions:
        if session.status == "active":
            session.status = "cancelled"
            session.ended_at = now
            cancelled_sessions += 1

    credentials = []
    if session_ids:
        credentials = (
            db.query(MachineSessionCredential)
            .filter(
                MachineSessionCredential.org_id == org_id,
                MachineSessionCredential.workspace_id == workspace_id,
                MachineSessionCredential.machine_identity_id == identity.id,
                MachineSessionCredential.session_id.in_(session_ids),
                MachineSessionCredential.revoked_at.is_(None),
            )
            .order_by(MachineSessionCredential.id.asc())
            .with_for_update()
            .all()
        )

    revoked_credentials = 0
    cleanup_queued = 0
    cleanup_manual_review = 0
    for credential in credentials:
        credential.revoked_at = now
        credential.revocation_reason = "machine_identity_revoked"
        revoked_credentials += 1
        if credential.provider_credential_status == "active":
            if credential.provider_vault_id and credential.provider_credential_id:
                credential.provider_credential_status = "delete_pending"
                cleanup_queued += 1
            else:
                # Do not claim successful cleanup when the provider reference
                # is incomplete; preserve a visible manual-review state.
                credential.provider_credential_status = "failed"
                credential.provider_cleanup_manual_review_at = now
                credential.provider_cleanup_last_error_code = "PROVIDER_REFERENCE_INCOMPLETE"
                cleanup_manual_review += 1

    record_event(
        db, org_id, principal.user.id, "machine_identity.revoked",
        "machine_identity", identity.id, identity.workspace_id,
        {
            "active_sessions_cancelled": cancelled_sessions,
            "client_runtime_authorizations_revoked": len(client_grants),
            "session_credentials_revoked": revoked_credentials,
            "provider_cleanup_queued": cleanup_queued,
            "provider_cleanup_manual_review": cleanup_manual_review,
        },
    )
    db.commit()
    return {
        "id": identity.id, "revoked": True,
        "sessions_cancelled": cancelled_sessions,
        "client_runtime_authorizations_revoked": len(client_grants),
        "credentials_revoked": revoked_credentials,
        "provider_cleanup_queued": cleanup_queued,
        "provider_cleanup_manual_review": cleanup_manual_review,
    }


@router.post("/v1/machine/sessions", status_code=201)
def create_machine_session(
    body: MachineSessionCreate, db: Session = Depends(get_db),
    principal: MachinePrincipal = Depends(get_machine_principal),
):
    try:
        safe_purpose, redaction_counts = sanitize_text(body.purpose.strip())
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Session purpose blocked by data-protection policy") from exc
    session = create_agent_session(db, principal, purpose=safe_purpose,
                                   data_class=body.data_class, ttl_seconds=body.ttl_seconds,
                                   client_runtime_authorization_id=body.client_runtime_authorization_id)
    record_event(
        db, session.org_id, None, "agent_session.created",
        "agent_session", session.id, session.workspace_id,
        {"machine_identity_id": session.machine_identity_id,
         "data_class": session.data_class,
         "purpose_redaction_counts": redaction_counts},
    )
    db.commit()
    return {"id": session.id, "org_id": session.org_id, "workspace_id": session.workspace_id,
            "machine_identity_id": session.machine_identity_id, "purpose": session.purpose,
            "data_class": session.data_class, "client_id": session.client_id,
            "client_runtime_authorization_id": session.client_runtime_authorization_id,
            "status": session.status, "expires_at": session.expires_at}


@router.post("/v1/machine/sessions/{session_id}/mcp-credential", status_code=201)
def create_machine_session_mcp_credential(
    session_id: str,
    body: MachineSessionCredentialCreate,
    db: Session = Depends(get_db),
    principal: MachinePrincipal = Depends(get_machine_principal),
):
    """Mint one short-lived, one-session MCP bearer for a provisioned identity."""
    if principal.identity.subject_type != "service":
        raise HTTPException(403, "Only founder-provisioned service identities may mint interactive MCP credentials")
    if not {"sessions:create", "tools:invoke"}.issubset(set(principal.identity.scopes or [])):
        raise HTTPException(403, "Machine identity cannot create session credentials")
    try:
        issued = issue_session_credential(
            db, principal, session_id=session_id, ttl_seconds=body.ttl_seconds
        )
    except MCPVaultCapacityError as exc:
        raise HTTPException(503, "MCP credential capacity is unavailable") from exc
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise
    db.commit()
    return {
        "credential_id": issued.credential_id,
        "session_id": session_id,
        "token": issued.token,
        "expires_at": issued.expires_at,
        "credential_version": issued.credential_version,
        "warning": "This session credential is shown once. Store it in the MCP client's secret store; do not place it in prompts, source control, or logs.",
    }


@router.post("/v1/machine/sessions/{session_id}/revoke")
def revoke_machine_session(
    session_id: str,
    db: Session = Depends(get_db),
    principal: MachinePrincipal = Depends(get_machine_principal),
):
    """Revoke one session and all of its credentials for the owning identity."""
    identity = principal.identity
    session = (
        db.query(AgentSession)
        .filter_by(
            id=session_id, org_id=identity.org_id,
            workspace_id=identity.workspace_id, machine_identity_id=identity.id,
        )
        .with_for_update()
        .populate_existing()
        .first()
    )
    if session is None:
        raise HTTPException(404, "Machine session not found")
    if identity.subject_type != "service":
        raise HTTPException(403, "Only founder-provisioned service identities may revoke interactive MCP sessions")
    if not {"sessions:create", "tools:invoke"}.issubset(set(identity.scopes or [])):
        raise HTTPException(403, "Machine identity cannot revoke MCP sessions")
    now = datetime.now(timezone.utc)
    cleanup_queued = 0
    cleanup_manual_review = 0
    if db.get_bind().dialect.name == "postgresql":
        revoked_count = db.execute(
            text("""
                SELECT agency_os_private.revoke_service_mcp_session_credentials(
                    :org_id, :workspace_id, :machine_identity_id, :session_id
                )
            """),
            {
                "org_id": identity.org_id,
                "workspace_id": identity.workspace_id,
                "machine_identity_id": identity.id,
                "session_id": session.id,
            },
        ).scalar_one()
        if revoked_count < 0:
            raise HTTPException(403, "Session revocation was denied by OS policy")
        cleanup_queued = db.query(MachineSessionCredential.id).filter_by(
            org_id=identity.org_id, workspace_id=identity.workspace_id,
            machine_identity_id=identity.id, session_id=session.id,
            provider_credential_status="delete_pending",
        ).count()
        cleanup_manual_review = db.query(MachineSessionCredential.id).filter_by(
            org_id=identity.org_id, workspace_id=identity.workspace_id,
            machine_identity_id=identity.id, session_id=session.id,
            provider_credential_status="failed",
        ).count()
    else:
        credentials = (
            db.query(MachineSessionCredential)
            .filter_by(
                org_id=identity.org_id, workspace_id=identity.workspace_id,
                machine_identity_id=identity.id, session_id=session.id,
            )
            .with_for_update()
            .all()
        )
        revoked_count = 0
        for credential in credentials:
            if credential.revoked_at is None:
                credential.revoked_at = now
                credential.revocation_reason = "machine_session_revoked"
                revoked_count += 1
                if credential.provider_credential_status == "active":
                    if credential.provider_vault_id and credential.provider_credential_id:
                        credential.provider_credential_status = "delete_pending"
                        cleanup_queued += 1
                    else:
                        credential.provider_credential_status = "failed"
                        credential.provider_cleanup_manual_review_at = now
                        credential.provider_cleanup_last_error_code = "PROVIDER_REFERENCE_INCOMPLETE"
                        cleanup_manual_review += 1
    if session.status == "active":
        session.status = "cancelled"
        session.ended_at = now
    record_event(
        db, identity.org_id, None, "agent_session.revoked",
        "agent_session", session.id, identity.workspace_id,
        {
            "revoked_count": revoked_count,
            "provider_cleanup_queued": cleanup_queued,
            "provider_cleanup_manual_review": cleanup_manual_review,
        },
    )
    db.commit()
    return {
        "session_id": session.id, "revoked": True,
        "credentials_revoked": revoked_count,
        "provider_cleanup_queued": cleanup_queued,
        "provider_cleanup_manual_review": cleanup_manual_review,
    }



class ClientRuntimeAuthorizationCreate(BaseModel):
    workspace_id: str
    client_id: str
    machine_identity_id: str
    purpose: str = Field(min_length=8, max_length=240)
    evidence_reference: str = Field(min_length=8, max_length=500)
    expires_at: datetime

    @field_validator("purpose", "evidence_reference")
    @classmethod
    def trim_nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Value must not be empty")
        return value


@router.post("/v1/orgs/{org_id}/client-runtime-authorizations", status_code=201)
def create_client_runtime_authorization(
    org_id: str, body: ClientRuntimeAuthorizationCreate, approval_id: str,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    """Grant Claude Managed Agents commercial access to one client, one identity, and a bounded purpose."""
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, body.workspace_id, db)
    now = datetime.now(timezone.utc)
    expires_at = body.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not now < expires_at <= now + timedelta(days=30):
        raise HTTPException(422, "Authorization expiry must be within the next 30 days")
    client = db.query(Client).filter_by(
        id=body.client_id, org_id=org_id, workspace_id=body.workspace_id
    ).first()
    if client is None:
        raise HTTPException(404, "Client not found in this workspace")
    identity = db.query(MachineIdentity).filter_by(
        id=body.machine_identity_id, org_id=org_id, workspace_id=body.workspace_id,
        subject_type="agent", revoked_at=None,
    ).with_for_update().first()
    if identity is None or _utc_datetime(identity.expires_at) <= now:
        raise HTTPException(404, "Active agent machine identity not found")
    agent = db.query(Agent).filter_by(
        id=identity.subject_id, org_id=org_id, workspace_id=body.workspace_id,
        enabled=True, runtime="claude_managed_agents",
    ).first()
    if agent is None or getattr(agent.data_class, "value", agent.data_class) != "commercial":
        raise HTTPException(409, "Identity must belong to an enabled commercial Claude Managed Agents agent")
    safe_purpose, _ = sanitize_text(body.purpose.strip())
    safe_evidence, _ = sanitize_text(body.evidence_reference.strip())
    if len(safe_purpose) < 8 or len(safe_evidence) < 8:
        raise HTTPException(422, "Purpose and evidence reference must remain meaningful after data protection")
    payload = {
        "operation": "grant_client_runtime",
        "client_id": client.id,
        "machine_identity_id": identity.id,
        "runtime": "claude_managed_agents",
        "data_class": "commercial",
        "purpose": safe_purpose,
        "evidence_reference": safe_evidence,
        "expires_at": expires_at.isoformat(),
    }
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id,
        workspace_id=body.workspace_id, action_type="security.permission.change",
        resource_id=client_runtime_authorization_resource_id(
            body.workspace_id, client.id, identity.id, operation="grant",
        ),
        actor_user_id=principal.user.id, expected_request_payload=payload,
    )
    grant = ClientRuntimeAuthorization(
        org_id=org_id, workspace_id=body.workspace_id, client_id=client.id,
        machine_identity_id=identity.id, runtime="claude_managed_agents",
        data_class="commercial", purpose=safe_purpose,
        evidence_reference=safe_evidence, approval_id=approval_id,
        granted_by_user_id=principal.user.id, granted_at=now, expires_at=expires_at,
    )
    db.add(grant)
    db.flush()
    record_event(
        db, org_id, principal.user.id, "client_runtime_authorization.granted",
        "client_runtime_authorization", grant.id, body.workspace_id,
        {"client_id": client.id, "machine_identity_id": identity.id,
         "runtime": grant.runtime, "data_class": grant.data_class,
         "expires_at": expires_at.isoformat(), "evidence_reference": safe_evidence},
    )
    db.commit()
    return {"id": grant.id, "client_id": grant.client_id,
            "machine_identity_id": grant.machine_identity_id, "runtime": grant.runtime,
            "data_class": grant.data_class, "purpose": grant.purpose,
            "expires_at": grant.expires_at, "revoked_at": None}


@router.post("/v1/orgs/{org_id}/client-runtime-authorizations/{authorization_id}/revoke")
def revoke_client_runtime_authorization(
    org_id: str, authorization_id: str, workspace_id: str, approval_id: str,
    reason: str = "founder_revoked",
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, workspace_id, db)
    grant = db.query(ClientRuntimeAuthorization).filter_by(
        id=authorization_id, org_id=org_id, workspace_id=workspace_id
    ).with_for_update().first()
    if grant is None:
        raise HTTPException(404, "Client runtime authorization not found")
    safe_reason, _ = sanitize_text(reason.strip())
    if not safe_reason or len(safe_reason) > 240:
        raise HTTPException(422, "A valid revocation reason is required")
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id, workspace_id=workspace_id,
        action_type="security.permission.change",
        resource_id=client_runtime_authorization_resource_id(
            workspace_id, grant.client_id, grant.machine_identity_id, operation="revoke",
        ),
        actor_user_id=principal.user.id,
        expected_request_payload={"operation": "revoke_client_runtime", "authorization_id": grant.id,
                                  "reason": safe_reason},
    )
    now = datetime.now(timezone.utc)
    if grant.revoked_at is None:
        grant.revoked_at = now
        grant.revoked_by_user_id = principal.user.id
        grant.revocation_reason = safe_reason

    # Keep grant -> session -> credential lock order consistent with tool
    # authorization. Repeated revocation also repairs credentials left pending
    # by an interrupted earlier request.
    sessions = (
        db.query(AgentSession)
        .filter_by(
            org_id=org_id, workspace_id=workspace_id,
            client_runtime_authorization_id=grant.id,
        )
        .order_by(AgentSession.id.asc())
        .with_for_update()
        .all()
    )
    session_ids = [session.id for session in sessions]
    cancelled_sessions = 0
    for session in sessions:
        if session.status == "active":
            session.status = "cancelled"
            session.ended_at = now
            cancelled_sessions += 1

    credentials = []
    if session_ids:
        credentials = (
            db.query(MachineSessionCredential)
            .filter(
                MachineSessionCredential.org_id == org_id,
                MachineSessionCredential.workspace_id == workspace_id,
                MachineSessionCredential.machine_identity_id == grant.machine_identity_id,
                MachineSessionCredential.session_id.in_(session_ids),
                MachineSessionCredential.revoked_at.is_(None),
            )
            .order_by(MachineSessionCredential.id.asc())
            .with_for_update()
            .all()
        )

    revoked_credentials = 0
    cleanup_queued = 0
    cleanup_manual_review = 0
    for credential in credentials:
        credential.revoked_at = now
        credential.revocation_reason = "client_runtime_authorization_revoked"
        revoked_credentials += 1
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
        db, org_id, principal.user.id, "client_runtime_authorization.revoked",
        "client_runtime_authorization", grant.id, workspace_id,
        {
            "client_id": grant.client_id,
            "machine_identity_id": grant.machine_identity_id,
            "cancelled_sessions": cancelled_sessions,
            "session_credentials_revoked": revoked_credentials,
            "provider_cleanup_queued": cleanup_queued,
            "provider_cleanup_manual_review": cleanup_manual_review,
            "reason": safe_reason,
        },
    )
    db.commit()
    return {
        "id": grant.id, "revoked": True, "revoked_at": grant.revoked_at,
        "sessions_cancelled": cancelled_sessions,
        "credentials_revoked": revoked_credentials,
        "provider_cleanup_queued": cleanup_queued,
        "provider_cleanup_manual_review": cleanup_manual_review,
    }
