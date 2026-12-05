"""Provider-neutral outbound email contract.

The domain layer depends only on this interface. A live adapter must implement
provider-side idempotency and be enabled explicitly by worker configuration.
No vendor SDK or network call is imported here.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EmailSendRequest:
    message_id: str
    idempotency_key: str
    sender_name: str
    sender_email: str
    recipient: str
    subject: str
    text_body: str


@dataclass(frozen=True)
class EmailSendResult:
    provider: str
    provider_message_id: str


class EmailProvider(Protocol):
    """An adapter must deduplicate retries by the supplied idempotency key."""

    name: str

    def send(self, request: EmailSendRequest) -> EmailSendResult: ...


class EmailProviderNotConfigured(RuntimeError):
    """Raised when a send is attempted without an explicitly enabled adapter."""


class UnconfiguredEmailProvider:
    """Fail-closed default. It never simulates acceptance or delivery."""

    name = "unconfigured"

    def send(self, request: EmailSendRequest) -> EmailSendResult:
        raise EmailProviderNotConfigured(
            "Email provider is not configured; no message was sent."
        )


class MockEmailProvider:
    """In-memory, idempotent email simulator; it never performs network I/O.

    Use only in tests or explicitly isolated development workflows. A successful
    result means simulated acceptance, never delivery to a recipient.
    """

    name = "mock_email"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._accepted: dict[str, tuple[str, EmailSendResult]] = {}

    @staticmethod
    def _fingerprint(request: EmailSendRequest) -> str:
        payload = {
            "message_id": request.message_id,
            "sender_name": request.sender_name,
            "sender_email": request.sender_email,
            "recipient": request.recipient,
            "subject": request.subject,
            "text_body": request.text_body,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def send(self, request: EmailSendRequest) -> EmailSendResult:
        if not isinstance(request, EmailSendRequest):
            raise ValueError("Mock email provider requires an EmailSendRequest")
        if not isinstance(request.idempotency_key, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,200}", request.idempotency_key
        ):
            raise ValueError("Email idempotency key is invalid")
        fingerprint = self._fingerprint(request)
        with self._lock:
            existing = self._accepted.get(request.idempotency_key)
            if existing is not None:
                if existing[0] != fingerprint:
                    raise ValueError("Email idempotency key was reused for a different message")
                return existing[1]
            digest = hashlib.sha256(request.idempotency_key.encode("utf-8")).hexdigest()[:24]
            result = EmailSendResult(
                provider=self.name,
                provider_message_id=f"mock-email-{digest}",
            )
            self._accepted[request.idempotency_key] = (fingerprint, result)
            return result


def validate_email_send_result(
    result: EmailSendResult,
    *,
    expected_provider: str,
) -> EmailSendResult:
    """Reject ambiguous adapter responses before they can be persisted as sent."""
    if not isinstance(result, EmailSendResult):
        raise ValueError("Email provider returned an invalid result")
    if (
        not isinstance(expected_provider, str)
        or re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", expected_provider) is None
        or result.provider != expected_provider
        or not isinstance(result.provider_message_id, str)
        or re.fullmatch(r"[A-Za-z0-9._:-]{1,240}", result.provider_message_id) is None
    ):
        raise ValueError("Email provider returned an invalid result")
    return result
