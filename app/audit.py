from sqlalchemy.orm import Session
from app.data_protection import DataProtectionBlocked, protect_untrusted_payload
from app.models import AuditEvent


def record_event(
    db: Session,
    org_id: str,
    actor_user_id: str | None,
    event_type: str,
    resource_type: str,
    resource_id: str,
    workspace_id: str | None = None,
    payload: dict | None = None,
):
    # Audit is a durable data surface. Apply the same bounded PII/secret
    # protection here as at provider boundaries so individual routes cannot
    # accidentally persist raw contact details or credentials.
    if payload is not None and not isinstance(payload, dict):
        raise DataProtectionBlocked("INVALID_UNTRUSTED_PAYLOAD")
    trusted_internal_id_keys = (
        {"report_sha256"} if event_type == "red_team.report.generated"
        else (
            {
                "provider_webhook_id", "provider_session_id", "outbox_event_id",
            }
            if event_type == "execution.provider_webhook_received"
            else (
                {
                    "provider_event_id", "provider_session_id", "session_thread_id",
                    "workflow_run_id", "phase_id", "outcome_id", "os_agent_id", "os_agent_version_id",
                }
                if event_type == "execution.provider_orchestration_event"
                else frozenset()
            )
        )
    )
    safe_payload, _report = protect_untrusted_payload(
        payload or {}, trusted_internal_id_keys=trusted_internal_id_keys,
    )
    event = AuditEvent(
        org_id=org_id,
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        event_type=event_type,
        resource_type=resource_type,
        resource_id=resource_id,
        payload=safe_payload,
    )
    db.add(event)
    return event
