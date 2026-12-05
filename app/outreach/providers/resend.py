"""Fixed-endpoint Resend adapter with provider-side idempotency."""
from __future__ import annotations

import re
import httpx

from .base import EmailSendRequest, EmailSendResult


class EmailProviderRejected(RuntimeError):
    """Permanent provider rejection; do not retry the same payload."""


class EmailProviderTemporaryError(RuntimeError):
    """Transient provider/network failure; retry using the same idempotency key."""


class ResendEmailProvider:
    name = "resend"
    endpoint = "https://api.resend.com/emails"

    def __init__(self, *, api_key: str, timeout_seconds: float = 10.0, transport=None):
        if not isinstance(api_key, str) or len(api_key) < 20:
            raise ValueError("A valid Resend API key is required")
        if not 1 <= float(timeout_seconds) <= 30:
            raise ValueError("timeout_seconds must be between 1 and 30")
        self._api_key = api_key
        self._timeout_seconds = float(timeout_seconds)
        self._transport = transport

    def send(self, request: EmailSendRequest) -> EmailSendResult:
        if (
            not isinstance(request, EmailSendRequest)
            or not isinstance(request.idempotency_key, str)
            or re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", request.idempotency_key) is None
        ):
            raise ValueError("Invalid email send request or idempotency key")
        headers = (request.sender_name, request.sender_email, request.recipient, request.subject)
        if any(not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value or r"\r" in value or r"\n" in value for value in headers):
            raise ValueError("Invalid email header value")
        if not isinstance(request.text_body, str) or not request.text_body.strip():
            raise ValueError("Email body must not be empty")
        payload = {
            "from": f"{request.sender_name.strip()} <{request.sender_email.strip()}>",
            "to": [request.recipient.strip()],
            "subject": request.subject.strip(),
            "text": request.text_body,
        }
        try:
            with httpx.Client(
                timeout=self._timeout_seconds, follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = client.post(
                    self.endpoint,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                        "Idempotency-Key": request.idempotency_key,
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise EmailProviderTemporaryError("Resend transport failed") from exc
        if response.status_code in {408, 425, 429} or response.status_code >= 500:
            raise EmailProviderTemporaryError("Resend returned a transient response")
        if response.status_code < 200 or response.status_code >= 300:
            raise EmailProviderRejected("Resend rejected the email request")
        try:
            data = response.json()
        except ValueError as exc:
            raise EmailProviderTemporaryError("Resend returned an invalid response") from exc
        message_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(message_id, str) or re.fullmatch(r"[A-Za-z0-9._:-]{1,240}", message_id) is None:
            raise EmailProviderTemporaryError("Resend response did not contain a valid message identifier")
        return EmailSendResult(provider=self.name, provider_message_id=message_id)
