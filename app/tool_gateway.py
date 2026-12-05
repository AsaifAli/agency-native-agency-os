"""In-process service entry point shared by HTTP and Managed Agent custom tools."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import NoReturn

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.audit import record_event
from app.action_policy import require_approved_action, tool_invocation_approval_binding
from app.data_protection import DataProtectionBlocked, protect_untrusted_payload
from app.machine_identity import MachinePrincipal, authorize_tool_session
from app.security_models import AgentSession, ToolInvocation
from app.workforce_models import WorkforceCapability, WorkforceMember
from app.tool_registry import (
    execute_tool,
    get_tool,
    validate_tool_input,
    validate_tool_output,
)


def _deny(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    identity_id: str,
    tool_key: str,
    reason_code: str,
    status_code: int,
    message: str,
    redaction_counts: dict | None = None,
) -> NoReturn:
    """Roll back protected work, persist a minimal denial audit, then reject."""
    db.rollback()
    safe_tool_key = (
        tool_key[:100]
        if isinstance(tool_key, str) and re.fullmatch(r"[a-z0-9_.-]{1,100}", tool_key)
        else "unknown"
    )
    record_event(
        db,
        org_id,
        None,
        "tool.invocation.denied",
        "machine_identity",
        identity_id,
        workspace_id,
        {
            "tool_key": safe_tool_key,
            "reason_code": reason_code,
            "redaction_counts": redaction_counts or {},
        },
    )
    db.commit()
    raise HTTPException(status_code, message)


DEFAULT_MAX_TOOL_CALLS_PER_SESSION = 100


def _persisted_tool_result(spec, result: dict) -> dict:
    """Keep extracted artifact text out of durable ToolInvocation result payloads."""
    if spec.key != "workspace.artifact.read":
        return result
    content = result.get("content")
    if not isinstance(content, str):
        raise ValueError("artifact read result content is invalid")
    return {
        "artifact_id": result["artifact_id"],
        "source_sha256": result["source_sha256"],
        "page_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "offset": result["offset"],
        "next_offset": result["next_offset"],
        "content_length": result["content_length"],
        "returned_chars": len(content),
        "truncated": result["truncated"],
    }


def _effective_session_tool_policy(
    identity,
    *,
    allowed_tool_keys: set[str] | frozenset[str] | None,
    max_calls_per_session: int | None,
) -> tuple[frozenset[str], int]:
    """Derive a fail-closed session policy from OS-issued machine scopes.

    Adapter-supplied values may narrow this policy, never widen it. The global
    ceiling is deliberately conservative until per-session policy is persisted
    as an OS-owned grant.
    """
    scopes = identity.scopes if isinstance(identity.scopes, list) else []
    if "tools:invoke" not in scopes:
        return frozenset(), DEFAULT_MAX_TOOL_CALLS_PER_SESSION
    scoped_tools = {
        scope.removeprefix("tool:")
        for scope in scopes
        if isinstance(scope, str) and scope.startswith("tool:")
    }
    if allowed_tool_keys is not None:
        if not isinstance(allowed_tool_keys, (set, frozenset)) or any(
            not isinstance(value, str)
            or not re.fullmatch(r"[a-z0-9_.-]{1,100}", value)
            for value in allowed_tool_keys
        ):
            raise ValueError("invalid session tool allowlist")
        scoped_tools.intersection_update(allowed_tool_keys)
    if max_calls_per_session is not None and (
        isinstance(max_calls_per_session, bool)
        or not isinstance(max_calls_per_session, int)
        or not 1 <= max_calls_per_session <= 10000
    ):
        raise ValueError("invalid session call limit")
    call_limit = min(
        max_calls_per_session or DEFAULT_MAX_TOOL_CALLS_PER_SESSION,
        DEFAULT_MAX_TOOL_CALLS_PER_SESSION,
    )
    return frozenset(scoped_tools), call_limit


def _tool_request_hash(identity, session_id, spec, validated_input, idempotency_context=None):
    canonical = json.dumps(
        {
            "identity_id": identity.id,
            "session_id": session_id if idempotency_context is None else None,
            "idempotency_context": idempotency_context or {},
            "tool_key": spec.key,
            "version": spec.version,
            "input": validated_input,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()




def _authorize_agent_workforce_capability(db: Session, identity, spec, session) -> None:
    """Require an active, non-founder-reserved agent and an exact enabled grant.

    Machine identity scopes authenticate the principal; the workforce capability
    remains the authoritative organizational authorization for agent execution.
    The member and grant rows are locked so a concurrent pause/revocation cannot
    race a protected tool action.
    """
    if identity.subject_type != "agent":
        return

    member = (
        db.query(WorkforceMember)
        .filter_by(
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            agent_id=identity.subject_id,
        )
        .with_for_update()
        .populate_existing()
        .one_or_none()
    )
    if member is None or member.status != "active" or member.is_founder_reserved:
        raise HTTPException(403, "Workforce member is not active")

    scope_rank = {"self": 0, "team": 1, "workspace": 2}
    grants = (
        db.query(WorkforceCapability)
        .filter_by(
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            member_id=member.id,
            enabled=True,
        )
        .order_by(WorkforceCapability.id.asc())
        .with_for_update()
        .populate_existing()
        .all()
    )
    eligible = any(
        spec.key in (grant.tool_allowlist or [])
        and spec.required_action in (grant.allowed_actions or [])
        and session.data_class in (grant.allowed_data_classes or [])
        and grant.scope in scope_rank
        and scope_rank[grant.scope] >= scope_rank[spec.minimum_scope]
        for grant in grants
    )
    if not eligible:
        raise HTTPException(403, "No enabled workforce capability authorizes this tool")


def prepare_tool_approval_binding(
    db: Session,
    principal: MachinePrincipal,
    *,
    session_id: str,
    tool_key: str,
    payload: dict,
) -> dict:
    """Return the exact approval request envelope for a gated tool invocation."""
    identity = principal.identity
    spec = get_tool(tool_key)
    if spec is None or not spec.requires_approval:
        _deny(
            db, org_id=identity.org_id, workspace_id=identity.workspace_id,
            identity_id=identity.id, tool_key=tool_key,
            reason_code="TOOL_APPROVAL_NOT_REQUIRED", status_code=409,
            message="This registered tool does not require an approval binding.",
        )
    if "tools:invoke" not in identity.scopes or f"tool:{spec.key}" not in identity.scopes:
        _deny(
            db, org_id=identity.org_id, workspace_id=identity.workspace_id,
            identity_id=identity.id, tool_key=spec.key,
            reason_code="SESSION_TOOL_NOT_ALLOWED", status_code=403,
            message="Tool invocation was denied by OS policy.",
        )
    session = (
        db.query(AgentSession)
        .filter_by(
            id=session_id,
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            machine_identity_id=identity.id,
        )
        .first()
    )
    if session is None or session.data_class not in spec.allowed_data_classes:
        _deny(
            db, org_id=identity.org_id, workspace_id=identity.workspace_id,
            identity_id=identity.id, tool_key=spec.key,
            reason_code="SESSION_NOT_AUTHORIZED", status_code=403,
            message="Tool invocation was denied by OS policy.",
        )
    try:
        safe_input, input_report = protect_untrusted_payload(payload)
        validated_input = validate_tool_input(spec, safe_input)
        authorize_tool_session(
            db, principal, session_id=session.id,
            tool_key=spec.key, data_class=session.data_class,
        )
        _authorize_agent_workforce_capability(db, identity, spec, session)
    except (DataProtectionBlocked, ValidationError, HTTPException) as exc:
        status_code = exc.status_code if isinstance(exc, HTTPException) else 422
        _deny(
            db, org_id=identity.org_id, workspace_id=identity.workspace_id,
            identity_id=identity.id, tool_key=spec.key,
            reason_code="APPROVAL_BINDING_INPUT_REJECTED",
            status_code=status_code,
            message="Tool approval binding was denied by OS policy.",
        )
    request_hash = _tool_request_hash(identity, session.id, spec, validated_input)
    resource_id, approval_payload = tool_invocation_approval_binding(
        workspace_id=identity.workspace_id,
        machine_identity_id=identity.id,
        session_id=session.id,
        tool_key=spec.key,
        tool_version=spec.version,
        request_hash=request_hash,
    )
    record_event(
        db, identity.org_id, None, "tool.approval.binding.prepared",
        "machine_identity", identity.id, identity.workspace_id,
        {"tool_key": spec.key, "tool_version": spec.version, "request_hash": request_hash,
         "input_redaction_counts": input_report.redaction_counts},
    )
    db.commit()
    return {
        "action_type": "tool.invoke",
        "resource_id": resource_id,
        "request_payload": approval_payload,
        "request_hash": request_hash,
    }


def invoke_registered_tool(
    db: Session,
    principal: MachinePrincipal,
    *,
    session_id: str,
    tool_key: str,
    payload: dict,
    idempotency_key: str,
    approval_id: str | None = None,
    idempotency_context: dict | None = None,
    allowed_tool_keys: set[str] | frozenset[str] | None = None,
    max_calls_per_session: int | None = None,
) -> dict:
    """Authorize, protect, validate, execute and persist one registered tool call."""
    identity = principal.identity
    org_id = identity.org_id
    workspace_id = identity.workspace_id
    identity_id = identity.id

    if not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 160:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=tool_key, reason_code="INVALID_IDEMPOTENCY_KEY",
            status_code=422, message="Tool invocation was denied by OS policy.",
        )

    try:
        session_tool_allowlist, effective_call_limit = _effective_session_tool_policy(
            identity,
            allowed_tool_keys=allowed_tool_keys,
            max_calls_per_session=max_calls_per_session,
        )
    except ValueError:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=tool_key, reason_code="INVALID_SESSION_TOOL_POLICY",
            status_code=422, message="Tool invocation was denied by OS policy.",
        )
    if tool_key not in session_tool_allowlist:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=tool_key, reason_code="SESSION_TOOL_NOT_ALLOWED",
            status_code=403, message="Tool invocation was denied by OS policy.",
        )

    spec = get_tool(tool_key)
    if spec is None:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=tool_key, reason_code="TOOL_NOT_REGISTERED",
            status_code=404, message="Tool invocation was denied by OS policy.",
        )
    if spec.requires_approval and not approval_id:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="APPROVAL_REQUIRED",
            status_code=403, message="A founder-approved action is required for this tool.",
        )
    if not spec.requires_approval and approval_id is not None:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="UNEXPECTED_APPROVAL",
            status_code=422, message="Approval was supplied for a tool that does not require it.",
        )

    session = (
        db.query(AgentSession)
        .filter_by(
            id=session_id,
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            machine_identity_id=identity.id,
        )
        .first()
    )
    if session is None:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="SESSION_NOT_FOUND",
            status_code=404, message="Tool invocation was denied by OS policy.",
        )
    if session.data_class not in spec.allowed_data_classes:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="DATA_CLASS_NOT_ALLOWED",
            status_code=403, message="Tool invocation was denied by OS policy.",
        )

    try:
        safe_input, input_report = protect_untrusted_payload(payload)
    except DataProtectionBlocked:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="INPUT_DATA_PROTECTION_BLOCKED",
            status_code=422, message="Tool input blocked by data-protection policy.",
        )

    try:
        validated_input = validate_tool_input(spec, safe_input)
    except ValidationError:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="INPUT_SCHEMA_INVALID",
            status_code=422, message="Tool invocation was denied by OS policy.",
            redaction_counts=input_report.redaction_counts,
        )

    try:
        authorize_tool_session(
            db,
            principal,
            session_id=session.id,
            tool_key=spec.key,
            data_class=session.data_class,
        )
        _authorize_agent_workforce_capability(db, identity, spec, session)
    except HTTPException:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="AUTHORIZATION_DENIED",
            status_code=403, message="Tool invocation was denied by OS policy.",
        )

    request_hash = _tool_request_hash(
        identity, session.id, spec, validated_input, idempotency_context
    )

    existing = (
        db.query(ToolInvocation)
        .filter_by(
            org_id=identity.org_id,
            workspace_id=identity.workspace_id,
            idempotency_key=idempotency_key,
        )
        .with_for_update()
        .first()
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            _deny(
                db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                tool_key=spec.key, reason_code="IDEMPOTENCY_CONFLICT",
                status_code=409, message="Tool invocation was denied by OS policy.",
            )
        if existing.payload_purged_at is not None:
            raise HTTPException(
                status_code=410,
                detail="IDEMPOTENCY_RESULT_EXPIRED",
            )
        replay_result = existing.result
        if spec.key == "workspace.artifact.read":
            # Artifact text is returned to the active runtime but never copied
            # into the durable ToolInvocation result. Re-read the exact scoped
            # artifact on replay, after all current session/tool/workforce checks.
            try:
                replay_raw = execute_tool(
                    db, spec, validated_input, identity=identity, session=session,
                    idempotency_key=idempotency_key,
                )
                replay_validated = validate_tool_output(spec, replay_raw)
                replay_result, _ = protect_untrusted_payload(replay_validated)
            except LookupError:
                raise HTTPException(
                    status_code=410, detail="ARTIFACT_CONTENT_EXPIRED_OR_UNAVAILABLE",
                ) from None
            except (DataProtectionBlocked, ValidationError):
                _deny(
                    db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                    tool_key=spec.key, reason_code="ARTIFACT_REPLAY_REJECTED",
                    status_code=410, message="Artifact content is no longer eligible.",
                )
            except Exception:
                _deny(
                    db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                    tool_key=spec.key, reason_code="ARTIFACT_REPLAY_FAILED",
                    status_code=502, message="Artifact content could not be re-read.",
                )
            persisted_replay = _persisted_tool_result(spec, replay_result)
            if persisted_replay != existing.result:
                _deny(
                    db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                    tool_key=spec.key, reason_code="ARTIFACT_REPLAY_CONTENT_CHANGED",
                    status_code=409, message="Artifact content changed since the original read.",
                )
        db.commit()
        return {
            "id": existing.id,
            "tool_key": existing.tool_key,
            "tool_version": existing.tool_version,
            "status": existing.status,
            "result": replay_result,
            "replayed": True,
        }

    # authorize_tool_session locks the AgentSession row, serializing concurrent
    # calls so this persisted-success count cannot be oversubscribed.
    if effective_call_limit:
        successful_calls = (
            db.query(ToolInvocation.id)
            .filter_by(
                org_id=identity.org_id,
                workspace_id=identity.workspace_id,
                session_id=session.id,
                status="succeeded",
            )
            .count()
        )
        if successful_calls >= effective_call_limit:
            _deny(
                db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                tool_key=spec.key, reason_code="SESSION_TOOL_CALL_LIMIT_REACHED",
                status_code=429, message="Tool invocation was denied by OS policy.",
            )

    # A replay returns the already-persisted result without consuming a second
    # approval. New protected executions consume approval in this transaction.
    if spec.requires_approval:
        resource_id, approval_payload = tool_invocation_approval_binding(
            workspace_id=identity.workspace_id,
            machine_identity_id=identity.id,
            session_id=session.id,
            tool_key=spec.key,
            tool_version=spec.version,
            request_hash=request_hash,
        )
        try:
            require_approved_action(
                db,
                approval_id=approval_id,
                org_id=identity.org_id,
                workspace_id=identity.workspace_id,
                action_type="tool.invoke",
                resource_id=resource_id,
                actor_user_id=identity.created_by_user_id,
                expected_request_payload=approval_payload,
            )
        except HTTPException as exc:
            _deny(
                db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                tool_key=spec.key, reason_code="APPROVAL_NOT_AUTHORIZED",
                status_code=exc.status_code,
                message="Tool invocation was denied by OS approval policy.",
            )

    try:
        raw_result = execute_tool(
            db, spec, validated_input, identity=identity, session=session,
            idempotency_key=idempotency_key,
        )
        validated_result = validate_tool_output(spec, raw_result)
        safe_result, output_report = protect_untrusted_payload(
            validated_result,
            trusted_internal_id_keys={"draft_id", "lead_id", "research_record_id"},
        )
    except LookupError:
        if spec.key == "workspace.artifact.read":
            _deny(
                db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
                tool_key=spec.key, reason_code="ARTIFACT_NOT_AVAILABLE",
                status_code=404, message="Artifact is not available to this workspace session.",
            )
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="TOOL_RESOURCE_NOT_FOUND",
            status_code=404, message="Requested tool resource is not available.",
        )
    except DataProtectionBlocked:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="OUTPUT_DATA_PROTECTION_BLOCKED",
            status_code=502, message="Tool output blocked by data-protection policy.",
            redaction_counts=input_report.redaction_counts,
        )
    except ValidationError:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="OUTPUT_SCHEMA_INVALID",
            status_code=502, message="Tool invocation was denied by OS policy.",
            redaction_counts=input_report.redaction_counts,
        )
    except Exception:
        _deny(
            db, org_id=org_id, workspace_id=workspace_id, identity_id=identity_id,
            tool_key=spec.key, reason_code="TOOL_EXECUTION_FAILED",
            status_code=502, message="Tool invocation was denied by OS policy.",
            redaction_counts=input_report.redaction_counts,
        )

    persisted_result = _persisted_tool_result(spec, safe_result)

    invocation = ToolInvocation(
        org_id=identity.org_id,
        workspace_id=identity.workspace_id,
        machine_identity_id=identity.id,
        session_id=session.id,
        tool_key=spec.key,
        tool_version=spec.version,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        request_payload=validated_input,
        result=persisted_result,
        status="succeeded",
        finished_at=datetime.now(timezone.utc),
    )
    db.add(invocation)
    db.flush()
    record_event(
        db,
        identity.org_id,
        None,
        "tool.invocation.succeeded",
        "tool_invocation",
        invocation.id,
        identity.workspace_id,
        {
            "tool_key": spec.key,
            "tool_version": spec.version,
            "risk_level": spec.risk_level,
            "data_class": session.data_class,
            "input_redaction_counts": input_report.redaction_counts,
            "output_redaction_counts": output_report.redaction_counts,
        },
    )
    db.commit()
    return {
        "id": invocation.id,
        "tool_key": invocation.tool_key,
        "tool_version": invocation.tool_version,
        "status": invocation.status,
        "result": safe_result,
        "replayed": False,
    }
