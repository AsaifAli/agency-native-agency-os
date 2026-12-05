"""Workspace-scoped, approval-bound outbound email dispatch."""
from __future__ import annotations

from datetime import datetime, timezone

from app.audit import record_event
from app.models import Approval, ApprovalStatus
from app.outbox_service import OutboxMessage
from app.outreach.models import OutboundMessage, OutboundSender
from app.outreach.providers.base import EmailProvider, EmailSendRequest, validate_email_send_result


def create_outreach_message_handler(*, session_factory, provider: EmailProvider):
    """Revalidate consent and founder approval before every provider attempt."""
    if session_factory is None or provider is None:
        raise ValueError("A session factory and email provider are required")

    def handle(message: OutboxMessage) -> None:
        if (
            message.event_type != "outreach.message_queued"
            or message.schema_version != 1
            or message.aggregate_type != "outbound_message"
            or not message.workspace_id
            or not isinstance(message.payload, dict)
            or set(message.payload) != {"approval_id", "sender_id"}
        ):
            raise ValueError("Invalid outbound message event")

        with session_factory() as db:
            item = db.query(OutboundMessage).filter_by(
                id=message.aggregate_id, org_id=message.org_id,
                workspace_id=message.workspace_id,
            ).with_for_update().one_or_none()
            if item is None:
                raise ValueError("Outbound message was not found in its workspace")
            if item.status in {"sent", "delivered", "replied", "opted_out", "bounced", "cancelled", "suppressed"}:
                return
            if item.status != "queued" or item.provider_message_id:
                return
            if item.sender_id != message.payload["sender_id"] or item.approval_id != message.payload["approval_id"]:
                raise ValueError("Outbound message event no longer matches its queued resource")
            sender = db.query(OutboundSender).filter_by(
                id=item.sender_id, org_id=message.org_id,
                workspace_id=message.workspace_id,
            ).with_for_update().one_or_none()
            approval = db.query(Approval).filter_by(
                id=item.approval_id, org_id=message.org_id,
                workspace_id=message.workspace_id,
                action_type="external_communication.sensitive",
                resource_id=item.id,
            ).with_for_update().one_or_none()
            if sender is None or approval is None:
                raise ValueError("Approved sender or approval record is unavailable")
            if (
                approval.status != ApprovalStatus.approved
                or approval.consumed_at is None
                or approval.consumed_by is None
                or approval.decided_by != approval.consumed_by
            ):
                raise ValueError("Founder approval is not in a consumed approved state")
            from app.outreach.routes import (
                _lock_contact, _message_approval_payload, _validate_message_sendability,
            )
            _lock_contact(db, message.org_id, message.workspace_id, item.contact_id)
            if approval.request_payload != _message_approval_payload(item, sender):
                raise ValueError("Outbound content no longer matches founder approval")
            _validate_message_sendability(db, message.org_id, item, sender)
            request = EmailSendRequest(
                message_id=item.id, idempotency_key=message.idempotency_key,
                sender_name=sender.display_name, sender_email=sender.email_address,
                recipient=item.recipient, subject=item.subject, text_body=item.body,
            )

        try:
            result = validate_email_send_result(provider.send(request), expected_provider=provider.name)
        except Exception as exc:
            from app.outreach.providers.resend import EmailProviderRejected
            if not isinstance(exc, EmailProviderRejected):
                raise
            with session_factory() as db:
                item = db.query(OutboundMessage).filter_by(
                    id=message.aggregate_id, org_id=message.org_id,
                    workspace_id=message.workspace_id,
                ).with_for_update().one_or_none()
                if item is not None and item.status == "queued":
                    item.status = "failed"
                    item.stop_reason = "provider_rejected"
                    record_event(
                        db, message.org_id, None, "outreach.message_provider_rejected",
                        "outbound_message", item.id, message.workspace_id,
                        {"provider": provider.name, "reason_code": "PROVIDER_REJECTED"},
                    )
                    db.commit()
            return

        with session_factory() as db:
            item = db.query(OutboundMessage).filter_by(
                id=message.aggregate_id, org_id=message.org_id,
                workspace_id=message.workspace_id,
            ).with_for_update().one_or_none()
            if item is None:
                raise ValueError("Outbound message disappeared after provider acceptance")
            if item.provider_message_id and item.provider_message_id != result.provider_message_id:
                raise ValueError("Provider idempotency replay returned a conflicting message identifier")
            item.provider_message_id = result.provider_message_id
            item.sent_at = item.sent_at or datetime.now(timezone.utc)
            if item.status == "queued":
                item.status = "sent"
                audit_type = "outreach.message_sent"
            else:
                audit_type = "outreach.message_provider_accepted_after_stop"
            record_event(
                db, message.org_id, None, audit_type, "outbound_message",
                item.id, message.workspace_id,
                {"provider": result.provider, "provider_message_id": result.provider_message_id},
            )
            db.commit()

    return handle
