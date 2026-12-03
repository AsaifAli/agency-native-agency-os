import base64
import hashlib
import hmac
import json

import pytest

from app.integrations.managed_agent_webhooks import (
    AnthropicWebhookAuthenticationError,
    verify_anthropic_webhook,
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
