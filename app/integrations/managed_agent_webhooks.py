"""Signed Anthropic Managed Agents webhook intake and outbox consumer.

Provider webhooks are wake-up/audit hints only. They never authorize tools or
change execution state; the worker's authenticated session polling remains
the canonical execution lifecycle.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from typing import Mapping

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.audit import record_event
from app.config import settings
from app.db import get_db, set_rls_context
from app.models import AuditEvent, Execution, ExecutionAttempt
from app.telephony.models import OutboxEvent

router = APIRouter(tags=["claude-managed-agent-webhooks"])
MAX_BODY_BYTES = 32_768


class AnthropicWebhookAuthenticationError(ValueError):
    """The webhook signature, timestamp, or signed envelope is invalid."""


def verify_anthropic_webhook(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    clock_skew_seconds: int = 300,
    now: int | None = None,
) -> dict:
    if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > MAX_BODY_BYTES:
        raise AnthropicWebhookAuthenticationError("Invalid webhook body")
    if not isinstance(secret, str) or not secret.startswith("whsec_"):
        raise AnthropicWebhookAuthenticationError("Invalid webhook secret")
    if not isinstance(clock_skew_seconds, int) or not 30 <= clock_skew_seconds <= 900:
        raise AnthropicWebhookAuthenticationError("Invalid webhook clock tolerance")

    normalized = {str(key).lower(): str(value).strip() for key, value in headers.items()}
    webhook_id = normalized.get("webhook-id", "")
    timestamp = normalized.get("webhook-timestamp", "")
    supplied_signatures = normalized.get("webhook-signature", "")
    if (
        re.fullmatch(r"[A-Za-z0-9_-]{1,160}", webhook_id) is None
        or not timestamp.isdigit()
        or len(timestamp) > 12
        or not supplied_signatures
        or len(supplied_signatures) > 2048
    ):
        raise AnthropicWebhookAuthenticationError("Invalid webhook authentication headers")

    timestamp_value = int(timestamp)
    current = int(time.time()) if now is None else now
    if abs(current - timestamp_value) > clock_skew_seconds:
        raise AnthropicWebhookAuthenticationError("Expired webhook")

    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, TypeError) as exc:
        raise AnthropicWebhookAuthenticationError("Invalid webhook secret") from exc
    if len(key) < 16:
        raise AnthropicWebhookAuthenticationError("Invalid webhook secret")

    signed_content = webhook_id.encode() + b"." + timestamp.encode() + b"." + raw_body
    expected = base64.b64encode(
        hmac.new(key, signed_content, hashlib.sha256).digest()
    ).decode("ascii")
    valid = False
    for candidate in supplied_signatures.split():
        version, separator, signature = candidate.partition(",")
        if separator and version == "v1" and hmac.compare_digest(signature, expected):
            valid = True
    if not valid:
        raise AnthropicWebhookAuthenticationError("Invalid webhook signature")

    try:
        envelope = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnthropicWebhookAuthenticationError("Invalid webhook JSON") from exc
    if (
        not isinstance(envelope, dict)
        or envelope.get("type") != "event"
        or envelope.get("id") != webhook_id
        or not isinstance(envelope.get("data"), dict)
    ):
        raise AnthropicWebhookAuthenticationError("Invalid webhook envelope")
    data = envelope["data"]
    if (
        not isinstance(data.get("id"), str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,200}", data["id"]) is None
        or not isinstance(data.get("type"), str)
        or re.fullmatch(r"session\.[A-Za-z0-9_.-]{1,120}", data["type"]) is None
        or not isinstance(data.get("organization_id"), str)
        or not isinstance(data.get("workspace_id"), str)
    ):
        raise AnthropicWebhookAuthenticationError("Unsupported webhook resource")
    return envelope


@router.post("/v1/integrations/claude/managed-agents/webhooks", status_code=202)
async def receive_managed_agent_webhook(request: Request, db: Session = Depends(get_db)):
    if not settings.claude_managed_webhooks_enabled:
        raise HTTPException(404, "Not found")
    secret = settings.claude_managed_webhook_secret or ""
    org_id = settings.claude_managed_webhook_org_id
    workspace_id = settings.claude_managed_webhook_workspace_id
    provider_org_id = settings.claude_managed_webhook_provider_org_id
    provider_workspace_id = settings.claude_managed_webhook_provider_workspace_id
    if (
        not settings.claude_managed_agents_enabled
        or len(secret) < 32
        or not secret.startswith("whsec_")
        or not all((org_id, workspace_id, provider_org_id, provider_workspace_id))
    ):
        raise HTTPException(503, "Managed Agents webhook integration is not fully configured")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise HTTPException(413, "Invalid webhook payload size")
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        envelope = verify_anthropic_webhook(
            raw,
            request.headers,
            secret,
            clock_skew_seconds=settings.claude_managed_webhook_clock_skew_seconds,
        )
    except AnthropicWebhookAuthenticationError as exc:
        raise HTTPException(401, "Invalid Anthropic webhook authentication") from exc

    data = envelope["data"]
    if (
        data["organization_id"] != provider_org_id
        or data["workspace_id"] != provider_workspace_id
    ):
        raise HTTPException(401, "Webhook provider workspace is not authorized")

    event_id = envelope["id"]
    idempotency_key = f"claude-managed-agent-webhook:{event_id}"
    set_rls_context(db, machine_org_id=org_id, machine_workspace_id=workspace_id)
    existing = db.query(OutboxEvent).filter_by(idempotency_key=idempotency_key).one_or_none()
    if existing is not None:
        return {"accepted": True, "duplicate": True}

    now = datetime.now(timezone.utc)
    event = OutboxEvent(
        org_id=org_id,
        workspace_id=workspace_id,
        event_type="claude.managed_agent.webhook_received",
        schema_version=1,
        aggregate_type="provider_session",
        aggregate_id=workspace_id,
        idempotency_key=idempotency_key,
        payload={
            "provider_webhook_id": event_id,
            "provider_event_type": data["type"],
            "provider_session_id": data["id"],
            "provider_event_created_at": str(envelope.get("created_at", ""))[:64],
        },
        status="pending",
        attempts=0,
        max_attempts=8,
        available_at=now,
    )
    db.add(event)
    try:
        db.commit()
    except Exception:
        db.rollback()
        # A concurrent retry may have inserted the same unique idempotency key.
        set_rls_context(db, machine_org_id=org_id, machine_workspace_id=workspace_id)
        duplicate = db.query(OutboxEvent).filter_by(idempotency_key=idempotency_key).one_or_none()
        if duplicate is not None:
            return {"accepted": True, "duplicate": True}
        raise
    return {"accepted": True, "duplicate": False}


def _validated_webhook_outbox_payload(message) -> dict:
    """Validate the persisted provider event again at the worker trust boundary."""
    payload = message.payload
    required = {
        "provider_webhook_id", "provider_event_type",
        "provider_session_id", "provider_event_created_at",
    }
    if (
        message.event_type != "claude.managed_agent.webhook_received"
        or isinstance(message.schema_version, bool) or message.schema_version != 1
        or message.aggregate_type != "provider_session"
        or not isinstance(message.org_id, str) or not message.org_id
        or not isinstance(message.workspace_id, str) or not message.workspace_id
        or message.aggregate_id != message.workspace_id
        or not isinstance(message.idempotency_key, str)
        or not isinstance(payload, dict) or set(payload) != required
    ):
        raise ValueError("Invalid Managed Agents webhook outbox event")

    webhook_id = payload.get("provider_webhook_id")
    session_id = payload.get("provider_session_id")
    event_type = payload.get("provider_event_type")
    created_at = payload.get("provider_event_created_at")
    if (
        not isinstance(webhook_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,160}", webhook_id) is None
        or not isinstance(session_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,200}", session_id) is None
        or not isinstance(event_type, str)
        or re.fullmatch(r"session\\.[A-Za-z0-9_.-]{1,120}", event_type) is None
        or not isinstance(created_at, str) or len(created_at) > 64
        or any(not character.isprintable() for character in created_at)
        or message.idempotency_key != f"claude-managed-agent-webhook:{webhook_id}"
    ):
        raise ValueError("Invalid Managed Agents webhook outbox payload")
    return payload


def create_managed_agent_webhook_handler(*, session_factory):
    """Build an idempotent audit consumer bound to a leased OS workspace."""

    def consume(message):
        payload = _validated_webhook_outbox_payload(message)

        with session_factory() as db:
            matches = (
                db.query(Execution)
                .join(ExecutionAttempt, ExecutionAttempt.execution_id == Execution.id)
                .filter(
                    Execution.org_id == message.org_id,
                    Execution.workspace_id == message.workspace_id,
                    Execution.runtime == "claude_managed_agents",
                    ExecutionAttempt.external_run_id == payload["provider_session_id"],
                )
                .distinct()
                .all()
            )
            if len(matches) != 1:
                # The provider may notify before the OS commits the session ID.
                # Bounded outbox retries provide a reconciliation window.
                raise RuntimeError("Managed Agents webhook session is not uniquely bound to an OS execution")

            execution = matches[0]
            duplicate = db.query(AuditEvent).filter(
                AuditEvent.org_id == message.org_id,
                AuditEvent.workspace_id == message.workspace_id,
                AuditEvent.event_type == "execution.provider_webhook_received",
                AuditEvent.resource_type == "execution",
                AuditEvent.resource_id == execution.id,
                AuditEvent.payload["outbox_event_id"].as_string() == message.id,
            ).first()
            if duplicate is None:
                record_event(
                    db, message.org_id, None,
                    "execution.provider_webhook_received", "execution", execution.id,
                    message.workspace_id,
                    {
                        "provider_webhook_id": payload["provider_webhook_id"],
                        "provider_event_type": payload["provider_event_type"],
                        "provider_session_id": payload["provider_session_id"],
                        "provider_event_created_at": payload["provider_event_created_at"],
                        "outbox_event_id": message.id,
                    },
                )
            db.commit()

    return consume
