
from datetime import datetime, timedelta, timezone
import uuid
import json
import hashlib

from fastapi import HTTPException
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.audit import record_event
from app.models import Approval, ApprovalStatus, Membership, User
from app.auth import has_founder_authority


def _approval_decider_is_active_founder(
    db: Session, *, org_id: str, approval_id: str, decided_by: str,
) -> bool:
    """Verify the stored approver without impersonating that user in RLS context."""
    if db.get_bind().dialect.name == "postgresql":
        return db.execute(
            text(
                "SELECT agency_os_private.approval_decider_is_active_founder("
                ":org_id, :approval_id)"
            ),
            {"org_id": org_id, "approval_id": approval_id},
        ).scalar_one() is True
    return has_founder_authority(db, org_id, decided_by)


# Short-lived authorization for actions that initiate live external contact.
APPROVAL_MAX_AGE = {
    "telephony.outbound_call": timedelta(minutes=15),
    "security.red_team.risk_accept": timedelta(days=1),
    "security.red_team.release_clearance": timedelta(minutes=15),
    "tool.invoke": timedelta(minutes=15),
}


MANDATORY_APPROVAL_ACTIONS = {
    "contract.execute",
    "delivery.activate",
    "invoice.issue",
    "pricing.change",
    "payment.issue",
    "external_communication.sensitive",
    "production.release",
    "resource.delete",
    "client_data.delete",
    "security.permission.change",
    "security.assessment.execute",
    "security.red_team.risk_accept",
    "security.red_team.release_clearance",
    "scope.change.accept",
    "telephony.outbound_call",
    "tool.invoke",
}


def workspace_access_resource_id(workspace_id: str, user_id: str, operation: str) -> str:
    """Stable, opaque resource key bound to one grant or revoke operation."""
    if operation not in {"grant", "revoke"}:
        raise ValueError("Workspace access operation must be grant or revoke")
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os:workspace-access:v1:{operation}:{workspace_id}:{user_id}",
    ))


def red_team_assessment_resource_id(
    workspace_id: str,
    project_id: str,
    target_asset_ref: str,
    commit_sha: str,
    pack_version: str,
    scenario_ids: list[str],
) -> str:
    """Stable approval resource bound to the exact authorized assessment scope.

    Reject ambiguous manifests instead of silently normalizing duplicate or
    empty scenario lists. The red-team engine applies the same fail-closed rule.
    """
    if not isinstance(scenario_ids, (list, tuple)) or not scenario_ids:
        raise ValueError("at least one scenario is required")
    if any(
        not isinstance(item, str) or not item.strip() or item != item.strip()
        or "," in item
        for item in scenario_ids
    ):
        raise ValueError("Scenario IDs must be non-empty, trimmed strings without commas")
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ValueError("Scenario IDs must be unique")
    normalized_scenarios = ",".join(sorted(scenario_ids))
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        "agency-os:red-team-assessment:v1:"
        f"{workspace_id}:{project_id}:{target_asset_ref}:{commit_sha}:"
        f"{pack_version}:{normalized_scenarios}",
    ))



def red_team_risk_acceptance_resource_id(
    *, workspace_id: str, finding_id: str, accepted_commit_sha: str,
    rationale: str, expires_at: datetime,
) -> str:
    """Stable approval resource bound to the exact high-risk acceptance terms."""
    if len(accepted_commit_sha) not in {40, 64} or any(c not in "0123456789abcdef" for c in accepted_commit_sha):
        raise ValueError("Accepted commit must be a lowercase Git SHA")
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise ValueError("Risk acceptance expiry must be timezone-aware")
    canonical = json.dumps({
        "workspace_id": workspace_id,
        "finding_id": finding_id,
        "accepted_commit_sha": accepted_commit_sha,
        "rationale": rationale,
        "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
    }, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"agency-os:red-team-risk-acceptance:v1:{digest}"))


