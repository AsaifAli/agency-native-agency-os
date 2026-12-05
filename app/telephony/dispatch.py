"""Approval- and consent-revalidated outbound call dispatch.

Provider I/O runs outside DB transactions. Providers must deduplicate by call_id,
so an outbox retry after provider acceptance but before persistence is safe.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.audit import record_event
from app.domain_models import Contact, Lead
from app.models import Approval, ApprovalStatus
from app.outbox_service import OutboxMessage
from app.telephony.models import CallSession
from app.telephony.providers.base import (
    CallRequest, TelephonyProvider, ProviderCallResult,
)


APPROVAL_MAX_AGE = timedelta(minutes=15)


def _digits(value: str | None) -> str:
    return "".join(ch for ch in (value or "") if ch.isdigit())


def _approval_payload(item: CallSession) -> dict:
    return {
        "call_id": item.id,
        "phone_number": item.phone_number,
        "contact_id": item.contact_id,
        "lead_id": item.lead_id,
        "purpose": item.purpose,
    }


def _preflight(db, message: OutboxMessage, now: datetime):
    item = db.query(CallSession).filter_by(
        id=message.aggregate_id, org_id=message.org_id,
        workspace_id=message.workspace_id,
    ).with_for_update().one_or_none()
    if item is None:
        raise ValueError("Outbound call record was not found in its workspace")
    if item.direction != "outbound" or item.status != "queued":
        return None
    if item.provider_call_id:
        return None
    if not item.contact_id:
        raise ValueError("Outbound call has no consent-bound contact")
    contact = db.query(Contact).filter_by(
        id=item.contact_id, org_id=message.org_id,
        workspace_id=message.workspace_id,
    ).with_for_update().one_or_none()
    if (
        contact is None
        or contact.phone_call_consent_status != "granted"
        or not contact.phone_call_consent_source
        or contact.phone_call_consent_recorded_at is None
        or _digits(item.phone_number) != _digits(contact.phone)
    ):
        raise ValueError("Outbound call consent is missing, withdrawn, or mismatched")
    if item.lead_id:
        lead = db.query(Lead).filter_by(
            id=item.lead_id, org_id=message.org_id,
            workspace_id=message.workspace_id,
        ).with_for_update().one_or_none()
        if lead is None or lead.stage == "suppressed" or lead.suppression_reason:
            raise ValueError("Outbound call lead is suppressed or unavailable")
    approval = db.query(Approval).filter_by(
        org_id=message.org_id, workspace_id=message.workspace_id,
        action_type="telephony.outbound_call", resource_id=item.id,
    ).with_for_update().one_or_none()
    if (
        approval is None
        or approval.status != ApprovalStatus.approved
        or approval.consumed_at is None
        or approval.consumed_by is None
        or approval.decided_by != approval.consumed_by
        or approval.request_payload != _approval_payload(item)
        or approval.decided_at is None
    ):
        raise ValueError("Outbound call lacks the exact consumed founder approval")
    decided_at = approval.decided_at
    if decided_at.tzinfo is None:
        decided_at = decided_at.replace(tzinfo=timezone.utc)
    if now - decided_at.astimezone(timezone.utc) > APPROVAL_MAX_AGE:
        raise ValueError("Outbound call approval has expired")
    return CallRequest(
        call_id=item.id,
        destination=item.phone_number,
        caller_id="",
        purpose=item.purpose,
        callback_url="",
    )


def create_telephony_dispatch_handler(*, session_factory, provider: TelephonyProvider):
    if session_factory is None or provider is None:
        raise ValueError("A workspace-scoped session factory and telephony provider are required")

    def handle(message: OutboxMessage) -> None:
        if (
            message.event_type != "telephony.call_status_changed"
            or message.schema_version != 1
            or message.aggregate_type != "call"
            or not message.workspace_id
            or not isinstance(message.payload, dict)
            or message.payload.get("status") != "queued"
            or set(message.payload) != {"status", "outcome"}
        ):
            raise ValueError("Invalid outbound call dispatch event")

        now = datetime.now(timezone.utc)
        with session_factory() as db:
            request = _preflight(db, message, now)
            db.commit()
        if request is None:
            return

        result = provider.place_call(request)
        if not isinstance(result, ProviderCallResult) or not result.accepted:
            raise RuntimeError("Telephony provider did not accept the call request")
        if result.provider != getattr(provider, "name", None) or not result.provider_call_id:
            raise ValueError("Telephony provider returned an invalid call result")

        with session_factory() as db:
            item = db.query(CallSession).filter_by(
                id=message.aggregate_id, org_id=message.org_id,
                workspace_id=message.workspace_id,
            ).with_for_update().one_or_none()
            if item is None:
                raise ValueError("Call record disappeared after provider acceptance")
            if item.provider_call_id and item.provider_call_id != result.provider_call_id:
                raise ValueError("Provider idempotency replay returned a conflicting call identifier")
            # A concurrent stop may have happened after preflight. Persist the
            # provider acceptance but never resurrect a stopped call.
            item.provider = result.provider
            item.provider_call_id = result.provider_call_id
            if item.status == "queued":
                item.status = "ringing"
                item.started_at = item.started_at or datetime.now(timezone.utc)
                audit_type = "telephony.call_provider_accepted"
            else:
                audit_type = "telephony.call_provider_accepted_after_stop"
            record_event(
                db, message.org_id, None, audit_type, "call", item.id,
                message.workspace_id,
                {"provider": result.provider, "provider_call_id": result.provider_call_id,
                 "call_status": item.status},
            )
            db.commit()

    return handle
