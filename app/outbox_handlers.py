"""Explicit outbox handler registry.

External side-effect handlers remain disabled by default. The internal alert
lifecycle sink only validates events whose alert and audit records were already
committed in the OS transaction; it does not send notifications.
"""
from app.config import settings
from app.outbox_service import OutboxHandler, OutboxMessage


_ALERT_KEYS = {
    "pending_age_exceeded",
    "expired_leases_detected",
    "dead_letter_threshold_exceeded",
    "exhausted_pending_detected",
}


def consume_internal_operational_alert_event(message: OutboxMessage) -> None:
    """Acknowledge an already-persisted internal alert lifecycle event.

    The alert row and tamper-evident audit event are committed before the
    outbox event is enqueued. This handler has no external side effect, so
    duplicate delivery is safe and does not create another notification.
    """
    payload = message.payload
    if (
        message.event_type != "operations.alert.lifecycle"
        or message.schema_version != 1
        or message.aggregate_type != "operational_alert"
        or not message.org_id
        or not message.workspace_id
        or not isinstance(payload, dict)
        or payload.get("alert_id") != message.aggregate_id
        or payload.get("source") != "outbox"
        or payload.get("alert_key") not in _ALERT_KEYS
        or payload.get("transition") not in {"created", "reopened", "resolved"}
        or payload.get("status") not in {"active", "resolved"}
        or (
            payload.get("transition") in {"created", "reopened"}
            and payload.get("status") != "active"
        )
        or (
            payload.get("transition") == "resolved"
            and payload.get("status") != "resolved"
        )
    ):
        raise ValueError("Invalid internal operational alert lifecycle event")


OUTBOX_HANDLERS: dict[str, OutboxHandler] = {
    "operations.alert.lifecycle": consume_internal_operational_alert_event,
}

if settings.n8n_webhook_enabled:
    from app.integrations.n8n_webhook import create_n8n_webhook_handler

    OUTBOX_HANDLERS["revenue.website_lead_received"] = create_n8n_webhook_handler(
        url=settings.n8n_webhook_url,
        secret=settings.n8n_webhook_secret or "",
        key_id=settings.n8n_webhook_key_id,
        timeout_seconds=settings.n8n_webhook_timeout_seconds,
    )


def build_outbox_handlers(
    *,
    session_factory=None,
    artifact_session_factory=None,
    artifact_storage=None,
    artifact_scanner=None,
    email_provider=None,
    automation_provider=None,
    telephony_provider=None,
) -> dict[str, OutboxHandler]:
    """Build process-local handlers without enabling unconfigured artifact effects.

    Artifact operations are registered only when a private storage adapter is
    explicitly supplied by the worker runtime. The scanner remains mandatory
    at execution time for scan events and fails closed when absent.
    """
    handlers = dict(OUTBOX_HANDLERS)
    if automation_provider is not None:
        # Explicit dependency injection is the only way to enable a local
        # automation receiver. The default remains fail-closed and performs no
        # outbound delivery.
        if not callable(getattr(automation_provider, "deliver", None)):
            raise ValueError("Automation provider must implement deliver(message)")
        if getattr(automation_provider, "name", "").startswith("mock_") and settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Mock automation provider is restricted to development/test environments")
        def handle_mock_automation(message: OutboxMessage) -> None:
            if message.event_type != "revenue.website_lead_received":
                raise ValueError("Unsupported mock automation event")
            automation_provider.deliver(message)
        handlers["revenue.website_lead_received"] = handle_mock_automation
    if settings.outreach_email_dispatch_enabled or email_provider is not None:
        if session_factory is None:
            raise ValueError("A workspace-scoped session factory is required for outbound email")
        if email_provider is None:
            from app.outreach.providers.resend import ResendEmailProvider
            email_provider = ResendEmailProvider(
                api_key=settings.resend_api_key or "",
                timeout_seconds=settings.resend_timeout_seconds,
            )
        if getattr(email_provider, "name", "") == "mock_email" and settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Mock email provider is restricted to development/test environments")
        from app.outreach.dispatch import create_outreach_message_handler
        handlers["outreach.message_queued"] = create_outreach_message_handler(
            session_factory=session_factory,
            provider=email_provider,
        )
    if telephony_provider is not None:
        if not callable(getattr(telephony_provider, "place_call", None)):
            raise ValueError("Telephony provider must implement place_call(request)")
        if getattr(telephony_provider, "name", "").startswith("mock_") and settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Mock telephony provider is restricted to development/test environments")
        if session_factory is None:
            raise ValueError("A workspace-scoped session factory is required for telephony dispatch")
        from app.telephony.dispatch import create_telephony_dispatch_handler
        handlers["telephony.call_status_changed"] = create_telephony_dispatch_handler(
            session_factory=session_factory, provider=telephony_provider,
        )
    if session_factory is not None:
        from app.integrations.managed_agent_webhooks import create_managed_agent_webhook_handler
        handlers["claude.managed_agent.webhook_received"] = create_managed_agent_webhook_handler(
            session_factory=session_factory,
        )
    if artifact_storage is not None:
        from app.artifact_worker import create_artifact_operation_handler

        handler = create_artifact_operation_handler(
            session_factory=artifact_session_factory,
            storage=artifact_storage,
            scanner=artifact_scanner,
        )
        # Uploads persist private object bytes before creating their metadata row;
        # the only follow-up outbox work is exact-version scanning and deletion.
        handlers.update({
            "artifact.scan.requested": handler,
            "artifact.delete.requested": handler,
        })
    return handlers