def red_team_release_resource_id(
    *, workspace_id: str, assessment_id: str, project_id: str,
    target_asset_ref: str, commit_sha: str, environment: str,
    data_class: str, pack_version: str, scenario_ids: list[str],
    idempotency_key: str,
) -> str:
    """Stable approval resource for one exact Red Team release manifest."""
    if len(commit_sha) not in {40, 64} or any(c not in "0123456789abcdef" for c in commit_sha):
        raise ValueError("Release commit must be a lowercase Git SHA")
    if not isinstance(scenario_ids, (list, tuple)) or not scenario_ids:
        raise ValueError("Release manifest requires scenarios")
    if any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in scenario_ids):
        raise ValueError("Release scenario IDs must be non-empty trimmed strings")
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ValueError("Release scenario IDs must be unique")
    canonical = json.dumps({
        "workspace_id": workspace_id,
        "assessment_id": assessment_id,
        "project_id": project_id,
        "target_asset_ref": target_asset_ref,
        "commit_sha": commit_sha,
        "environment": environment,
        "data_class": data_class,
        "pack_version": pack_version,
        "scenario_ids": sorted(scenario_ids),
        "idempotency_key": idempotency_key,
    }, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"agency-os:red-team-release:v2:{digest}"))

def tool_invocation_approval_binding(
    *,
    workspace_id: str,
    machine_identity_id: str,
    session_id: str,
    tool_key: str,
    tool_version: str,
    request_hash: str,
) -> tuple[str, dict]:
    """Bind one founder approval to an exact, immutable machine tool request."""
    if not all(isinstance(value, str) and value.strip() for value in (
        workspace_id, machine_identity_id, session_id, tool_key, tool_version,
    )):
        raise ValueError("Tool approval scope fields must be non-empty strings")
    if len(request_hash) != 64 or any(c not in "0123456789abcdef" for c in request_hash):
        raise ValueError("Tool approval request hash must be a lowercase SHA-256 digest")
    payload = {
        "machine_identity_id": machine_identity_id,
        "session_id": session_id,
        "tool_key": tool_key,
        "tool_version": tool_version,
        "request_hash": request_hash,
    }
    canonical = json.dumps(
        {"workspace_id": workspace_id, **payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    resource_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"agency-os:tool-invocation:v1:{digest}",
    ))
    return resource_id, payload


def machine_identity_provision_resource_id(
    workspace_id: str, subject_type: str, subject_id: str, name: str,
) -> str:
    """Stable resource key for a specific machine identity provisioning intent."""
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os:machine-identity:v1:create:{workspace_id}:{subject_type}:{subject_id}:{name.strip()}",
    ))


def machine_identity_revocation_resource_id(identity_id: str) -> str:
    """Stable resource key for revoking one machine identity."""
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"agency-os:machine-identity:v1:revoke:{identity_id}",
    ))


def workforce_capability_resource_id(
    workspace_id: str, member_id: str, capability_key: str, operation: str,
) -> str:
    """Stable resource key for one workforce capability configuration or enablement."""
    if operation not in {"configure", "enable"}:
        raise ValueError("Workforce capability operation must be configure or enable")
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os:workforce-capability:v1:{operation}:{workspace_id}:{member_id}:{capability_key}",
    ))


def workforce_member_activation_resource_id(workspace_id: str, member_id: str) -> str:
    """Stable resource key for activating one workspace workforce member."""
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"agency-os:workforce-member:v1:activate:{workspace_id}:{member_id}",
    ))



def agent_version_resource_id(
    workspace_id: str, agent_id: str, version_id: str, operation: str,
) -> str:
    """Stable approval resource for activating or rolling back one Agent version."""
    if operation not in {"activate", "rollback"}:
        raise ValueError("Agent version operation must be activate or rollback")
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os:agent-version:v1:{operation}:{workspace_id}:{agent_id}:{version_id}",
    ))



def is_approval_required(action_type: str) -> bool:
    return action_type in MANDATORY_APPROVAL_ACTIONS



def approval_decider_is_active_founder(db: Session, *, org_id: str, approval_id: str) -> bool:
    """Revalidate the historical approver's explicit founder grant."""
    approval = db.query(Approval).filter_by(
        id=approval_id, org_id=org_id,
    ).first()
    if approval is None or approval.decided_by is None:
        return False
    return _approval_decider_is_active_founder(
        db, org_id=org_id, approval_id=approval.id, decided_by=approval.decided_by,
    )

