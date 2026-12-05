"""Signed inbound email-provider event intake.

This endpoint records delivery and stop events for an existing OS message in a
single configured workspace. It never creates leads, grants approvals or sends
messages. Provider payloads are minimized and treated as untrusted.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from typing import Literal, Mapping

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_event
from app.config import settings
from app.db import get_db, set_rls_context
from app.outreach.models import (
    CommunicationConsent, OutboundMessage, OutboundMessageEvent,
)
from app.outreach.routes import (
    _activate_block, _stop_queued_messages,
    _stop_company_followups_on_reply,
)

router = APIRouter(tags=["outreach-provider-webhooks"])
MAX_BODY_BYTES = 16_000
_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")


class EmailProviderWebhookError(ValueError):
    """Invalid signature, timestamp or provider envelope."""


def resolve_email_provider_webhook_binding(key_id: str, config=settings) -> dict | None:
    """Resolve a key ID to exactly one preconfigured tenant/provider binding.

    The JSON key ring supports multiple isolated workspaces in one deployment.
    Legacy single-workspace settings remain supported for backwards
    compatibility. The request body never chooses its tenant or provider.
    """
    if not isinstance(key_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is None:
        return None
    raw_keyring = getattr(config, "outreach_email_webhook_keyring_json", None)
    if raw_keyring:
        try:
            keyring = json.loads(raw_keyring)
        except (TypeError, ValueError):
            return None
        entry = keyring.get(key_id) if isinstance(keyring, dict) else None
        if not isinstance(entry, dict):
            return None
        required = {"secret", "org_id", "workspace_id", "provider"}
        if (
            set(entry) != required
            or not isinstance(entry.get("secret"), str) or len(entry["secret"]) < 32
            or not isinstance(entry.get("org_id"), str) or not entry["org_id"]
            or not isinstance(entry.get("workspace_id"), str) or not entry["workspace_id"]
            or re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", entry.get("provider") or "") is None
        ):
            return None
        return {
            "key_id": key_id,
            "secret": entry["secret"],
            "org_id": entry["org_id"],
            "workspace_id": entry["workspace_id"],
            "provider": entry["provider"],
        }
    if key_id != getattr(config, "outreach_email_webhook_key_id", ""):
        return None
    return {
        "key_id": key_id,
        "secret": getattr(config, "outreach_email_webhook_secret", None) or "",
        "org_id": getattr(config, "outreach_email_webhook_org_id", ""),
        "workspace_id": getattr(config, "outreach_email_webhook_workspace_id", ""),
        "provider": getattr(config, "outreach_email_webhook_provider", ""),
    }


class EmailProviderEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    event_id: str = Field(min_length=8, max_length=160, pattern=r"^[A-Za-z0-9_-]+$")
    provider: str = Field(min_length=2, max_length=40, pattern=r"^[a-z][a-z0-9_-]+$")
    event_type: Literal["delivered", "failed", "reply", "opt_out", "bounce"]
    message_id: str = Field(min_length=1, max_length=36)
    provider_message_id: str | None = Field(default=None, max_length=240)
    occurred_at: datetime

    @model_validator(mode="after")
    def validate_event_time(self):
        if self.occurred_at.tzinfo is None or self.occurred_at > datetime.now(timezone.utc):
            raise ValueError("Provider event timestamp must be timezone-aware and not in the future")
        if self.provider_message_id is not None and re.fullmatch(
            r"[A-Za-z0-9._:-]{1,240}", self.provider_message_id
        ) is None:
            raise ValueError("Provider message ID is invalid")
        return self


def verify_email_provider_webhook(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    expected_key_id: str,
    clock_skew_seconds: int = 300,
    now: int | None = None,
) -> EmailProviderEvent:
    if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > MAX_BODY_BYTES:
        raise EmailProviderWebhookError("Invalid webhook body")
    if not isinstance(secret, str) or len(secret) < 32:
        raise EmailProviderWebhookError("Invalid webhook secret")
    if (
        not isinstance(clock_skew_seconds, int) or isinstance(clock_skew_seconds, bool)
        or not 30 <= clock_skew_seconds <= 900
        or not isinstance(expected_key_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", expected_key_id) is None
    ):
        raise EmailProviderWebhookError("Invalid webhook verifier configuration")
    normalized = {str(key).lower(): str(value).strip() for key, value in headers.items()}
    timestamp = normalized.get("x-agencyos-timestamp", "")
    key_id = normalized.get("x-agencyos-key-id", "")
    signature = normalized.get("x-agencyos-signature", "")
    idempotency_key = normalized.get("idempotency-key", "")
    if (
        re.fullmatch(r"[0-9]{1,12}", timestamp) is None
        or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is None
        or not hmac.compare_digest(key_id, expected_key_id)
        or re.fullmatch(r"[a-f0-9]{64}", signature) is None
        or re.fullmatch(r"outreach-email:[a-z][a-z0-9_-]{1,39}:[A-Za-z0-9_-]{8,160}", idempotency_key) is None
    ):
        raise EmailProviderWebhookError("Invalid webhook authentication headers")
    current = int(time.time()) if now is None else now
    if abs(current - int(timestamp)) > clock_skew_seconds:
        raise EmailProviderWebhookError("Expired webhook")
    expected = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise EmailProviderWebhookError("Invalid webhook signature")
    try:
        event = EmailProviderEvent.model_validate_json(raw_body)
    except (UnicodeDecodeError, ValidationError) as exc:
        raise EmailProviderWebhookError("Invalid provider event envelope") from exc
    if not hmac.compare_digest(
        idempotency_key, f"outreach-email:{event.provider}:{event.event_id}"
    ):
        raise EmailProviderWebhookError("Invalid webhook idempotency key")
    return event


@router.post("/v1/integrations/outreach/email/webhooks", status_code=202)
async def receive_email_provider_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    if not settings.outreach_email_webhooks_enabled:
        raise HTTPException(404, "Not found")
    requested_key_id = request.headers.get("x-agencyos-key-id", "").strip()
    binding = resolve_email_provider_webhook_binding(requested_key_id)
    if binding is None:
        raise HTTPException(401, "Email provider is not authorized for this endpoint")
    secret = binding["secret"]
    org_id = binding["org_id"]
    workspace_id = binding["workspace_id"]
    provider = binding["provider"]
    if (
        len(secret) < 32 or not org_id or not workspace_id
        or not _PROVIDER.fullmatch(provider or "")
    ):
        raise HTTPException(503, "Email provider webhook integration is not fully configured")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise HTTPException(413, "Invalid webhook payload size")
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        event = verify_email_provider_webhook(
            raw, request.headers, secret,
            expected_key_id=binding["key_id"],
            clock_skew_seconds=settings.outreach_email_webhook_clock_skew_seconds,
        )
    except EmailProviderWebhookError as exc:
        raise HTTPException(401, "Invalid email provider webhook authentication") from exc
    if event.provider != provider:
        raise HTTPException(401, "Email provider is not authorized for this endpoint")

    set_rls_context(db, machine_org_id=org_id, machine_workspace_id=workspace_id)
    item = db.query(OutboundMessage).filter_by(
        id=event.message_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().first()
    if item is None:
        raise HTTPException(404, "Outbound message not found in configured workspace")
    existing = db.query(OutboundMessageEvent).filter_by(
        org_id=org_id, workspace_id=workspace_id, external_event_id=event.event_id,
    ).one_or_none()
    if existing is not None:
        expected_payload = {
            "provider": event.provider,
            "provider_event_id": event.event_id,
            "provider_message_id": event.provider_message_id,
            "occurred_at": event.occurred_at.isoformat(),
            "integration_actor": "signed_provider_webhook",
        }
        if (
            existing.message_id != item.id
            or existing.event_type != event.event_type
            or existing.payload != expected_payload
        ):
            raise HTTPException(409, "Provider event ID is already bound to different event content")
        return {"accepted": True, "duplicate": True}

    if event.provider_message_id:
        if item.provider_message_id and item.provider_message_id != event.provider_message_id:
            raise HTTPException(409, "Provider message identity does not match the OS message")
        item.provider_message_id = event.provider_message_id

    allowed_statuses = {
        "queued", "sent", "delivered", "failed", "replied", "opted_out", "bounced",
    }
    if item.status not in allowed_statuses:
        raise HTTPException(409, "Provider event does not match an active outbound message")

    receipt = OutboundMessageEvent(
        org_id=org_id, workspace_id=workspace_id, message_id=item.id,
        event_type=event.event_type, source="provider",
        external_event_id=event.event_id, occurred_at=event.occurred_at,
        payload={
            "provider": event.provider,
            "provider_event_id": event.event_id,
            "provider_message_id": event.provider_message_id,
            "occurred_at": event.occurred_at.isoformat(),
            "integration_actor": "signed_provider_webhook",
        },
        # The user who initiated the outbound message is retained as its
        # responsible owner; the audit event below has no human actor.
        recorded_by=item.created_by,
    )
    db.add(receipt)
    db.flush()

    stop_states = {"replied", "opted_out", "bounced"}
    incoming_stop_status = {
        "reply": "replied", "opt_out": "opted_out", "bounce": "bounced",
    }
    if event.event_type in incoming_stop_status:
        current_priority = {"replied": 1, "opted_out": 2, "bounced": 3}.get(item.status, 0)
        incoming_status = incoming_stop_status[event.event_type]
        incoming_priority = {"replied": 1, "opted_out": 2, "bounced": 3}[incoming_status]
        if incoming_priority > current_priority:
            item.status = incoming_status
            item.stop_reason = event.event_type
    elif item.status not in stop_states:
        if event.event_type == "delivered":
            item.status = "delivered"
            item.stop_reason = ""
        elif event.event_type == "failed" and item.status != "delivered":
            item.status = "failed"
            item.stop_reason = ""

    if event.event_type in {"reply", "opt_out", "bounce"}:
        reason = event.event_type
        _activate_block(
            db, org_id, workspace_id, item.contact_id, "email",
            reason, "provider_event", f"Provider reported {reason}",
            item.created_by,
        )
        _stop_queued_messages(
            db, org_id, workspace_id, item.contact_id, "email", reason,
            exclude_message_id=item.id, actor_id=item.created_by,
        )
        if event.event_type == "reply":
            _stop_company_followups_on_reply(
                db, org_id=org_id, workspace_id=workspace_id,
                lead_id=item.lead_id, replying_contact_id=item.contact_id,
                actor_id=item.created_by,
            )
        if event.event_type == "opt_out":
            db.add(CommunicationConsent(
                org_id=org_id, workspace_id=workspace_id, contact_id=item.contact_id,
                channel="email", status="withdrawn", legal_basis="consent",
                source="provider_opt_out_event", evidence_reference=event.event_id,
                review_note="Provider reported opt-out", recorded_at=event.occurred_at,
                recorded_by=item.created_by,
            ))

    record_event(
        db, org_id, None, "outreach.provider_event_received",
        "outbound_message_event", receipt.id, workspace_id,
        {"message_id": item.id, "provider": event.provider,
         "event_type": event.event_type, "provider_event_id": event.event_id},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        set_rls_context(db, machine_org_id=org_id, machine_workspace_id=workspace_id)
        duplicate = db.query(OutboundMessageEvent).filter_by(
            org_id=org_id, workspace_id=workspace_id, external_event_id=event.event_id,
        ).one_or_none()
        if duplicate and duplicate.message_id == event.message_id and duplicate.event_type == event.event_type:
            return {"accepted": True, "duplicate": True}
        raise HTTPException(409, "Provider event could not be committed idempotently")
    return {"accepted": True, "duplicate": False}
