"""Provider-neutral outbound email contract.

The domain layer depends only on this interface. A live adapter must implement
provider-side idempotency and be enabled explicitly by worker configuration.
No vendor SDK or network call is imported here.
"""
from __future__ import annotations

import re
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
