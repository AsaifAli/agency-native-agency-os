import base64
import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

from app.integrations.managed_agent_webhooks import (
    AnthropicWebhookAuthenticationError,
    verify_anthropic_webhook,
    _validated_webhook_outbox_payload,
)


def _signed_event(*, secret="whsec_MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=", timestamp=1_800_000_000):
    body = {
        "type": "event",
        "id": "evt_test_123",
        "created_at": "2026-12-03T12:00:00Z",
        "data": {
            "type": "session.status_idle",
            "id": "sesn_test_123",
            "organization_id": "org_provider",
            "workspace_id": "ws_provider",
        },
    }
    raw = json.dumps(body, separators=(",", ":")).encode()
    key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    signed = hmac.new(
        key,
        str(body["id"]).encode() + b"." + str(timestamp).encode() + b"." + raw,
        hashlib.sha256,
    ).digest()
    headers = {
        "webhook-id": body["id"],
        "webhook-timestamp": str(timestamp),
        "webhook-signature": "v1," + base64.b64encode(signed).decode(),
    }
    return raw, headers, body


def test_anthropic_webhook_signature_verifies_and_returns_envelope():
    raw, headers, body = _signed_event()
    verified = verify_anthropic_webhook(
        raw, headers, "whsec_MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=", clock_skew_seconds=300,
        now=1_800_000_000,
    )
    assert verified["id"] == body["id"]
    assert verified["data"]["id"] == "sesn_test_123"


def test_anthropic_webhook_rejects_stale_timestamp():
    raw, headers, _ = _signed_event(timestamp=1_700_000_000)
    with pytest.raises(AnthropicWebhookAuthenticationError):
        verify_anthropic_webhook(
            raw, headers, "whsec_MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=", clock_skew_seconds=300,
            now=1_800_000_000,
        )


def test_anthropic_webhook_rejects_tampered_body():
    raw, headers, _ = _signed_event()
    with pytest.raises(AnthropicWebhookAuthenticationError):
        verify_anthropic_webhook(
            raw.replace(b"session.status_idle", b"session.error"),
            headers, "whsec_MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=", clock_skew_seconds=300,
            now=1_800_000_000,
        )


def test_anthropic_webhook_rejects_invalid_secret_encoding():
    raw, headers, _ = _signed_event()
    with pytest.raises(AnthropicWebhookAuthenticationError):
        verify_anthropic_webhook(
            raw, headers, "whsec_not-base64!", clock_skew_seconds=300,
            now=1_800_000_000,
        )


def test_anthropic_webhook_rejects_body_id_header_mismatch():
    raw, headers, _ = _signed_event()
    headers["webhook-id"] = "evt_other"
    with pytest.raises(AnthropicWebhookAuthenticationError):
        verify_anthropic_webhook(
            raw, headers, "whsec_MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=", clock_skew_seconds=300,
            now=1_800_000_000,
        )


def _outbox_message(**overrides):
    values = {
        "id": "outbox_123",
        "org_id": "org_local",
        "workspace_id": "ws_local",
        "event_type": "claude.managed_agent.webhook_received",
        "schema_version": 1,
        "aggregate_type": "provider_session",
        "aggregate_id": "ws_local",
        "idempotency_key": "claude-managed-agent-webhook:evt_test_123",
        "payload": {
            "provider_webhook_id": "evt_test_123",
            "provider_event_type": "session.status_idle",
            "provider_session_id": "sesn_test_123",
            "provider_event_created_at": "2026-12-03T12:00:00Z",
        },
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_webhook_outbox_payload_is_revalidated_at_worker_boundary():
    message = _outbox_message()
    assert _validated_webhook_outbox_payload(message) == message.payload


@pytest.mark.parametrize("field,value", [
    ("provider_webhook_id", "bad/id"),
    ("provider_session_id", "sesn/other"),
    ("provider_event_type", "execution.completed"),
    ("provider_event_created_at", "bad\\nvalue"),
])
def test_webhook_outbox_rejects_malformed_provider_fields(field, value):
    message = _outbox_message()
    message.payload[field] = value
    with pytest.raises(ValueError, match="outbox payload"):
        _validated_webhook_outbox_payload(message)


def test_webhook_outbox_rejects_scope_or_idempotency_mismatch():
    with pytest.raises(ValueError, match="outbox event"):
        _validated_webhook_outbox_payload(_outbox_message(aggregate_id="another_workspace"))
    with pytest.raises(ValueError, match="outbox payload"):
        _validated_webhook_outbox_payload(_outbox_message(idempotency_key="not-the-webhook-key"))


def test_webhook_outbox_rejects_unexpected_payload_fields():
    message = _outbox_message()
    message.payload["prompt"] = "must never enter audit"
    with pytest.raises(ValueError, match="outbox event"):
        _validated_webhook_outbox_payload(message)