def require_approved_action(
    db: Session,
    *,
    approval_id: str,
    org_id: str,
    workspace_id: str,
    action_type: str,
    resource_id: str,
    actor_user_id: str,
    expected_request_payload: dict | None = None,
) -> Approval:
    """Validate and consume an approval within the caller's transaction."""

    if not is_approval_required(action_type):
        raise ValueError(
            f"Action does not require mandatory approval: {action_type}"
        )

    if not actor_user_id:
        raise HTTPException(
            status_code=403,
            detail="An authenticated actor is required",
        )

    actor_is_active_member = (
        db.query(User.id)
        .join(Membership, Membership.user_id == User.id)
        .filter(
            User.id == actor_user_id,
            User.active.is_(True),
            Membership.org_id == org_id,
        )
        .first()
        is not None
    )
    if not actor_is_active_member:
        raise HTTPException(
            status_code=403,
            detail="The action actor is not an active member of this organization",
        )

    approval = (
        db.query(Approval)
        .filter(
            Approval.id == approval_id,
            Approval.org_id == org_id,
        )
        .with_for_update()
        .first()
    )

    if approval is None:
        raise HTTPException(
            status_code=403,
            detail="Approval does not authorize this action",
        )

    if (
        approval.workspace_id != workspace_id
        or approval.action_type != action_type
        or approval.resource_id != resource_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Approval does not authorize this action",
        )

    if expected_request_payload is not None and approval.request_payload != expected_request_payload:
        raise HTTPException(403, detail="Approval payload does not match the requested action")

    if approval.status != ApprovalStatus.approved:
        raise HTTPException(
            status_code=409,
            detail="Approval has not been approved",
        )

    max_age = APPROVAL_MAX_AGE.get(action_type)
    if max_age is not None:
        decided_at = approval.decided_at
        if decided_at is None:
            raise HTTPException(409, detail="Approval has no valid decision timestamp")
        if decided_at.tzinfo is None:
            decided_at = decided_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - decided_at > max_age:
            raise HTTPException(409, detail="Approval has expired; request a new approval")

    if approval.decided_by is None or not _approval_decider_is_active_founder(
        db,
        org_id=org_id,
        approval_id=approval.id,
        decided_by=approval.decided_by,
    ):
        raise HTTPException(
            status_code=403,
            detail="Approval was not decided by an authorized founder",
        )

    if approval.consumed_at is not None or approval.consumed_by is not None:
        raise HTTPException(
            status_code=409,
            detail="Approval has already been consumed",
        )

    consumed_at = datetime.now(timezone.utc)

    result = db.execute(
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.org_id == org_id,
            Approval.workspace_id == workspace_id,
            Approval.action_type == action_type,
            Approval.resource_id == resource_id,
            Approval.status == ApprovalStatus.approved,
            Approval.consumed_at.is_(None),
            Approval.consumed_by.is_(None),
        )
        .values(
            consumed_at=consumed_at,
            consumed_by=actor_user_id,
        )
        .execution_options(synchronize_session=False)
    )

    if result.rowcount != 1:
        raise HTTPException(
            status_code=409,
            detail="Approval has already been consumed or is no longer valid",
        )

    approval.consumed_at = consumed_at
    approval.consumed_by = actor_user_id

    record_event(
        db=db,
        org_id=org_id,
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        event_type="approval.consumed",
        resource_type="approval",
        resource_id=approval.id,
        payload={
            "action_type": action_type,
            "protected_resource_id": resource_id,
        },
    )

    db.flush()

    return approval


def client_runtime_authorization_resource_id(
    workspace_id: str, client_id: str, machine_identity_id: str, *, operation: str,
) -> str:
    """Opaque UUID resource binding for founder approval of a client runtime grant."""
    if operation not in {"grant", "revoke"}:
        raise ValueError("Client runtime authorization operation must be grant or revoke")
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"agency-os:client-runtime-authorization:v1:{operation}:{workspace_id}:{client_id}:{machine_identity_id}",
    ))
