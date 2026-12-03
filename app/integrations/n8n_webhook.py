"""Minimized, signed delivery of the website-lead event to a fixed n8n webhook.

This adapter is opt-in, does not grant n8n OS authority, and intentionally
forwards no contact details or enquiry text. Network egress policy must also
restrict the worker to the configured destination to mitigate DNS rebinding.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import time
from typing import Callable
from urllib.parse import urlparse

import httpx

from app.outbox_service import OutboxMessage

EVENT_TYPE = "revenue.website_lead_received"
SOURCE = "agency_website"
_SUBMISSION_ID = re.compile(r"^[A-Za-z0-9_-]{16,160}$")


def validate_webhook_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https" or not host
        or parsed.username or parsed.password
        or parsed.query or parsed.fragment
        or parsed.port not in (None, 443)
    ):
        raise ValueError("n8n webhook must be a fixed HTTPS endpoint")
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal", ".test")):
        raise ValueError("n8n webhook host cannot be local or internal")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("n8n webhook host cannot be private or reserved")
    return url


def build_minimized_envelope(message: OutboxMessage) -> dict:
    """Validate the one supported event and construct its strict allowlist."""
    payload = message.payload
    if message.event_type != EVENT_TYPE or message.schema_version != 1:
        raise ValueError("Unsupported n8n event type or schema version")
    if message.aggregate_type != "lead" or not message.workspace_id:
        raise ValueError("Invalid n8n event scope")
    submission_id = payload.get("submission_id")
    lead_id = payload.get("lead_id")
    if (
        payload.get("source") != SOURCE
        or not isinstance(submission_id, str)
        or not _SUBMISSION_ID.fullmatch(submission_id)
        or not isinstance(lead_id, str) or not lead_id
        or message.aggregate_id != lead_id
        or message.idempotency_key != f"website-lead:{submission_id}"
    ):
        raise ValueError("Invalid n8n website-lead event payload")
    return {
        "event_id": message.id,
        "event_type": EVENT_TYPE,
        "schema_version": 1,
        "org_id": message.org_id,
        "workspace_id": message.workspace_id,
        "aggregate_type": "lead",
        "aggregate_id": lead_id,
        "idempotency_key": message.idempotency_key,
        "payload": {"lead_id": lead_id, "source": SOURCE, "submission_id": submission_id},
    }


def create_n8n_webhook_handler(
    *,
    url: str,
    secret: str,
    key_id: str,
    timeout_seconds: float = 5,
    client_factory: Callable[..., httpx.Client] = httpx.Client,
    clock: Callable[[], float] = time.time,
):
    """Create a bounded HMAC-signed handler for the fixed n8n endpoint."""
    destination = validate_webhook_url(url)
    if len(secret) < 32:
        raise ValueError("n8n webhook secret must contain at least 32 characters")
    if not key_id or len(key_id) > 64 or not key_id.replace("-", "").replace("_", "").isalnum():
        raise ValueError("n8n webhook key ID is invalid")
    if not 1 <= timeout_seconds <= 30:
        raise ValueError("n8n webhook timeout must be between 1 and 30 seconds")

    def deliver(message: OutboxMessage) -> None:
        envelope = build_minimized_envelope(message)
        body = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        timestamp = str(int(clock()))
        signature = hmac.new(
            secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-AgencyOS-Timestamp": timestamp,
            "X-AgencyOS-Key-Id": key_id,
            "X-AgencyOS-Signature": signature,
            "Idempotency-Key": message.idempotency_key,
        }
        with client_factory(timeout=timeout_seconds, follow_redirects=False, trust_env=False) as client:
            # Stream the response and inspect only its status. The receiver's
            # response body is untrusted and must never be buffered or logged.
            with client.stream("POST", destination, content=body, headers=headers) as response:
                status_code = response.status_code
        if not 200 <= status_code < 300:
            raise RuntimeError(f"n8n webhook returned HTTP {status_code}")

    return deliver
