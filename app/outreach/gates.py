"""Deterministic quality and integrity checks for outbound email.

These checks are deliberately independent of LLM judgement. They do not
establish legal permission to contact a recipient; consent, suppression,
founder approval and rate limits remain separate mandatory controls.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>()]+", re.IGNORECASE)
_HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_TEMPLATE_TOKEN = re.compile(r"\{\{[^{}]{1,120}\}\}|\$\{[^{}]{1,120}\}")
_WORD = re.compile(r"\b[\w’'-]+\b", re.UNICODE)
_DISALLOWED_PHRASES = (
    re.compile(r"\bi hope this finds you well\b", re.IGNORECASE),
    re.compile(r"\bi wanted to reach out\b", re.IGNORECASE),
    re.compile(r"\bcircling back\b", re.IGNORECASE),
)


@dataclass(frozen=True)
class OutboundEmailPolicy:
    max_words: int = 220
    max_links: int = 1
    max_subject_chars: int = 240


class OutboundEmailGateError(ValueError):
    """Safe, machine-readable rejection without echoing message contents."""

    def __init__(self, reason_codes: tuple[str, ...]):
        self.reason_codes = reason_codes
        super().__init__("Outbound email failed deterministic checks: " + ", ".join(reason_codes))


def inspect_outbound_email(
    *,
    recipient: str,
    contact_email: str,
    subject: str,
    body: str,
    policy: OutboundEmailPolicy = OutboundEmailPolicy(),
) -> tuple[str, ...]:
    """Return stable reason codes for deterministic pre-approval/pre-send checks."""
    reasons: list[str] = []
    normalized_recipient = recipient.strip().lower() if isinstance(recipient, str) else ""
    normalized_contact = contact_email.strip().lower() if isinstance(contact_email, str) else ""

    if not _EMAIL.fullmatch(normalized_recipient):
        reasons.append("invalid_recipient")
    if not _EMAIL.fullmatch(normalized_contact):
        reasons.append("invalid_contact_email")
    if normalized_recipient and normalized_contact and normalized_recipient != normalized_contact:
        reasons.append("recipient_mismatch")

    safe_subject = subject.strip() if isinstance(subject, str) else ""
    safe_body = body.strip() if isinstance(body, str) else ""
    if not safe_subject:
        reasons.append("empty_subject")
    if not safe_body:
        reasons.append("empty_body")
    if len(safe_subject) > policy.max_subject_chars:
        reasons.append("subject_too_long")

    combined = safe_subject + "\n" + safe_body
    if _HTML_TAG.search(combined):
        reasons.append("html_content_not_allowed")
    if _TEMPLATE_TOKEN.search(combined):
        reasons.append("unrendered_template_token")

    word_count = len(_WORD.findall(safe_body))
    if word_count > policy.max_words:
        reasons.append("word_limit_exceeded")
    if len(_URL.findall(safe_body)) > policy.max_links:
        reasons.append("too_many_links")
    if any(pattern.search(combined) for pattern in _DISALLOWED_PHRASES):
        reasons.append("disallowed_phrase")

    return tuple(dict.fromkeys(reasons))


def require_outbound_email(**kwargs) -> None:
    reasons = inspect_outbound_email(**kwargs)
    if reasons:
        raise OutboundEmailGateError(reasons)
